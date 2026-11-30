// Ponte openWA → agente IATO
//
// ⚠️  SÓ PARA TESTES. O openWA liga-se ao WhatsApp Web e NÃO é uma API oficial da Meta:
//     o número usado pode ser bloqueado. Use um número de testes, nunca o número oficial da IATO.
//     Em produção use a WhatsApp Cloud API (WHATSAPP_PROVIDER=cloud).
//
// O que faz:
//   1. Abre uma sessão do WhatsApp Web com o openWA v5 (mostra o QR code no terminal).
//   2. Cada mensagem recebida é enviada ao agente: POST {OPENWA_AGENT_WEBHOOK}  (cabeçalho X-Bridge-Token)
//   3. O agente responde através desta ponte:    POST /send {telefone, texto}  (cabeçalho X-Bridge-Token)
//   4. GET /health indica se o WhatsApp está ligado.
//
// Porquê uma ponte: na v5 o servidor do openWA ainda não envia webhooks (a opção --webhook
// não está ligada), por isso usamos a biblioteca directamente (client.onMessage / client.sendText).

import http from "node:http";

const env = process.env;
const cfg = {
  agentWebhook: env.OPENWA_AGENT_WEBHOOK || "http://127.0.0.1:8000/webhook/openwa",
  token: env.OPENWA_BRIDGE_TOKEN || "",
  host: env.OPENWA_BRIDGE_HOST || "127.0.0.1",
  port: Number(env.OPENWA_BRIDGE_PORT || 8002),
  sessionId: env.OPENWA_SESSION_ID || "iato-teste",
  sessionDir: env.OPENWA_SESSION_DIR || "./sessao",
  chromePath: env.OPENWA_CHROME_PATH || undefined,
  officialNumber: (env.WHATSAPP_BUSINESS_NUMBER || "244927032359").replace(/\D/g, ""),
  allowOfficial: env.OPENWA_ALLOW_OFFICIAL_NUMBER === "true",
};

if (!cfg.token) {
  console.error("✗ Defina OPENWA_BRIDGE_TOKEN no .env (o mesmo valor no agente e na ponte).");
  process.exit(1);
}

const digits = (s) => String(s ?? "").split("@")[0].replace(/\D/g, "");
const chatIds = new Map(); // telefone → chatId original (pode ser @c.us ou @lid)
let client = null;
let ready = false;
let state = "a iniciar";

// ------------------------------------------------------------------ envio ao agente
async function postToAgent(payload) {
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const r = await fetch(cfg.agentWebhook, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Bridge-Token": cfg.token },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(10_000),
      });
      if (r.ok) return;
      console.error(`agente respondeu ${r.status}: ${await r.text()}`);
      if (r.status < 500) return; // erro de configuração: não adianta repetir
    } catch (e) {
      console.error(`agente inacessível (${attempt}/3): ${e.message}`);
    }
    await new Promise((res) => setTimeout(res, 1000 * 2 ** (attempt - 1)));
  }
}

// ------------------------------------------------------------------ servidor HTTP da ponte
function reply(res, code, obj) {
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(JSON.stringify(obj));
}

async function readJson(req) {
  let body = "";
  for await (const chunk of req) {
    body += chunk;
    if (body.length > 100_000) throw new Error("pedido demasiado grande");
  }
  return JSON.parse(body || "{}");
}

const server = http.createServer(async (req, res) => {
  try {
    if (req.method === "GET" && req.url === "/health") {
      let estado = state;
      if (client && ready) estado = await client.getConnectionState().catch(() => "desconhecido");
      return reply(res, 200, { ligado: ready && estado === "CONNECTED", estado, provider: "openwa" });
    }
    if (req.method === "POST" && req.url === "/send") {
      if (req.headers["x-bridge-token"] !== cfg.token) return reply(res, 401, { erro: "token inválido" });
      if (!ready) return reply(res, 503, { erro: "WhatsApp ainda não está ligado" });
      const { telefone, texto } = await readJson(req);
      const tel = digits(telefone);
      if (!tel || !texto) return reply(res, 400, { erro: "telefone e texto são obrigatórios" });
      const chatId = chatIds.get(tel) || `${tel}@c.us`;
      const id = await client.sendText(chatId, String(texto));
      return reply(res, 200, { ok: true, id });
    }
    reply(res, 404, { erro: "não encontrado" });
  } catch (e) {
    console.error("erro na ponte:", e);
    reply(res, 500, { erro: e.message });
  }
});

server.listen(cfg.port, cfg.host, () => {
  console.log(`Ponte openWA em http://${cfg.host}:${cfg.port}  →  agente: ${cfg.agentWebhook}`);
  console.log("⚠️  SÓ PARA TESTES: use um número de testes, nunca o número oficial da IATO.");
});

// ------------------------------------------------------------------ sessão do WhatsApp
const options = {
  sessionId: cfg.sessionId,
  sessionDataPath: cfg.sessionDir,
  headless: true,
  multiDevice: true,
  qrTimeout: 0,          // espera pelo QR o tempo que for preciso
  authTimeout: 0,
  killProcessOnBrowserClose: true,
  skipUpdateCheck: true,
  chromiumArgs: ["--no-sandbox", "--disable-dev-shm-usage"],
};
if (cfg.chromePath) options.executablePath = cfg.chromePath;

console.log("A abrir o WhatsApp Web… leia o QR code em: WhatsApp → Dispositivos ligados → Ligar dispositivo");
try {
  // Import dinâmico: assim também apanhamos erros ao carregar o openWA (ex.: falta do zstd)
  const wa = await import("@open-wa/wa-automate");
  // Opcional: grava o texto do QR num ficheiro (para gerar uma imagem e ler noutro ecrã)
  if (env.OPENWA_QR_FILE) {
    const { writeFileSync } = await import("node:fs");
    const base = wa.getCliOutputSink();
    wa.setCliOutputSink({
      ...base,
      write: (e) => base.write(e),
      status: (u) => base.status(u),
      qr: (p) => {
        base.qr(p);
        writeFileSync(env.OPENWA_QR_FILE, p.qr);
      },
    });
  }
  client = await wa.create(options);
} catch (e) {
  const msg = String(e?.message || e);
  console.error(`\n✗ Não foi possível abrir o WhatsApp Web: ${msg}`);
  if (/ERR_TUNNEL|ERR_NAME|ERR_INTERNET|ERR_CONNECTION/.test(msg))
    console.error("  → Sem acesso a https://web.whatsapp.com a partir desta máquina (internet, firewall ou proxy).");
  if (/zstd/i.test(msg)) console.error("  → Instale o zstd: sudo apt install zstd  (macOS: brew install zstd)");
  if (/executable|browser|chrome/i.test(msg))
    console.error("  → Chrome/Chromium não encontrado: defina OPENWA_CHROME_PATH com o caminho do executável.");
  process.exit(1); // o PM2/Docker volta a arrancar a ponte
}

const host = digits(await client.getHostNumber().catch(() => ""));
if (host && host === cfg.officialNumber && !cfg.allowOfficial) {
  console.error(
    `\n✗ Este WhatsApp é o número OFICIAL da IATO (+${host}). Por segurança, a ponte openWA não o usa:\n` +
    "  o openWA não é oficial e o número pode ser bloqueado pela Meta.\n" +
    "  No telemóvel, remova este dispositivo em «Dispositivos ligados» e ligue um número de testes.\n" +
    "  (Só se aceitar o risco: OPENWA_ALLOW_OFFICIAL_NUMBER=true)\n",
  );
  process.exit(2);
}

ready = true;
state = "CONNECTED";
console.log(`✓ WhatsApp ligado (+${host || "?"}). A reencaminhar mensagens para o agente.`);

client.onStateChanged((s) => {
  state = s;
  console.log(`estado do WhatsApp: ${s}`);
});

client.onMessage(async (m) => {
  // Ignora as nossas mensagens, grupos, estados e listas de difusão
  if (m.fromMe || m.isGroupMsg || m.broadcast || String(m.from).includes("status@broadcast")) return;
  const telefone = digits(m.from);
  if (!telefone) return;
  chatIds.set(telefone, m.from);
  await postToAgent({
    telefone,
    texto: m.type === "chat" ? m.body : (m.type?.endsWith("_response") ? m.body : ""),
    tipo: m.type,
    wa_id: m.id,
    nome: m.sender?.pushname || m.notifyName || null,
  });
});
