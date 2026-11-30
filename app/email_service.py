"""Envio de e-mail: alertas à equipa, confirmações e lembretes de reunião.

EMAIL_PROVIDER=resend  → API do Resend (https://resend.com)
EMAIL_PROVIDER=smtp    → qualquer servidor SMTP (Gmail/Workspace, Zoho, Outlook...)
EMAIL_PROVIDER=console → só escreve no log (testes)
"""
from __future__ import annotations

import asyncio
import html
import logging
import smtplib
from email.message import EmailMessage

import httpx

from .config import settings

log = logging.getLogger("iato.email")

sent_console: list[dict] = []  # usado nos testes


ASSINATURA = (
    "\n\n—\nIATO · Ecossistema de crescimento digital\nConteúdo · Tráfego Pago · Branding · Audiovisual\n"
    f"WhatsApp {settings.wa_business_number_fmt} (https://wa.me/{settings.wa_business_number})\n"
    "Instagram @iato.ao · https://iato-961v98-preview.freebuff.site/"
)


def _html(texto: str) -> str:
    corpo = "<br>".join(html.escape(l) for l in texto.splitlines())
    return f'<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;color:#1a1a1a">{corpo}</div>'


async def send_email(to: list[str] | str, assunto: str, texto: str) -> bool:
    """Envia um e-mail em texto (com versão HTML simples). Devolve True se foi aceite."""
    destinatarios = [to] if isinstance(to, str) else [t for t in to if t]
    if not destinatarios:
        log.warning("E-mail sem destinatário: %s", assunto)
        return False
    p = settings.email_provider
    texto = texto + ASSINATURA
    try:
        if p == "resend":
            async with httpx.AsyncClient(timeout=20) as http:
                r = await http.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                    json={"from": settings.email_from, "to": destinatarios, "subject": assunto,
                          "text": texto, "html": _html(texto),
                          **({"reply_to": settings.email_reply_to} if settings.email_reply_to else {})},
                )
            if r.status_code >= 400:
                log.error("Resend %s: %s", r.status_code, r.text)
                return False
            return True
        if p == "smtp":
            await asyncio.to_thread(_smtp_send, destinatarios, assunto, texto)
            return True
        sent_console.append({"to": destinatarios, "assunto": assunto, "texto": texto})
        log.info("[E-MAIL CONSOLA → %s] %s\n%s", ", ".join(destinatarios), assunto, texto)
        return True
    except Exception:
        log.exception("Falha ao enviar e-mail '%s'", assunto)
        return False


def _smtp_send(to: list[str], assunto: str, texto: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.email_from
    msg["To"] = ", ".join(to)
    msg["Subject"] = assunto
    if settings.email_reply_to:
        msg["Reply-To"] = ", ".join(settings.email_reply_to)
    msg.set_content(texto)
    msg.add_alternative(_html(texto), subtype="html")
    if settings.smtp_port == 465:
        server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
        if settings.smtp_starttls:
            server.starttls()
    with server:
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)
