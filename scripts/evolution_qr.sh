#!/usr/bin/env bash
# Liga o número de WhatsApp à Evolution API e mostra o QR code no terminal.
#
#   ./scripts/evolution_qr.sh                 # QR code
#   ./scripts/evolution_qr.sh 2449XXXXXXXX    # código de emparelhamento (sem QR)
#
# Corre no servidor, na pasta do projecto, com os contentores já em cima.
# Precisa de: curl, jq, qrencode  (sudo apt install -y jq qrencode)
set -euo pipefail

cd "$(dirname "$0")/.."
[ -f .env ] || { echo "Falta o ficheiro .env"; exit 1; }

env_get() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }
API="http://127.0.0.1:8080"
KEY="$(env_get EVOLUTION_API_KEY)"
INSTANCE="$(env_get EVOLUTION_INSTANCE)"; INSTANCE="${INSTANCE:-iato}"
HOOK_TOKEN="$(env_get EVOLUTION_WEBHOOK_TOKEN)"
WEBHOOK_URL="http://agent:8000/webhook/evolution${HOOK_TOKEN:+?token=$HOOK_TOKEN}"
NUMBER="${1:-}"

for bin in curl jq qrencode; do
  command -v "$bin" >/dev/null || { echo "Instale primeiro: sudo apt install -y curl jq qrencode"; exit 1; }
done
[ -n "$KEY" ] || { echo "Defina EVOLUTION_API_KEY no .env"; exit 1; }

echo "→ A aguardar a Evolution API em $API ..."
for _ in $(seq 1 30); do
  curl -fsS "$API" >/dev/null 2>&1 && break
  sleep 2
done

state=$(curl -s -H "apikey: $KEY" "$API/instance/connectionState/$INSTANCE" | jq -r '.instance.state // empty' || true)
if [ "$state" = "open" ]; then
  echo "✓ A instância '$INSTANCE' já está ligada ao WhatsApp."
  exit 0
fi

if [ -z "$state" ]; then
  echo "→ A criar a instância '$INSTANCE' ..."
  curl -fsS -X POST "$API/instance/create" -H "apikey: $KEY" -H "Content-Type: application/json" -d "$(jq -n \
    --arg name "$INSTANCE" --arg url "$WEBHOOK_URL" '{
      instanceName: $name, integration: "WHATSAPP-BAILEYS", qrcode: true,
      rejectCall: true, msgCall: "Olá! Este número só responde por mensagem escrita.",
      groupsIgnore: true, alwaysOnline: false, readMessages: false, syncFullHistory: false,
      webhook: { enabled: true, url: $url, byEvents: false, base64: false, events: ["MESSAGES_UPSERT"] }
    }')" >/dev/null
fi

echo "→ A configurar o webhook para o agente ($WEBHOOK_URL) ..."
curl -fsS -X POST "$API/webhook/set/$INSTANCE" -H "apikey: $KEY" -H "Content-Type: application/json" -d "$(jq -n \
  --arg url "$WEBHOOK_URL" '{webhook: {enabled: true, url: $url, byEvents: false, base64: false, events: ["MESSAGES_UPSERT"]}}')" >/dev/null

echo
if [ -n "$NUMBER" ]; then
  code=$(curl -fsS -H "apikey: $KEY" "$API/instance/connect/$INSTANCE?number=$NUMBER" | jq -r '.pairingCode // empty')
  echo "No telemóvel: WhatsApp → Dispositivos ligados → Ligar dispositivo → Ligar com número de telefone"
  echo "Código: ${code:-(não devolvido; tente sem número para usar o QR)}"
else
  echo "No telemóvel: WhatsApp → Dispositivos ligados → Ligar dispositivo → leia o QR abaixo."
  echo "O QR muda a cada ~40 s; este script mostra o novo até ligar."
  for _ in $(seq 1 6); do
    qr=$(curl -fsS -H "apikey: $KEY" "$API/instance/connect/$INSTANCE" | jq -r '.code // empty')
    [ -n "$qr" ] && qrencode -t ansiutf8 "$qr"
    for _ in $(seq 1 20); do
      sleep 2
      state=$(curl -s -H "apikey: $KEY" "$API/instance/connectionState/$INSTANCE" | jq -r '.instance.state // empty')
      if [ "$state" = "open" ]; then
        echo "✓ WhatsApp ligado. O agente já está a receber mensagens."
        exit 0
      fi
    done
    echo "→ Novo QR:"
  done
fi

echo "Estado actual: ${state:-desconhecido}. Corra o script outra vez se ainda não ligou."
