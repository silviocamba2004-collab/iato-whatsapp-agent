"""Simula a Meta: envia ao servidor um webhook da WhatsApp Cloud API, com o payload oficial e assinado.

    python -m scripts.enviar_webhook "Olá, quero saber mais"
    python -m scripts.enviar_webhook "Olá" --numero 2449XXXXXXXX --nome "Ana"
    python -m scripts.enviar_webhook "Olá" --url https://o-seu-tunel.trycloudflare.com/webhook/whatsapp
    python -m scripts.enviar_webhook --ver-payload "Olá"        # só mostra o JSON e o curl equivalente

A assinatura X-Hub-Signature-256 usa o WHATSAPP_APP_SECRET do .env (tal como a Meta faz).
A resposta do agente aparece nos logs do servidor (com WHATSAPP_PROVIDER=console) ou no seu
WhatsApp (com WHATSAPP_PROVIDER=cloud e o seu número registado como destinatário de teste).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shlex
import time
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def payload(numero: str, nome: str, texto: str) -> dict:
    """Formato exacto de um webhook 'messages' da WhatsApp Cloud API."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "WHATSAPP_BUSINESS_ACCOUNT_ID",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {
                        "display_phone_number": os.getenv("WHATSAPP_BUSINESS_NUMBER", "244927032359"),
                        "phone_number_id": os.getenv("WHATSAPP_PHONE_NUMBER_ID", "PHONE_NUMBER_ID"),
                    },
                    "contacts": [{"profile": {"name": nome}, "wa_id": numero}],
                    "messages": [{
                        "from": numero,
                        "id": f"wamid.TESTE{uuid.uuid4().hex}",
                        "timestamp": str(int(time.time())),
                        "type": "text",
                        "text": {"body": texto},
                    }],
                },
            }],
        }],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Envia um webhook simulado da Meta ao agente")
    ap.add_argument("texto", help="mensagem do cliente")
    ap.add_argument("--numero", default="244900000001", help="número do cliente (só dígitos)")
    ap.add_argument("--nome", default="Cliente Teste")
    ap.add_argument("--url", default="http://localhost:8000/webhook/whatsapp")
    ap.add_argument("--ver-payload", action="store_true", help="mostra o JSON e o comando curl, sem enviar")
    a = ap.parse_args()

    body = json.dumps(payload(a.numero, a.nome, a.texto), ensure_ascii=False).encode()
    secret = os.getenv("WHATSAPP_APP_SECRET", "")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    if a.ver_payload:
        print(json.dumps(json.loads(body), ensure_ascii=False, indent=2))
        hdr = " ".join(f"-H {shlex.quote(f'{k}: {v}')}" for k, v in headers.items())
        print(f"\ncurl -X POST {a.url} {hdr} --data-binary {shlex.quote(body.decode())}")
        return

    r = httpx.post(a.url, content=body, headers=headers, timeout=15)
    print(f"HTTP {r.status_code}: {r.text}")
    if r.status_code == 401:
        print("→ Assinatura recusada: o WHATSAPP_APP_SECRET deste .env tem de ser igual ao do servidor.")
    elif r.status_code == 200:
        print("→ Recebido. A resposta do agente aparece nos logs do servidor dentro de ~8 s (DEBOUNCE_SECONDS).")


if __name__ == "__main__":
    main()
