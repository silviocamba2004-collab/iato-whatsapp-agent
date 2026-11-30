"""Teste ponta a ponta pela camada HTTP: webhooks assinados como a Meta, Claude com respostas programadas.

Não gasta API nem envia nada para fora. Verifica 32 comportamentos: assinatura, agrupamento, memória,
marcação, e-mails, lembretes, bloqueio de preços, transferência, administração, opt-out e novas tentativas.

    python -m scripts.teste_e2e
"""
import asyncio, hashlib, hmac, json, os, sys, tempfile, time

TMP = tempfile.mkdtemp()
os.environ.update({
    "WHATSAPP_PROVIDER": "cloud", "WHATSAPP_APP_SECRET": "segredo-app", "WHATSAPP_VERIFY_TOKEN": "verif",
    "ADMIN_TOKEN": "adm", "EMAIL_PROVIDER": "console", "CALENDAR_PROVIDER": "local", "SHEETS_ENABLED": "false",
    "DATABASE_PATH": os.path.join(TMP, "e2e.db"), "LLM_PROVIDER": "anthropic", "GEMINI_API_KEY": "", "DEBOUNCE_SECONDS": "0.3", "MEETING_MIN_NOTICE_HOURS": "0",
    "MEETING_BLOCKED_DATES": "", "REMINDERS_ENABLED": "false", "LLM_RETRY_DELAYS": "0.01,0.01,0.01",
    "TEAM_ALERT_EMAILS": "Equipa IATO <a@iato.test>,Equipa IATO <b@iato.test>",
    "EMAIL_REPLY_TO": "Equipa IATO <a@iato.test>",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
from app import agent, email_service, main, reminders  # noqa: E402
from app.db import get_db  # noqa: E402
from app.whatsapp import ConsoleClient, set_whatsapp  # noqa: E402

wa = ConsoleClient(); set_whatsapp(wa)
results = []


def check(nome, ok, info=""):
    results.append((nome, bool(ok)))
    print(f"{'✓' if ok else '✗'} {nome}" + (f"  [{info}]" if not ok and info else ""))


# ---------------- Claude programado: decide pela última mensagem do lead
class B:
    def __init__(self, **k): self.__dict__.update(k)
    def to_dict(self):
        return {"type": "text", "text": self.text} if self.type == "text" else \
               {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


class R:
    def __init__(self, blocks, stop): self.content, self.stop_reason = blocks, stop


def T(t): return R([B(type="text", text=t)], "end_turn")
def U(name, args, i): return R([B(type="tool_use", id=i, name=name, input=args)], "tool_use")


calls = []
def cerebro(messages):
    calls.append(list(messages))
    last = messages[-1]
    if last["role"] == "user" and last["content"][0].get("type") == "tool_result":
        res = json.loads(last["content"][0]["content"])
        tid = last["content"][0]["tool_use_id"]
        if tid == "agenda":
            return U("agendar_reuniao", {"inicio": res["horarios"][0]["inicio"], "modalidade": "videochamada",
                     "nome": "Carlos", "empresa": "Clínica Sorriso", "email": "carlos@sorriso.test",
                     "resumo_lead": "Clínica dentária; quer mais pacientes."}, "marca")
        if tid == "marca":
            return T(f"Ficou marcado para {res['quando']}, por videochamada. Enviei a confirmação para o seu e-mail.")
        if tid == "transf":
            return T("Vou passar a sua mensagem à equipa da IATO, que lhe responde em breve.")
        return T("Ok.")
    txt = last["content"][-1].get("text", "").lower()  # só o texto do lead (último bloco)
    if "marcar" in txt:
        return U("verificar_agenda", {"data_inicio": None, "data_fim": None, "periodo": "qualquer"}, "agenda")
    if "factura" in txt:
        return U("transferir_para_humano", {"motivo": "cliente_existente", "resumo": "Cliente com factura errada.",
                                            "urgencia": "normal"}, "transf")
    if "preço" in txt:
        return T("O pacote mensal fica em 250 000 Kz.")  # o modelo "erra" de propósito
    if "contexto" in txt:
        return T("Retomo a partir da nota da equipa.")
    return T("Olá! Sou o assistente virtual da IATO. O que vende e a quem?")


class FakeMsgs:
    async def create(self, **kw): return cerebro(kw["messages"])
class Fake:
    messages = FakeMsgs(); beta = type("b", (), {"messages": FakeMsgs()})()
agent.set_client(Fake())


def payload(tel, texto, mid, tipo="text"):
    msg = {"from": tel, "id": mid, "type": tipo}
    msg.update({"text": {"body": texto}} if tipo == "text" else {tipo: {}})
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "1"},
        "contacts": [{"wa_id": tel, "profile": {"name": "Carlos"}}], "messages": [msg]}}]}]}


def assinar(body: bytes):
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(b"segredo-app", body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


async def enviar(c, tel, texto, mid, tipo="text"):
    body = json.dumps(payload(tel, texto, mid, tipo)).encode()
    return await c.post("/webhook/whatsapp", content=body, headers=assinar(body))


async def esperar():
    await asyncio.sleep(0.45); await main.debouncer.drain()


def enviados(tel): return [t for n, t in wa.sent if n == tel]


async def run():
    get_db()
    A = {"Authorization": "Bearer adm"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
        # --- saúde e verificação da Meta
        r = await c.get("/health"); check("GET /health → 200", r.status_code == 200 and r.json()["db"])
        r = await c.get("/webhook/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verif", "hub.challenge": "42"})
        check("Verificação do webhook (token certo) devolve o challenge", r.text == "42")
        r = await c.get("/webhook/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "42"})
        check("Verificação do webhook (token errado) → 403", r.status_code == 403)
        body = json.dumps(payload("244911000001", "Olá", "m0")).encode()
        r = await c.post("/webhook/whatsapp", content=body, headers={"Content-Type": "application/json"})
        check("Webhook sem assinatura → 401", r.status_code == 401)
        r = await c.post("/webhook/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=00", "Content-Type": "application/json"})
        check("Webhook com assinatura falsa → 401", r.status_code == 401)
        check("/docs desactivado → 404", (await c.get("/docs")).status_code == 404)
        check("/webhook/evolution removido → 404", (await c.post("/webhook/evolution")).status_code == 404)

        # --- debounce: 3 mensagens seguidas = 1 resposta
        n0 = len(calls); t0 = time.monotonic()
        for i, t in enumerate(["Olá", "tenho uma clínica", "em Talatona"]):
            r = await enviar(c, "244911000001", t, f"d{i}")
        resp_ms = (time.monotonic() - t0) * 1000
        await esperar()
        check("Webhook responde rápido à Meta (<1 s para 3 mensagens)", resp_ms < 1000, f"{resp_ms:.0f} ms")
        check("Debounce: 3 mensagens → 1 chamada ao Claude", len(calls) - n0 == 1, str(len(calls) - n0))
        juntas = calls[-1][-1]["content"][-1]["text"]
        check("Debounce: textos juntos pela ordem", juntas == "Olá\ntenho uma clínica\nem Talatona", juntas)
        check("Resposta enviada ao lead", len(enviados("244911000001")) == 1)
        primeiro = calls[-1][-1]["content"]
        check("Contexto: nome do perfil e data/hora injectados", any("Carlos" in b.get("text", "") for b in primeiro)
              and any("[Agora:" in b.get("text", "") for b in primeiro))

        # --- webhook repetido pela Meta
        n0 = len(calls)
        await enviar(c, "244911000001", "Olá", "d0"); await esperar()
        check("Webhook repetido (mesmo id) é ignorado", len(calls) == n0)

        # --- memória: segunda volta usa o histórico
        await enviar(c, "244911000001", "obrigado", "d9"); await esperar()
        check("Memória: o histórico do turno anterior é reenviado", len(calls[-1]) == 3, str(len(calls[-1])))

        # --- marcação completa
        await enviar(c, "244922000002", "Quero marcar o diagnóstico", "b1"); await esperar()
        lead = get_db().get_lead("244922000002") or {}
        check("Marcação: lead em 'Conversa marcada' com e-mail", lead.get("fase") == "Conversa marcada"
              and lead.get("email") == "carlos@sorriso.test", str(lead.get("fase")))
        check("Marcação: resposta final enviada", "Ficou marcado" in (enviados("244922000002") or [""])[-1])
        mails = email_service.sent_console
        conf = [m for m in mails if m["to"] == ["carlos@sorriso.test"]]
        equipa = [m for m in mails if "Nova reunião" in m["assunto"]]
        check("E-mail de confirmação ao cliente", len(conf) == 1)
        check("E-mail à equipa (2 destinatários com nome)", equipa and len(equipa[0]["to"]) == 2, str(equipa[:1]))
        check("Assinatura IATO nos e-mails", conf and "Instagram @iato.ao" in conf[0]["texto"])
        r = await c.get("/admin/leads", headers=A)
        check("Admin: lead visível em /admin/leads", any(l["telefone"] == "244922000002" for l in r.json()))

        # --- lembretes (simula a reunião daqui a 50 min)
        from datetime import datetime, timedelta
        from app.config import settings
        get_db().upsert_lead("244922000002", {"reuniao_inicio": (datetime.now(settings.tz) + timedelta(minutes=50)).isoformat(),
                                              "lembretes_enviados": "[]"})
        n = await reminders.check_once(); n2 = await reminders.check_once()
        check("Lembrete de 1 h enviado uma só vez", n == 1 and n2 == 0, f"{n},{n2}")

        # --- bloqueio de preços
        await enviar(c, "244933000003", "Qual é o preço?", "p1"); await esperar()
        out = enviados("244933000003")[-1]
        check("Bloqueio de preços: valor substituído pelo convite", out == agent.RESPOSTA_PRECO_SEGURA, out)

        # --- transferência para humano
        await enviar(c, "244944000004", "Já sou cliente e a factura veio errada", "h1"); await esperar()
        alerta = [m for m in email_service.sent_console if "Atendimento humano" in m["assunto"]]
        check("Transferência: alerta por e-mail à equipa", alerta and "wa.me/244944000004" in alerta[-1]["texto"])
        n0 = len(calls)
        await enviar(c, "244944000004", "Estão aí?", "h2"); await esperar()
        check("Transferência: agente fica calado", len(calls) == n0)
        r = await c.get("/admin/transferencias", headers=A)
        check("Admin: transferência pendente listada", any(h["telefone"] == "244944000004" for h in r.json()))
        r = await c.post("/admin/conversas/244944000004/enviar", headers=A, json={"texto": "Olá, sou da equipa."})
        check("Admin: equipa envia mensagem", r.status_code == 200 and enviados("244944000004")[-1] == "Olá, sou da equipa.")
        r = await c.post("/admin/conversas/244944000004/devolver", headers=A, json={"nota": "Factura corrigida."})
        check("Admin: devolver ao agente", r.json().get("modo") == "agente")
        await enviar(c, "244944000004", "Obrigado, e agora? contexto", "h3"); await esperar()
        blocos = " ".join(b.get("text", "") for b in calls[-1][-1]["content"])
        check("Nota da equipa entra no contexto do agente", "Factura corrigida." in blocos and "Olá, sou da equipa." in blocos)
        check("Admin sem token → 401", (await c.get("/admin/leads")).status_code == 401)

        # --- opt-out e mensagens não textuais
        await enviar(c, "244955000005", "PARAR", "o1"); await esperar()
        check("Opt-out: confirmação enviada", enviados("244955000005")[-1] == main.MSG_OPT_OUT)
        await enviar(c, "244966000006", "", "a1", tipo="audio"); await esperar()
        check("Áudio: o agente recebe a nota e responde", calls and "áudio" in calls[-1][-1]["content"][-1]["text"])

        # --- falha da API: 2 erros e depois sucesso
        import anthropic
        req = httpx.Request("POST", "https://api.anthropic.com")
        falhas = {"n": 0}
        orig = FakeMsgs.create
        async def instavel(self, **kw):
            if falhas["n"] < 2:
                falhas["n"] += 1
                raise anthropic.InternalServerError("overloaded", response=httpx.Response(529, request=req), body=None)
            return await orig(self, **kw)
        FakeMsgs.create = instavel
        await enviar(c, "244977000007", "Olá", "r1"); await esperar()
        FakeMsgs.create = orig
        check("Retry: recupera de 2 falhas (529) sem transferir", enviados("244977000007")
              and get_db().get_conversation("244977000007")["modo"] == "agente")

    ok = sum(r for _, r in results)
    print(f"\n{ok}/{len(results)} verificações passaram")
    return 0 if ok == len(results) else 1

sys.exit(asyncio.run(run()))
