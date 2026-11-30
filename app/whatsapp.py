"""Adaptadores de WhatsApp: Cloud API (Meta), Evolution API e consola (testes)."""
from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("iato.whatsapp")

MEDIA_LABELS = {
    "audio": "um áudio",
    "voice": "um áudio",
    "image": "uma imagem",
    "video": "um vídeo",
    "document": "um documento",
    "sticker": "um sticker",
    "location": "uma localização",
    "contacts": "um contacto",
}


@dataclass
class IncomingMessage:
    telefone: str          # só dígitos, formato internacional (ex.: 2449XXXXXXXX)
    texto: str             # texto ou descrição do conteúdo não textual
    wa_id: str             # id da mensagem (para evitar duplicados)
    nome: str | None = None
    tipo: str = "text"


def _digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def _media_note(kind: str) -> str:
    label = MEDIA_LABELS.get(kind, "um conteúdo")
    return f"[O lead enviou {label}. O assistente só lê texto.]"


# ---------------------------------------------------------------- base
class WhatsAppClient:
    async def send_text(self, telefone: str, texto: str) -> None:
        raise NotImplementedError

    async def mark_read(self, wa_id: str) -> None:  # opcional
        return None


class ConsoleClient(WhatsAppClient):
    """Não envia nada: escreve no log. Útil para testar sem WhatsApp."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_text(self, telefone: str, texto: str) -> None:
        self.sent.append((telefone, texto))
        log.info("[CONSOLA → %s] %s", telefone, texto)


# ---------------------------------------------------------------- Cloud API
class CloudAPIClient(WhatsAppClient):
    def __init__(self) -> None:
        self.base = f"https://graph.facebook.com/{settings.wa_api_version}/{settings.wa_phone_number_id}"
        self.headers = {"Authorization": f"Bearer {settings.wa_access_token}"}

    async def _post(self, payload: dict[str, Any]) -> None:
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.post(f"{self.base}/messages", headers=self.headers, json=payload)
            if r.status_code >= 400:
                log.error("Cloud API %s: %s", r.status_code, r.text)
                r.raise_for_status()

    async def send_text(self, telefone: str, texto: str) -> None:
        await self._post({
            "messaging_product": "whatsapp",
            "to": telefone,
            "type": "text",
            "text": {"body": texto, "preview_url": True},
        })

    async def mark_read(self, wa_id: str) -> None:
        try:
            await self._post({"messaging_product": "whatsapp", "status": "read", "message_id": wa_id})
        except Exception:  # não é crítico
            log.debug("mark_read falhou", exc_info=True)


def verify_cloud_signature(body: bytes, header: str | None) -> bool:
    """Valida X-Hub-Signature-256. Sem WHATSAPP_APP_SECRET definido, aceita (modo desenvolvimento)."""
    if not settings.wa_app_secret:
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(settings.wa_app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def parse_cloud_webhook(payload: dict[str, Any]) -> list[IncomingMessage]:
    out: list[IncomingMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                kind = m.get("type", "text")
                if kind == "text":
                    texto = m.get("text", {}).get("body", "")
                elif kind == "interactive":
                    i = m.get("interactive", {})
                    texto = (i.get("button_reply") or i.get("list_reply") or {}).get("title", "")
                elif kind == "button":
                    texto = m.get("button", {}).get("text", "")
                else:
                    texto = _media_note(kind)
                if not texto:
                    continue
                tel = _digits(m.get("from", ""))
                out.append(IncomingMessage(tel, texto, m.get("id", ""), names.get(m.get("from")), kind))
    return out


# ---------------------------------------------------------------- Evolution API
class EvolutionClient(WhatsAppClient):
    def __init__(self) -> None:
        self.url = f"{settings.evolution_url}/message/sendText/{settings.evolution_instance}"
        self.headers = {"apikey": settings.evolution_api_key}

    async def send_text(self, telefone: str, texto: str) -> None:
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.post(self.url, headers=self.headers, json={"number": telefone, "text": texto})
            if r.status_code >= 400:
                log.error("Evolution API %s: %s", r.status_code, r.text)
                r.raise_for_status()


def parse_evolution_webhook(payload: dict[str, Any]) -> list[IncomingMessage]:
    event = str(payload.get("event", "")).lower().replace("_", ".")
    if event and event != "messages.upsert":
        return []
    items = payload.get("data")
    items = items if isinstance(items, list) else [items] if items else []
    out: list[IncomingMessage] = []
    for d in items:
        key = d.get("key", {})
        jid = key.get("remoteJid", "")
        if key.get("fromMe") or not jid.endswith("@s.whatsapp.net"):
            continue  # ignora as nossas mensagens, grupos e estados
        msg = d.get("message", {}) or {}
        texto = (
            msg.get("conversation")
            or (msg.get("extendedTextMessage") or {}).get("text")
            or (msg.get("buttonsResponseMessage") or {}).get("selectedDisplayText")
            or (msg.get("listResponseMessage") or {}).get("title")
        )
        kind = "text"
        if not texto:
            mt = str(d.get("messageType", ""))
            kind = next((k for k in MEDIA_LABELS if mt.lower().startswith(k)), "outro")
            texto = _media_note(kind)
        out.append(IncomingMessage(_digits(jid.split("@")[0]), texto, key.get("id", ""), d.get("pushName"), kind))
    return out


# ---------------------------------------------------------------- estado da ligação
async def whatsapp_status() -> dict[str, Any]:
    p = settings.whatsapp_provider
    async with httpx.AsyncClient(timeout=10) as http:
        if p == "evolution":
            r = await http.get(
                f"{settings.evolution_url}/instance/connectionState/{settings.evolution_instance}",
                headers={"apikey": settings.evolution_api_key},
            )
            state = (r.json().get("instance") or {}).get("state") if r.status_code == 200 else None
            return {"provider": p, "ligado": state == "open", "estado": state or f"http {r.status_code}"}
        if p == "cloud":
            r = await http.get(
                f"https://graph.facebook.com/{settings.wa_api_version}/{settings.wa_phone_number_id}",
                params={"fields": "id,display_phone_number,quality_rating"},
                headers={"Authorization": f"Bearer {settings.wa_access_token}"},
            )
            return {"provider": p, "ligado": r.status_code == 200,
                    "estado": r.json() if r.status_code == 200 else f"http {r.status_code}"}
    return {"provider": p, "ligado": True, "estado": "consola"}


# ---------------------------------------------------------------- fábrica
_client: WhatsAppClient | None = None


def get_whatsapp() -> WhatsAppClient:
    global _client
    if _client is None:
        p = settings.whatsapp_provider
        _client = CloudAPIClient() if p == "cloud" else EvolutionClient() if p == "evolution" else ConsoleClient()
    return _client


def set_whatsapp(client: WhatsAppClient) -> None:
    global _client
    _client = client
