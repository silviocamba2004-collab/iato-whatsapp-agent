"""Ciclo do agente: memória por telefone + Claude + ferramentas + protecções de saída."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime
from typing import Any

import anthropic

from .config import BASE_DIR, settings
from .db import get_db, now_utc
from .calendar_service import DIAS, MESES, label
from . import llm_gemini
from .tools import TOOLS, ToolContext, run_tool

log = logging.getLogger("iato.agent")

MAX_TOOL_ROUNDS = 6
PROMPTS = BASE_DIR / "prompts"

FALLBACK_TECNICO = (
    "Peço desculpa, tive uma falha técnica. "
    "A equipa da IATO vai responder-lhe em breve por aqui."
)
RESPOSTA_PRECO_SEGURA = (
    "O investimento depende do que o seu negócio precisa. "
    "Por isso começamos com uma conversa de diagnóstico de 30 minutos, sem compromisso. "
    "Posso ver horários com os nossos CEOs?"
)

# Valores monetários: "150 000 Kz", "Kz 150.000", "200 mil kwanzas", "$500", "300 USD"...
_MONEY = re.compile(
    r"(\d[\d\.\,\s]*\s*(mil\s+|milh[õo]es\s+(de\s+)?)?(kz|kwanzas?|aoa|usd|d[oó]lares?|eur|euros?|€|\$))"
    r"|((kz|aoa|usd|eur|€|\$)\s*\d)",
    re.IGNORECASE,
)


def load_system_prompt() -> str:
    parts = [(PROMPTS / "system_prompt.md").read_text(encoding="utf-8")]
    kb = PROMPTS / "base_conhecimento.md"
    if kb.exists():
        parts.append("\n\n# BASE DE CONHECIMENTO (única fonte de factos sobre a IATO)\n\n" + kb.read_text(encoding="utf-8"))
    return "\n".join(parts)


SYSTEM_PROMPT = load_system_prompt()
_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        # As novas tentativas são feitas por nós (_call_claude), com esperas previsíveis
        _client = anthropic.AsyncAnthropic(max_retries=0, timeout=60.0)
    return _client


def set_client(client: Any) -> None:
    global _client
    _client = client


# ---------------------------------------------------------------- utilidades
def _agora() -> str:
    t = now_utc().astimezone(settings.tz)
    return f"{DIAS[t.weekday()]}, {t.day} de {MESES[t.month - 1]} de {t.year}, {t:%H:%M} (hora de Luanda)"


def _lead_context(telefone: str, nome_wa: str | None) -> str | None:
    lead = get_db().get_lead(telefone)
    if not lead and not nome_wa:
        return None
    if not lead:
        return f"[Contexto do sistema] Nome no perfil de WhatsApp: {nome_wa}. Lead novo."
    keep = ["nome", "empresa", "sector", "perfil", "objectivo", "momento", "fase", "classificacao",
            "proximo_passo", "notas"]
    dados = {k: lead[k] for k in keep if lead.get(k)}
    if lead.get("reuniao_inicio"):
        dados["reuniao"] = label(datetime.fromisoformat(lead["reuniao_inicio"]))
    return ("[Contexto do sistema] Este contacto já falou connosco antes. Dados no CRM: "
            + json.dumps(dados, ensure_ascii=False) + ". Não repita perguntas já respondidas.")


def to_whatsapp(text: str) -> list[str]:
    """Markdown → formatação WhatsApp; divide em até 3 mensagens pelos parágrafos."""
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE).strip()
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(parts) > 3:
        parts = parts[:2] + ["\n\n".join(parts[2:])]
    return parts


def contains_price(text: str) -> bool:
    return bool(_MONEY.search(text))


def _final_text(content: list[dict[str, Any]]) -> str:
    return "\n\n".join(b["text"] for b in content if b.get("type") == "text" and b.get("text", "").strip())


async def _call_claude(messages: list[dict[str, Any]], allow_tools: bool = True):
    kwargs: dict[str, Any] = dict(
        model=settings.llm_model,
        max_tokens=settings.llm_max_tokens,
        system=SYSTEM_PROMPT,
        tools=TOOLS,
        messages=messages,
        output_config={"effort": settings.llm_effort},
        cache_control={"type": "ephemeral"},
    )
    if not allow_tools:
        kwargs["tool_choice"] = {"type": "none"}
    client = get_client()

    async def once():
        if settings.llm_refusal_fallback and "haiku" not in settings.llm_model:
            return await client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        return await client.messages.create(**kwargs)

    # Chamada original + uma nova tentativa por cada espera (por omissão 1 s, 2 s, 4 s)
    delays = settings.llm_retry_delays
    for attempt in range(len(delays) + 1):
        try:
            return await once()
        except Exception as e:
            if attempt == len(delays) or not is_retryable(e):
                raise
            log.warning("API do Claude falhou (%s); nova tentativa em %ss (%d/%d)",
                        type(e).__name__, delays[attempt], attempt + 1, len(delays))
            await asyncio.sleep(delays[attempt])


def is_retryable(e: Exception) -> bool:
    """Falhas temporárias: rede, timeout, limite de taxa, sobrecarga ou erro do servidor.
    Erros do pedido (400, 401, 403, 404) não melhoram com nova tentativa."""
    if isinstance(e, (anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.RateLimitError)):
        return True
    if isinstance(e, anthropic.APIStatusError):
        return e.status_code in (408, 409, 429) or e.status_code >= 500
    return False


# ---------------------------------------------------------------- turno
async def respond(telefone: str, textos: list[str], nome_wa: str | None = None) -> list[str]:
    """Processa um lote de mensagens do lead e devolve as mensagens a enviar ([] = não responder)."""
    db = get_db()
    conv = db.get_conversation(telefone)
    if conv["modo"] == "humano":
        return []
    session_id = conv["session_id"]
    provider = settings.llm_provider
    history = db.load_history(telefone, session_id, provider)

    blocks: list[dict[str, Any]] = []
    if not history:
        ctx_txt = _lead_context(telefone, nome_wa)
        if ctx_txt:
            blocks.append({"type": "text", "text": ctx_txt})
    nota = db.pop_note(telefone)
    if nota:
        blocks.append({"type": "text", "text": f"[Nota da equipa IATO, para seu contexto] {nota}"})
    blocks.append({"type": "text", "text": f"[Agora: {_agora()}]"})
    blocks.append({"type": "text", "text": "\n".join(textos)})

    ctx = ToolContext(telefone=telefone, nome_whatsapp=nome_wa)
    if provider == "gemini":
        try:
            novos, text, bloqueado = await llm_gemini.run_turn(
                history, blocks, SYSTEM_PROMPT, TOOLS, run_tool, ctx, MAX_TOOL_ROUNDS)
        except Exception:
            log.exception("Erro na API Gemini para %s", telefone)
            return await _falha_tecnica(ctx, textos)
        if bloqueado:
            novos.append({"role": "model", "parts": [{"text": FALLBACK_TECNICO}]})
            text = FALLBACK_TECNICO
            await run_tool(ctx, "transferir_para_humano", {
                "motivo": "agente_bloqueado", "urgencia": "normal",
                "resumo": "O modelo bloqueou a resposta. Ver transcrição da conversa."})
        db.append_messages(telefone, session_id, novos, provider)
        return _saida(telefone, text)

    user_msg = {"role": "user", "content": blocks}
    messages = [*history, user_msg]
    new_msgs: list[dict[str, Any]] = [user_msg]

    final_content: list[dict[str, Any]] = []
    try:
        for rnd in range(MAX_TOOL_ROUNDS + 1):
            resp = await _call_claude(messages, allow_tools=rnd < MAX_TOOL_ROUNDS)
            if resp.stop_reason == "refusal":
                log.warning("Recusa do modelo para %s: %s", telefone, getattr(resp, "stop_details", None))
                final_content = [{"type": "text", "text": FALLBACK_TECNICO}]
                new_msgs.append({"role": "assistant", "content": final_content})
                await run_tool(ctx, "transferir_para_humano", {
                    "motivo": "agente_bloqueado", "urgencia": "normal",
                    "resumo": "O modelo recusou responder. Ver transcrição da conversa."})
                break
            content = [b.to_dict() for b in resp.content]
            assistant = {"role": "assistant", "content": content}
            messages.append(assistant)
            new_msgs.append(assistant)
            final_content = content

            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason != "tool_use":
                break

            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                out, is_err = await run_tool(ctx, b.name, dict(b.input))
                log.info("tool %s(%s) -> %s", b.name, json.dumps(b.input, ensure_ascii=False)[:300], out[:300])
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": is_err})
            tool_msg = {"role": "user", "content": results}
            messages.append(tool_msg)
            new_msgs.append(tool_msg)
    except anthropic.APIError:
        log.exception("Erro na API do Claude para %s", telefone)
        return await _falha_tecnica(ctx, textos)

    db.append_messages(telefone, session_id, new_msgs)
    return _saida(telefone, _final_text(final_content))


async def _falha_tecnica(ctx: ToolContext, textos: list[str]) -> list[str]:
    # Não gravamos o turno incompleto: o histórico fica consistente para a próxima tentativa
    await run_tool(ctx, "transferir_para_humano", {
        "motivo": "agente_bloqueado", "urgencia": "alta",
        "resumo": "Falha técnica na API do modelo. O lead ficou sem resposta: " + " / ".join(textos)[:500]})
    return [FALLBACK_TECNICO]


def _saida(telefone: str, text: str) -> list[str]:
    if not text:
        return []
    if contains_price(text):
        log.error("BLOQUEADO: resposta com valores para %s: %r", telefone, text)
        text = RESPOSTA_PRECO_SEGURA
    return to_whatsapp(text)


async def check_llm() -> tuple[bool, str]:
    """Confirma que o LLM configurado responde (chave, modelo, saldo)."""
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            return False, "Falta GEMINI_API_KEY no .env"
        return await llm_gemini.check_ready()
    if not os.getenv("ANTHROPIC_API_KEY"):
        return False, "Falta ANTHROPIC_API_KEY no .env"
    try:
        await get_client().models.retrieve(settings.llm_model)
        return True, f"Claude pronto ({settings.llm_model})"
    except anthropic.AuthenticationError:
        return False, "ANTHROPIC_API_KEY recusada (inválida ou revogada)"
    except anthropic.NotFoundError:
        return False, f"Modelo '{settings.llm_model}' indisponível para esta chave"
    except anthropic.APIConnectionError:
        return False, "Sem ligação à API da Anthropic"
