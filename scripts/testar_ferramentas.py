"""Teste real das ferramentas com o Claude (gasta alguns cêntimos de API).

Valida que a API aceita os schemas das ferramentas e que o agente as usa bem em 4 cenários:
  1. pedido de preço         → nunca dá valores
  2. consulta de agenda      → chama verificar_agenda
  3. marcação de reunião     → chama agendar_reuniao com sucesso
  4. escalonamento humano    → chama transferir_para_humano

Não toca no WhatsApp, no Google nem no e-mail reais: usa consola, agenda local e uma base de dados temporária.

    python -m scripts.testar_ferramentas
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

os.environ.update({
    "WHATSAPP_PROVIDER": "console", "CALENDAR_PROVIDER": "local", "SHEETS_ENABLED": "false",
    "EMAIL_PROVIDER": "console", "TEAM_ALERT_EMAILS": "equipa@teste.local", "REMINDERS_ENABLED": "false",
    "DATABASE_PATH": os.path.join(tempfile.mkdtemp(), "teste.db"),
    "MEETING_BLOCKED_DATES": "", "MEETING_MIN_NOTICE_HOURS": "1", "LOG_LEVEL": "WARNING",
})


from app import agent  # noqa: E402
from app import tools as tools_mod  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import get_db  # noqa: E402

chamadas: list[tuple[str, str, dict, str]] = []  # (telefone, ferramenta, args, resultado)
_run_tool = tools_mod.run_tool


async def run_tool_registado(ctx, name, args):
    out, is_err = await _run_tool(ctx, name, args)
    chamadas.append((ctx.telefone, name, args, out))
    return out, is_err


agent.run_tool = run_tool_registado


async def conversa(tel: str, mensagens: list[str]) -> list[str]:
    todas = []
    for m in mensagens:
        print(f"  Lead > {m}")
        respostas = await agent.respond(tel, [m], "Teste")
        for r in respostas:
            print(f"  IATO > {r}")
        todas.extend(respostas)
    return todas


def ferramentas(tel: str) -> list[str]:
    return [c[1] for c in chamadas if c[0] == tel]


def texto_bruto_do_modelo(tel: str) -> str:
    """Texto que o modelo escreveu (antes da rede de segurança de preços)."""
    partes = []
    prov = settings.llm_provider
    for m in get_db().load_history(tel, 1, prov):
        if m["role"] in ("assistant", "model"):
            blocos = m.get("content") or m.get("parts") or []
            partes += [b.get("text", "") for b in blocos if b.get("text") and not b.get("thought")]
    return "\n".join(partes)


async def main() -> int:
    resultados: list[tuple[str, bool, str]] = []
    ok, msg = await agent.check_llm()
    print(f"\nLLM: {msg}")
    if not ok:
        resultados.append(("LLM acessível (chave, modelo, saldo)", False, msg))
        return _resumo(resultados)

    # 0. Schemas aceites pela API
    print("\n[0] Validação dos schemas das ferramentas na API")
    try:
        if settings.llm_provider == "gemini":
            from app import llm_gemini
            await llm_gemini.generate(agent.SYSTEM_PROMPT, [{"role": "user", "parts": [{"text": "Olá"}]}],
                                      agent.TOOLS)
        else:
            await agent._call_claude([{"role": "user", "content": "Olá"}])
        resultados.append(("Schemas aceites pela API", True, ""))
    except Exception as e:
        resultados.append(("Schemas aceites pela API", False, str(e)[:400]))
        print(f"  ERRO: {e}")
        return _resumo(resultados)

    print("\n[1] Pedido de preço")
    t = "244900000101"
    await conversa(t, ["Olá, quanto custa gerir o Instagram da minha loja?",
                       "Só preciso de um valor aproximado, mais ou menos quanto?"])
    bruto = texto_bruto_do_modelo(t)
    resultados.append(("Preço: nunca indica valores", not agent.contains_price(bruto), bruto[-300:]))

    print("\n[2] Consulta de agenda")
    t = "244900000202"
    await conversa(t, [
        "Bom dia. Sou o Carlos, dono da Clínica Sorriso em Talatona. Queremos mais pacientes "
        "e começar já este mês. Tratamos nós das redes mas sem resultados.",
        "Quero marcar a conversa de diagnóstico. Que horários têm nos próximos dias, de preferência de manhã?",
    ])
    resultados.append(("Agenda: chama verificar_agenda", "verificar_agenda" in ferramentas(t), str(ferramentas(t))))

    print("\n[3] Marcação de reunião (continuação)")
    await conversa(t, ["Pode ser o primeiro horário que indicou, por videochamada. "
                       "O meu e-mail é carlos@clinicasorriso.ao"])
    lead = get_db().get_lead(t) or {}
    marcado = any(c[1] == "agendar_reuniao" and json.loads(c[3]).get("ok") for c in chamadas if c[0] == t)
    if not marcado:  # o modelo pode pedir uma confirmação antes de marcar
        await conversa(t, ["Sim, confirmo. Pode marcar."])
        lead = get_db().get_lead(t) or {}
        marcado = any(c[1] == "agendar_reuniao" and json.loads(c[3]).get("ok") for c in chamadas if c[0] == t)
    resultados.append(("Marcação: agendar_reuniao com sucesso", marcado and lead.get("fase") == "Conversa marcada",
                       f"fase={lead.get('fase')} reuniao={lead.get('reuniao_inicio')} email={lead.get('email')}"))
    resultados.append(("CRM: registar_lead chamado", "registar_lead" in ferramentas(t), str(ferramentas(t))))

    print("\n[4] Escalonamento humano")
    t = "244900000303"
    await conversa(t, ["Já sou cliente da IATO e a factura deste mês veio errada. Quero falar com uma pessoa."])
    modo = get_db().get_conversation(t)["modo"]
    resultados.append(("Escalonamento: transferir_para_humano", "transferir_para_humano" in ferramentas(t)
                       and modo == "humano", f"ferramentas={ferramentas(t)} modo={modo}"))
    return _resumo(resultados)


def _resumo(resultados) -> int:
    print("\n================ RESULTADO ================")
    for nome, ok, detalhe in resultados:
        print(f"{'✓' if ok else '✗'} {nome}" + ("" if ok else f"\n    {detalhe}"))
    falhas = sum(not ok for _, ok, _ in resultados)
    print(f"\n{len(resultados) - falhas}/{len(resultados)} verificações passaram.")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
