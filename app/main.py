"""Servidor FastAPI: webhooks de WhatsApp, debounce e endpoints de administração."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from . import agent, reminders
from .config import settings
from .db import get_db
from .debounce import Debouncer
from .whatsapp import (
    IncomingMessage, WhatsAppError, get_whatsapp, parse_cloud_webhook, parse_openwa_webhook, verify_cloud_signature,
    whatsapp_status,
)

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("iato")


# ---------------------------------------------------------------- processamento
async def process_batch(telefone: str, msgs: list[IncomingMessage]) -> None:
    nome = next((m.nome for m in reversed(msgs) if m.nome), None)
    respostas = await agent.respond(telefone, [m.texto for m in msgs], nome)
    wa = get_whatsapp()
    db = get_db()
    for r in respostas:
        try:
            await wa.send_text(telefone, r)
        except WhatsAppError as e:
            log.error("Não foi possível enviar a %s: %s", telefone, e)
            db.log(telefone, "saida", "sistema", f"[FALHA DE ENVIO] {e.message}: {r}")
            break
        db.log(telefone, "saida", "agente", r)
    db.touch(telefone)


# Pedidos para não receber mais mensagens (respeitá-los protege a qualidade do número)
OPT_OUT = {"parar", "pare", "stop", "sair", "nao quero mais mensagens", "remover"}
MSG_OPT_OUT = "Combinado. Não voltamos a escrever-lhe. Se mudar de ideias, basta enviar «Olá»."


def _normalizar(texto: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", texto.lower().strip(" .!?"))
    return "".join(c for c in t if not unicodedata.combining(c))


debouncer: Debouncer[IncomingMessage] = Debouncer(settings.debounce_seconds, process_batch)


async def handle_incoming(msg: IncomingMessage) -> None:
    db = get_db()
    if not db.log(msg.telefone, "entrada", "lead", msg.texto, msg.wa_id or None):
        return  # webhook repetido
    conv = db.get_conversation(msg.telefone)
    db.touch(msg.telefone)
    if _normalizar(msg.texto) in OPT_OUT:
        db.set_mode(msg.telefone, "optout")
        await get_whatsapp().send_text(msg.telefone, MSG_OPT_OUT)
        db.log(msg.telefone, "saida", "sistema", MSG_OPT_OUT)
        return
    if conv["modo"] == "optout":  # voltou a escrever: retoma a conversa
        db.set_mode(msg.telefone, "agente")
    elif conv["modo"] == "humano":
        log.info("Conversa %s está com a equipa; assistente em silêncio.", msg.telefone)
        return
    if msg.wa_id:
        await get_whatsapp().mark_read(msg.wa_id)
    debouncer.push(msg.telefone, msg)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_db()
    log.info("IATO agente pronto · whatsapp=%s · agenda=%s · modelo=%s",
             settings.whatsapp_provider, settings.calendar_provider, settings.llm_model)
    if settings.whatsapp_provider == "openwa":
        log.warning("WHATSAPP_PROVIDER=openwa: modo de TESTES, não oficial. "
                    "Use um número de testes; em produção use a Cloud API (cloud).")
    tarefa_lembretes = asyncio.create_task(reminders.run_forever())
    yield
    tarefa_lembretes.cancel()
    await debouncer.drain()


# Sem /docs em produção: não expomos o mapa da API publicamente
app = FastAPI(title="IATO · Agente de WhatsApp", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health() -> JSONResponse:
    """Para UptimeRobot / Docker: 200 se o servidor e a base de dados respondem, 503 se não."""
    try:
        get_db().conn.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    body = {"ok": db_ok, "db": db_ok, "whatsapp": settings.whatsapp_provider, "agenda": settings.calendar_provider}
    return JSONResponse(body, status_code=200 if db_ok else 503)


@app.get("/health/whatsapp")
async def health_whatsapp() -> JSONResponse:
    """200 se o número está activo na Meta e com qualidade não vermelha; 503 caso contrário."""
    try:
        estado = await whatsapp_status()
    except Exception as e:
        estado = {"ligado": False, "erro": type(e).__name__}
    return JSONResponse(estado, status_code=200 if estado.get("ligado") else 503)


# ---------------------------------------------------------------- WhatsApp Cloud API
@app.get("/webhook/whatsapp")
async def cloud_verify(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
):
    if mode == "subscribe" and settings.wa_verify_token and token == settings.wa_verify_token:
        return PlainTextResponse(challenge)
    raise HTTPException(403, "Token de verificação inválido")


@app.post("/webhook/whatsapp")
async def cloud_webhook(request: Request, x_hub_signature_256: str | None = Header(None)):
    body = await request.body()
    if not verify_cloud_signature(body, x_hub_signature_256):
        raise HTTPException(401, "Assinatura inválida")
    for m in parse_cloud_webhook(json.loads(body or b"{}")):
        await handle_incoming(m)
    return {"ok": True}  # responder rápido; a Meta repete webhooks lentos


# ---------------------------------------------------------------- openWA (SÓ TESTES)
@app.post("/webhook/openwa")
async def openwa_webhook(request: Request, x_bridge_token: str | None = Header(None)):
    """Mensagens vindas da ponte openWA (openwa-bridge/). Só aceite com WHATSAPP_PROVIDER=openwa."""
    if settings.whatsapp_provider != "openwa":
        raise HTTPException(404, "Não encontrado")
    if not settings.openwa_bridge_token or x_bridge_token != settings.openwa_bridge_token:
        raise HTTPException(401, "Token da ponte inválido")
    for m in parse_openwa_webhook(await request.json()):
        await handle_incoming(m)
    return {"ok": True}


# ---------------------------------------------------------------- administração
def admin(authorization: str = Header("")) -> None:
    if not settings.admin_token or authorization != f"Bearer {settings.admin_token}":
        raise HTTPException(401, "Não autorizado")


class Nota(BaseModel):
    nota: str | None = None


class Texto(BaseModel):
    texto: str


@app.get("/admin/leads", dependencies=[Depends(admin)])
async def admin_leads():
    return get_db().list_leads()


@app.get("/admin/transferencias", dependencies=[Depends(admin)])
async def admin_handoffs():
    return get_db().open_handoffs()


@app.get("/admin/conversas/{telefone}", dependencies=[Depends(admin)])
async def admin_conversa(telefone: str):
    db = get_db()
    conv = db.get_conversation(telefone)
    return {"modo": conv["modo"], "lead": db.get_lead(telefone), "mensagens": db.transcript(telefone)}


@app.post("/admin/conversas/{telefone}/assumir", dependencies=[Depends(admin)])
async def admin_assumir(telefone: str):
    get_db().set_mode(telefone, "humano")
    return {"ok": True, "modo": "humano"}


@app.post("/admin/conversas/{telefone}/enviar", dependencies=[Depends(admin)])
async def admin_enviar(telefone: str, body: Texto):
    """Envia uma mensagem como equipa (e põe a conversa em modo humano)."""
    db = get_db()
    db.set_mode(telefone, "humano")
    try:
        await get_whatsapp().send_text(telefone, body.texto)
    except WhatsAppError as e:
        if e.fora_da_janela:
            raise HTTPException(409, "Passaram mais de 24 h desde a última mensagem do lead. "
                                     "A Meta só permite escrever-lhe com um modelo aprovado.") from e
        raise HTTPException(502, f"A Meta recusou o envio: {e.message}") from e
    db.log(telefone, "saida", "humano", body.texto)
    return {"ok": True}


@app.post("/admin/conversas/{telefone}/devolver", dependencies=[Depends(admin)])
async def admin_devolver(telefone: str, body: Nota | None = None):
    """Devolve a conversa ao assistente. A nota (opcional) entra no contexto do próximo turno."""
    db = get_db()
    humanas = [t["texto"] for t in db.transcript(telefone, 20) if t["autor"] == "humano"]
    partes = []
    if humanas:
        partes.append("Últimas mensagens enviadas pela equipa: " + " | ".join(humanas[-5:]))
    if body and body.nota:
        partes.append(body.nota)
    db.set_note(telefone, " ".join(partes) or None)
    db.set_mode(telefone, "agente")
    db.resolve_handoffs(telefone)
    return {"ok": True, "modo": "agente"}
