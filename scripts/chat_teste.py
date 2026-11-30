"""Chat de teste no terminal: fale com o agente da IATO como se fosse um cliente no WhatsApp.

Usa o Claude real (ANTHROPIC_API_KEY do .env) e passa pelo mesmo caminho de uma mensagem vinda
da Meta: agrupamento, memória, ferramentas, bloqueio de preços, transferência e opt-out.
Nada é enviado para fora: o WhatsApp, o e-mail e a agenda são simulados, salvo se pedir o contrário.

    python -m scripts.chat_teste
    python -m scripts.chat_teste --numero 2449XXXXXXXX --nome "Ana"
    python -m scripts.chat_teste --agenda-google      # usa o Google Calendar real do .env
    python -m scripts.chat_teste --emails-reais       # envia e-mails a sério (SMTP/Resend do .env)

Escreva /ajuda dentro do chat para ver os comandos.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

p = argparse.ArgumentParser(description="Chat de teste com o agente IATO")
p.add_argument("--numero", default="244900000001", help="o seu número de teste (só dígitos, ex.: 2449XXXXXXXX)")
p.add_argument("--nome", default="Cliente Teste", help="nome do perfil de WhatsApp simulado")
p.add_argument("--agenda-google", action="store_true", help="usar o Google Calendar real (cria eventos!)")
p.add_argument("--emails-reais", action="store_true", help="enviar e-mails reais (confirmações e alertas)")
p.add_argument("--novo", action="store_true", help="começar do zero (apaga a conversa deste número)")
args = p.parse_args()

os.environ.update({
    "WHATSAPP_PROVIDER": "console",
    "DATABASE_PATH": str(ROOT / "data" / "chat_teste.db"),
    "SHEETS_ENABLED": "false",
    "REMINDERS_ENABLED": "false",
    "DEBOUNCE_SECONDS": "1.5",
    "LOG_LEVEL": "ERROR",
})
if not args.agenda_google:
    os.environ["CALENDAR_PROVIDER"] = "local"
if not args.emails_reais:
    os.environ["EMAIL_PROVIDER"] = "console"
    os.environ.setdefault("TEAM_ALERT_EMAILS", "equipa@teste.local")
    if not os.environ["TEAM_ALERT_EMAILS"].strip():
        os.environ["TEAM_ALERT_EMAILS"] = "equipa@teste.local"

sys.path.insert(0, str(ROOT))
from app import agent, email_service, main  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import get_db  # noqa: E402
from app.whatsapp import ConsoleClient, IncomingMessage, set_whatsapp  # noqa: E402

# ---------------------------------------------------------------- aparência
COR = sys.stdout.isatty()
def c(code: str, t: str) -> str: return f"\033[{code}m{t}\033[0m" if COR else t
VERDE, CINZA, AZUL, AMARELO, VERMELHO, NEGRITO = "32", "90", "36", "33", "31", "1"

AJUDA = f"""
{c(NEGRITO, 'Comandos')}
  (texto normal)        envia uma mensagem como cliente
  msg1 || msg2          envia várias mensagens seguidas (testa o agrupamento)
  /lead                 mostra o registo do lead no CRM
  /agenda               reuniões marcadas na agenda de teste
  /emails               mostra o texto completo dos e-mails enviados
  /equipa <texto>       responde como a equipa (a conversa passa para humano)
  /devolver [nota]      devolve a conversa ao agente, com nota opcional
  /novo                 apaga esta conversa e o lead e recomeça
  /ajuda · /sair
"""

wa = ConsoleClient()
set_whatsapp(wa)
TEL = "".join(ch for ch in args.numero if ch.isdigit())


# Mostra cada ferramenta que o agente chama, com o resultado
_run_tool = agent.run_tool
async def run_tool_visivel(ctx, name, tool_args):
    out, is_err = await _run_tool(ctx, name, tool_args)
    args_txt = json.dumps({k: v for k, v in tool_args.items() if v not in (None, [], {})}, ensure_ascii=False)
    print(c(AZUL, f"   🔧 {name} {args_txt[:400]}"))
    try:
        res = json.loads(out)
        if name == "verificar_agenda":
            resumo = "; ".join(h["descricao"] for h in res.get("horarios", [])) or res.get("nota", "")
        else:
            resumo = json.dumps(res, ensure_ascii=False)
    except ValueError:
        resumo = out
    print(c(VERMELHO if is_err else CINZA, f"      ↳ {resumo[:400]}"))
    return out, is_err
agent.run_tool = run_tool_visivel


def novos_emails(desde: int) -> None:
    for m in email_service.sent_console[desde:]:
        print(c(AMARELO, f"   ✉  e-mail → {', '.join(m['to'])}: {m['assunto']}"))


async def enviar(textos: list[str]) -> None:
    n_wa, n_mail = len(wa.sent), len(email_service.sent_console)
    for t in textos:
        await main.handle_incoming(IncomingMessage(TEL, t, f"teste-{uuid.uuid4().hex}", args.nome))
    print(c(CINZA, "   … a escrever"))
    await asyncio.sleep(settings.debounce_seconds + 0.1)
    await main.debouncer.drain()
    for num, txt in wa.sent[n_wa:]:
        if num == TEL:
            print(c(VERDE, "IATO › ") + txt.replace("\n", "\n       "))
    novos_emails(n_mail)
    if get_db().get_conversation(TEL)["modo"] == "humano":
        print(c(AMARELO, "   ⏸  conversa entregue à equipa: o agente fica calado. Use /equipa ou /devolver."))


def apagar_conversa() -> None:
    db = get_db()
    with db.lock:
        for tabela in ("messages", "conversations", "leads", "transcript", "handoffs"):
            db.conn.execute(f"DELETE FROM {tabela} WHERE telefone=?", (TEL,))
        db.conn.commit()


async def loop() -> None:
    if not os.getenv("ANTHROPIC_API_KEY"):
        print("Falta ANTHROPIC_API_KEY no .env. Copie .env.example para .env e preencha a chave.")
        return
    # Confirma a chave e o modelo antes de começar (não gasta tokens)
    import anthropic
    try:
        await agent.get_client().models.retrieve(settings.llm_model)
    except anthropic.AuthenticationError:
        print("A ANTHROPIC_API_KEY do .env foi recusada (inválida ou revogada). Gere outra em console.anthropic.com.")
        return
    except anthropic.NotFoundError:
        print(f"O modelo '{settings.llm_model}' não está disponível para esta chave. Ajuste LLM_MODEL no .env.")
        return
    except anthropic.APIConnectionError:
        print("Sem ligação à API da Anthropic. Verifique a internet.")
        return
    if args.novo:
        apagar_conversa()
    print(c(NEGRITO, "\nIATO · chat de teste do agente de WhatsApp"))
    print(c(CINZA, f"Você: +{TEL} ({args.nome}) · número IATO: {settings.wa_business_number_fmt}"))
    print(c(CINZA, f"Modelo: {settings.llm_model} · agenda: {settings.calendar_provider} · "
                   f"e-mail: {settings.email_provider} · base de teste: data/chat_teste.db"))
    print(c(CINZA, "Escreva /ajuda para ver os comandos.\n"))
    while True:
        try:
            linha = await asyncio.to_thread(input, c(NEGRITO, "Você › "))
        except (EOFError, KeyboardInterrupt):
            print()
            break
        linha = linha.strip()
        if not linha:
            continue
        if linha in ("/sair", "/exit"):
            break
        if linha == "/ajuda":
            print(AJUDA)
        elif linha == "/lead":
            lead = get_db().get_lead(TEL)
            print(json.dumps(lead, ensure_ascii=False, indent=2) if lead else "  (ainda sem registo no CRM)")
        elif linha == "/agenda":
            with get_db().lock:
                rows = get_db().conn.execute("SELECT inicio, titulo FROM local_events ORDER BY inicio").fetchall()
            print("\n".join(f"  {r['inicio']}  {r['titulo']}" for r in rows) or "  (sem reuniões na agenda de teste)")
        elif linha == "/emails":
            for m in email_service.sent_console:
                print(c(AMARELO, f"\n── Para: {', '.join(m['to'])}\n── Assunto: {m['assunto']}\n") + m["texto"])
            if not email_service.sent_console:
                print("  (nenhum e-mail nesta sessão)")
        elif linha.startswith("/equipa "):
            texto = linha.removeprefix("/equipa ").strip()
            get_db().set_mode(TEL, "humano")
            get_db().log(TEL, "saida", "humano", texto)
            print(c(AMARELO, "Equipa › ") + texto)
        elif linha.startswith("/devolver"):
            nota = linha.removeprefix("/devolver").strip() or None
            humanas = [t["texto"] for t in get_db().transcript(TEL, 20) if t["autor"] == "humano"]
            partes = (["Últimas mensagens enviadas pela equipa: " + " | ".join(humanas[-5:])] if humanas else []) + \
                     ([nota] if nota else [])
            get_db().set_note(TEL, " ".join(partes) or None)
            get_db().set_mode(TEL, "agente")
            get_db().resolve_handoffs(TEL)
            print(c(CINZA, "   ▶  conversa devolvida ao agente"))
        elif linha == "/novo":
            apagar_conversa()
            print(c(CINZA, "   (conversa e lead apagados)"))
        elif linha.startswith("/"):
            print("Comando desconhecido. Escreva /ajuda.")
        else:
            await enviar([t.strip() for t in linha.split("||") if t.strip()])
    await main.debouncer.drain()


if __name__ == "__main__":
    asyncio.run(loop())
