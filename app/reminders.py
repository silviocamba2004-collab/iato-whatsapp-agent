"""Lembretes de reunião ao cliente (por e-mail; por WhatsApp quando houver modelo aprovado).

Corre em segundo plano dentro do servidor, de minuto a minuto.
Por omissão envia 24 h e 1 h antes (REMINDER_HOURS=24,1).

Porquê não usar só os lembretes do Google Calendar: esses só chegam ao dono da agenda
(os CEOs). Os convidados recebem lembretes conforme as definições deles, se usarem Google.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta

from .calendar_service import label
from .config import settings
from .db import get_db, now_utc
from .email_service import send_email
from .whatsapp import enviar_template_whatsapp

log = logging.getLogger("iato.lembretes")

# Nome do modelo de lembrete aprovado na Meta (opcional). Corpo sugerido:
#   "Olá, {{1}}. Lembramos a sua conversa de diagnóstico com a IATO: {{2}}. {{3}}"
TEMPLATE_LEMBRETE = os.getenv("WHATSAPP_TEMPLATE_LEMBRETE", "")


def _quando_txt(h: float) -> str:
    return "amanhã" if h >= 20 else "dentro de 1 hora" if h <= 1 else f"dentro de {h:g} horas"


def texto_lembrete(lead: dict, start: datetime, h: float) -> str:
    modalidade = lead.get("reuniao_modalidade") or "videochamada"
    local = lead.get("reuniao_local")
    onde = {
        "videochamada": f"Link da videochamada: {local}" if local else "Enviamos o link antes da reunião.",
        "presencial": f"Morada: {local}" if local else "Confirmamos a morada por WhatsApp.",
        "chamada": f"Ligamos para +{lead['telefone']}.",
    }.get(modalidade, "")
    return (
        f"Olá, {lead.get('nome') or ''}.\n\n"
        f"Lembramos a nossa conversa de diagnóstico {_quando_txt(h)}: {label(start)} (hora de Luanda).\n"
        f"{onde}\n\n"
        "Se precisar de mudar a hora, responda-nos no WhatsApp.\n\nAté já,\nEquipa IATO"
    )


async def check_once() -> int:
    """Envia os lembretes devidos. Devolve quantos foram enviados."""
    db = get_db()
    enviados = 0
    for lead in db.upcoming_meetings():
        start = datetime.fromisoformat(lead["reuniao_inicio"])
        falta = start - now_utc()
        feitos: list[float] = json.loads(lead.get("lembretes_enviados") or "[]")
        devidos = [h for h in settings.reminder_hours if h not in feitos and falta <= timedelta(hours=h)]
        if not devidos:
            continue
        h = min(devidos)  # se o servidor esteve em baixo, envia só o lembrete mais próximo
        ok = False
        if lead.get("email"):
            ok = await send_email(lead["email"], f"Lembrete: conversa de diagnóstico IATO — {label(start)}",
                                  texto_lembrete(lead, start, h))
        if TEMPLATE_LEMBRETE:
            ok = await enviar_template_whatsapp(lead["telefone"], TEMPLATE_LEMBRETE, [
                lead.get("nome") or "olá", label(start),
                "Se precisar de mudar a hora, responda a esta mensagem.",
            ]) or ok
        # Marca como tratado mesmo sem canal disponível, para não repetir a cada minuto
        db.upsert_lead(lead["telefone"], {"lembretes_enviados": feitos + devidos})
        enviados += int(ok)
        log.info("Lembrete %sh para %s: %s", h, lead["telefone"], "enviado" if ok else "sem canal")
    return enviados


async def run_forever(intervalo: float = 60) -> None:
    if not settings.reminders_enabled:
        return
    while True:
        try:
            await check_once()
        except Exception:
            log.exception("Erro no ciclo de lembretes")
        await asyncio.sleep(intervalo)
