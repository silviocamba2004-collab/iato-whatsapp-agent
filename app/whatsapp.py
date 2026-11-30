"""WhatsApp Cloud API oficial da Meta, ponte openWA (só testes) e cliente de consola."""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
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

# Erros da Cloud API com significado próprio
ERR_FORA_DA_JANELA = 131047      # passaram 24 h desde a última mensagem do contacto
ERR_LIMITE_TAXA = {130429, 131056, 80007}


class WhatsAppError(Exception):
    def __init__(self, status: int, code: int | None, message: str):
        super().__init__(f"{status} [{code}] {message}")
        self.status, self.code, self.message = status, code, message

    @property
    def fora_da_janela(self) -> bool:
        return self.code == ERR_FORA_DA_JANELA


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
    return f"[O lead enviou {MEDIA_LABELS.get(kind, 'um conteúdo')}. O assistente só lê texto.]"


def template_param(text: str, limit: int = 900) -> str:
    """Parâmetros de modelos não aceitam quebras de linha, tabs nem 4+ espaços seguidos."""
    text = re.sub(r"[\r\n\t]+", " · ", text)
    text = re.sub(r" {4,}", "   ", text).strip()
    return text[:limit] or "-"


# ---------------------------------------------------------------- base
class WhatsAppClient:
    async def send_text(self, telefone: str, texto: str) -> None:
        raise NotImplementedError

    async def send_template(self, telefone: str, nome: str, lingua: str, params: list[str]) -> None:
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

    async def send_template(self, telefone: str, nome: str, lingua: str, params: list[str]) -> None:
        texto = f"[modelo {nome}/{lingua}] " + " | ".join(params)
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
            try:
                err = r.json().get("error", {})
            except ValueError:
                err = {}
            code = err.get("code")
            msg = err.get("error_data", {}).get("details") or err.get("message") or r.text
            if code in ERR_LIMITE_TAXA:
                log.error("Limite de envio da Meta atingido (%s). Reduza o volume.", code)
            raise WhatsAppError(r.status_code, code, msg)

    async def send_text(self, telefone: str, texto: str) -> None:
        await self._post({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": telefone,
            "type": "text",
            "text": {"body": texto, "preview_url": True},
        })

    async def send_template(self, telefone: str, nome: str, lingua: str, params: list[str]) -> None:
        await self._post({
            "messaging_product": "whatsapp",
            "to": telefone,
            "type": "template",
            "template": {
                "name": nome,
                "language": {"code": lingua},
                "components": [{
                    "type": "body",
                    "parameters": [{"type": "text", "text": template_param(p)} for p in params],
                }],
            },
        })

    async def mark_read(self, wa_id: str) -> None:
        try:
            await self._post({"messaging_product": "whatsapp", "status": "read", "message_id": wa_id})
        except Exception:  # não é crítico
            log.debug("mark_read falhou", exc_info=True)


def verify_cloud_signature(body: bytes, header: str | None) -> bool:
    """Valida X-Hub-Signature-256 com o App Secret.

    Sem WHATSAPP_APP_SECRET, só aceita em modo consola (testes locais).
    """
    if not settings.wa_app_secret:
        return settings.whatsapp_provider != "cloud"
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(settings.wa_app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def parse_cloud_webhook(payload: dict[str, Any]) -> list[IncomingMessage]:
    out: list[IncomingMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            _log_statuses(value.get("statuses", []))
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
                elif kind in ("reaction", "unsupported", "system"):
                    continue  # reacções e eventos de sistema não pedem resposta
                else:
                    texto = _media_note(kind)
                if not texto:
                    continue
                tel = _digits(m.get("from", ""))
                out.append(IncomingMessage(tel, texto, m.get("id", ""), names.get(m.get("from")), kind))
    return out


def _log_statuses(statuses: list[dict[str, Any]]) -> None:
    """Regista falhas de entrega: ajudam a detectar problemas antes de afectarem o número."""
    for s in statuses:
        if s.get("status") == "failed":
            for e in s.get("errors", []):
                log.warning("Entrega falhou para %s: [%s] %s", s.get("recipient_id"), e.get("code"),
                            e.get("title") or e.get("message"))


# ---------------------------------------------------------------- openWA (SÓ TESTES)
# O openWA liga-se ao WhatsApp Web e não é oficial: o número pode ser bloqueado pela Meta.
# A ponte (openwa-bridge/) recusa o número oficial da IATO.
OPENWA_TIPOS = {"ptt": "voice", "vcard": "contacts", "multi_vcard": "contacts"}


class OpenWABridgeClient(WhatsAppClient):
    def __init__(self) -> None:
        self.url = settings.openwa_bridge_url
        self.headers = {"X-Bridge-Token": settings.openwa_bridge_token}

    async def send_text(self, telefone: str, texto: str) -> None:
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(f"{self.url}/send", headers=self.headers,
                                json={"telefone": telefone, "texto": texto})
        if r.status_code >= 400:
            raise WhatsAppError(r.status_code, None, r.text)

    async def send_template(self, telefone: str, nome: str, lingua: str, params: list[str]) -> None:
        # No WhatsApp Web não há modelos: envia o texto das variáveis (só para testes)
        await self.send_text(telefone, " ".join(params))


def parse_openwa_webhook(payload: dict[str, Any]) -> list[IncomingMessage]:
    tel = _digits(str(payload.get("telefone", "")))
    if not tel:
        return []
    tipo = str(payload.get("tipo") or "chat")
    texto = str(payload.get("texto") or "").strip()
    if tipo in ("revoked", "unknown", "event_response"):
        return []
    if not texto:
        texto = _media_note(OPENWA_TIPOS.get(tipo, tipo))
    return [IncomingMessage(tel, texto, str(payload.get("wa_id") or ""), payload.get("nome"),
                            "text" if tipo == "chat" else tipo)]


# ---------------------------------------------------------------- modelos (fora das 24 h)
async def enviar_template_whatsapp(telefone: str, nome_template: str, variaveis: list[str],
                                   lingua: str | None = None) -> bool:
    """Envia um modelo aprovado na Meta. É a única forma de escrever a um contacto 24 h depois
    da última mensagem dele (lembretes, seguimentos).

    `variaveis` preenche {{1}}, {{2}}, ... do corpo do modelo, pela ordem.
    Devolve True se a Meta aceitou o envio.
    """
    from .db import get_db  # import local: evita ciclo de imports

    lingua = lingua or settings.wa_template_lang
    try:
        await get_whatsapp().send_template(telefone, nome_template, lingua, variaveis)
    except WhatsAppError as e:
        log.error("Modelo '%s' não enviado a %s: %s", nome_template, telefone, e)
        return False
    get_db().log(telefone, "saida", "sistema", f"[modelo {nome_template}] " + " | ".join(variaveis))
    return True


# ---------------------------------------------------------------- estado do número
async def whatsapp_status() -> dict[str, Any]:
    if settings.whatsapp_provider == "openwa":
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.get(f"{settings.openwa_bridge_url}/health")
        info = r.json() if r.status_code == 200 else {"ligado": False, "estado": f"http {r.status_code}"}
        return {"provider": "openwa (testes)", "ligado": bool(info.get("ligado")), "estado": info.get("estado")}
    if settings.whatsapp_provider != "cloud":
        return {"provider": settings.whatsapp_provider, "ligado": True, "estado": "consola"}
    async with httpx.AsyncClient(timeout=10) as http:
        r = await http.get(
            f"https://graph.facebook.com/{settings.wa_api_version}/{settings.wa_phone_number_id}",
            params={"fields": "display_phone_number,verified_name,quality_rating,messaging_limit_tier,status"},
            headers={"Authorization": f"Bearer {settings.wa_access_token}"},
        )
    if r.status_code != 200:
        return {"provider": "cloud", "ligado": False, "estado": f"http {r.status_code}"}
    info = r.json()
    # Qualidade RED = risco de restrições; tratamos como alerta para o UptimeRobot
    ok = info.get("quality_rating", "GREEN") != "RED" and info.get("status", "CONNECTED") in ("CONNECTED", None)
    return {"provider": "cloud", "ligado": ok, "estado": info}


# ---------------------------------------------------------------- fábrica
_client: WhatsAppClient | None = None


def get_whatsapp() -> WhatsAppClient:
    global _client
    if _client is None:
        p = settings.whatsapp_provider
        _client = CloudAPIClient() if p == "cloud" else OpenWABridgeClient() if p == "openwa" else ConsoleClient()
    return _client


def set_whatsapp(client: WhatsAppClient) -> None:
    global _client
    _client = client
