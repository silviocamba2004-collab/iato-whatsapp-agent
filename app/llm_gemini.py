"""Fornecedor alternativo de LLM: Google Gemini (API REST generateContent com function calling).

Activa-se com LLM_PROVIDER=gemini + GEMINI_API_KEY. O histórico é guardado no formato nativo da
Gemini (role user/model + parts), incluindo as thoughtSignature que a API exige de volta nas
chamadas de ferramentas.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("iato.gemini")

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Motivos de paragem que significam "a resposta foi bloqueada"
BLOQUEIOS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}


class GeminiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Gemini HTTP {status}: {message}")
        self.status, self.message = status, message

    @property
    def retryable(self) -> bool:
        return self.status in (408, 429, 500, 502, 503, 504)


def function_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """As nossas ferramentas (JSON Schema) → declarações da Gemini."""
    return [{"name": t["name"], "description": t["description"], "parametersJsonSchema": t["input_schema"]}
            for t in tools]


async def generate(system: str, contents: list[dict[str, Any]], tools: list[dict[str, Any]],
                   allow_tools: bool = True) -> dict[str, Any]:
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "tools": [{"functionDeclarations": function_declarations(tools)}],
        "toolConfig": {"functionCallingConfig": {"mode": "AUTO" if allow_tools else "NONE"}},
        "generationConfig": {"maxOutputTokens": settings.llm_max_tokens},
    }
    delays = settings.llm_retry_delays
    for attempt in range(len(delays) + 1):
        try:
            async with httpx.AsyncClient(timeout=90) as http:
                r = await http.post(API.format(model=settings.gemini_model), json=body,
                                    headers={"x-goog-api-key": settings.gemini_api_key})
            if r.status_code == 200:
                return r.json()
            try:
                msg = r.json().get("error", {}).get("message", r.text)
            except ValueError:
                msg = r.text
            err: Exception = GeminiError(r.status_code, msg)
            retry = err.retryable
        except (httpx.TransportError, httpx.TimeoutException) as e:
            err, retry = e, True
        if attempt == len(delays) or not retry:
            raise err
        log.warning("API Gemini falhou (%s); nova tentativa em %ss (%d/%d)",
                    err, delays[attempt], attempt + 1, len(delays))
        await asyncio.sleep(delays[attempt])
    raise RuntimeError("inalcançável")


def to_parts(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"text": b["text"]} for b in blocks if b.get("type") == "text" and b.get("text")]


def final_text(content: dict[str, Any]) -> str:
    return "\n\n".join(p["text"] for p in content.get("parts", [])
                       if p.get("text", "").strip() and not p.get("thought"))


async def run_turn(history: list[dict[str, Any]], user_blocks: list[dict[str, Any]], system: str,
                   tools: list[dict[str, Any]], run_tool, ctx, max_rounds: int) -> tuple[list[dict], str, bool]:
    """Executa um turno completo. Devolve (mensagens novas a gravar, texto final, bloqueado?)."""
    user_msg = {"role": "user", "parts": to_parts(user_blocks)}
    contents = [*history, user_msg]
    novos: list[dict[str, Any]] = [user_msg]
    texto = ""
    for rnd in range(max_rounds + 1):
        resp = await generate(system, contents, tools, allow_tools=rnd < max_rounds)
        bloqueio = (resp.get("promptFeedback") or {}).get("blockReason")
        cand = (resp.get("candidates") or [None])[0]
        if bloqueio or not cand or cand.get("finishReason") in BLOQUEIOS:
            log.warning("Gemini bloqueou a resposta: %s", bloqueio or (cand or {}).get("finishReason"))
            return novos, "", True
        content = cand.get("content") or {"parts": []}
        content["role"] = "model"
        content.setdefault("parts", [])
        contents.append(content)
        novos.append(content)
        texto = final_text(content)
        chamadas = [p["functionCall"] for p in content["parts"] if "functionCall" in p]
        if not chamadas:
            break
        respostas = []
        for fc in chamadas:
            out, _ = await run_tool(ctx, fc["name"], dict(fc.get("args") or {}))
            try:
                resultado = json.loads(out)
            except ValueError:
                resultado = {"resultado": out}
            fr: dict[str, Any] = {"name": fc["name"], "response": resultado if isinstance(resultado, dict)
                                  else {"resultado": resultado}}
            if fc.get("id"):
                fr["id"] = fc["id"]
            respostas.append({"functionResponse": fr})
            log.info("tool %s(%s) -> %s", fc["name"], json.dumps(fc.get("args"), ensure_ascii=False)[:300], out[:300])
        tool_msg = {"role": "user", "parts": respostas}
        contents.append(tool_msg)
        novos.append(tool_msg)
    return novos, texto, False


async def check_ready() -> tuple[bool, str]:
    """Confirma a chave, o modelo e o saldo com um pedido mínimo."""
    try:
        await generate("Responde só: ok", [{"role": "user", "parts": [{"text": "ok?"}]}], [], allow_tools=False)
        return True, f"Gemini pronta ({settings.gemini_model})"
    except GeminiError as e:
        dicas = {400: "pedido ou chave inválidos", 401: "chave inválida", 403: "chave sem permissão para a API",
                 402: "sem créditos no projecto Google: carregue saldo em https://ai.studio/projects",
                 404: f"modelo '{settings.gemini_model}' não existe", 429: "limite de pedidos/quota atingido"}
        return False, f"Gemini HTTP {e.status}: {dicas.get(e.status, e.message[:160])}"
    except httpx.HTTPError as e:
        return False, f"Sem ligação à API Gemini: {type(e).__name__}"
