"""Conversa com o agente no terminal, sem WhatsApp. Usa o Claude real (precisa de ANTHROPIC_API_KEY).

    python -m scripts.simular            # número de teste 244900000001
    python -m scripts.simular 2449XXXXXXXX

Comandos: /lead (ver CRM)  /reset (apagar conversa)  /sair
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

os.environ.setdefault("WHATSAPP_PROVIDER", "console")
os.environ.setdefault("CALENDAR_PROVIDER", "local")
os.environ.setdefault("SHEETS_ENABLED", "false")
os.environ["DATABASE_PATH"] = os.environ.get("SIM_DATABASE_PATH", "./data/simulacao.db")

from app import agent  # noqa: E402
from app.db import get_db  # noqa: E402


async def main() -> None:
    tel = sys.argv[1] if len(sys.argv) > 1 else "244900000001"
    db = get_db()
    print(f"Simulação IATO · lead +{tel} · escreva /sair para terminar\n")
    while True:
        try:
            txt = input("Lead > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not txt:
            continue
        if txt == "/sair":
            break
        if txt == "/lead":
            print(json.dumps(db.get_lead(tel), ensure_ascii=False, indent=2))
            continue
        if txt == "/reset":
            with db.lock:
                for t in ("messages", "conversations", "leads", "transcript", "handoffs"):
                    db.conn.execute(f"DELETE FROM {t} WHERE telefone=?", (tel,))
                db.conn.commit()
            print("(conversa apagada)\n")
            continue
        db.log(tel, "entrada", "lead", txt)
        respostas = await agent.respond(tel, [txt], "Lead de teste")
        if not respostas:
            print("IATO > (silêncio: a conversa está com a equipa)\n")
        for r in respostas:
            db.log(tel, "saida", "agente", r)
            print(f"IATO > {r}\n")


if __name__ == "__main__":
    asyncio.run(main())
