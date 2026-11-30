"""Testes ponta a ponta com um Claude simulado (não gastam API)."""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

os.environ.update({
    "WHATSAPP_PROVIDER": "console", "CALENDAR_PROVIDER": "local", "SHEETS_ENABLED": "false",
    "DATABASE_PATH": ":memory:", "DEBOUNCE_SECONDS": "0.05", "MEETING_BLOCKED_DATES": "",
    "MEETING_MIN_NOTICE_HOURS": "0", "EMAIL_PROVIDER": "console", "TEAM_ALERT_EMAILS": "equipa@iato.test",
    "LLM_RETRY_DELAYS": "0.01,0.01,0.01", "REMINDERS_ENABLED": "false",
    # Isolados do .env local: nunca chamam APIs reais
    "LLM_PROVIDER": "anthropic", "GEMINI_API_KEY": "", "WHATSAPP_APP_SECRET": "", "OPENWA_BRIDGE_TOKEN": "",
})

import pytest  # noqa: E402

import anthropic  # noqa: E402
import httpx  # noqa: E402

from app import agent, calendar_service, email_service, main, reminders  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import DB, set_db  # noqa: E402
from app.whatsapp import (  # noqa: E402
    ConsoleClient, IncomingMessage, enviar_template_whatsapp, parse_cloud_webhook, set_whatsapp,
)


# ---------------------------------------------------------------- Claude simulado
@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        if self.type == "text":
            return {"type": "text", "text": self.text}
        return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


@dataclass
class Resp:
    content: list[Block]
    stop_reason: str


class FakeMessages:
    def __init__(self, script):
        self.script = script  # função(messages) -> Resp
        self.calls: list[dict] = []

    async def create(self, **kw):
        self.calls.append(kw)
        return self.script(kw["messages"])


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)
        self.beta = type("B", (), {"messages": self.messages})()


@pytest.fixture(autouse=True)
def fresh():
    set_db(DB(":memory:"))
    wa = ConsoleClient()
    set_whatsapp(wa)
    calendar_service.set_calendar(calendar_service.LocalCalendar())
    main.debouncer.delay = 0.05
    email_service.sent_console.clear()
    yield wa


def text(t: str) -> Resp:
    return Resp([Block("text", text=t)], "end_turn")


def tool(name: str, args: dict, tid: str = "t1") -> Resp:
    return Resp([Block("tool_use", id=tid, name=name, input=args)], "tool_use")


def last_tool_result(messages) -> dict:
    return json.loads(messages[-1]["content"][0]["content"])


# ---------------------------------------------------------------- testes
async def test_debounce_agrupa_mensagens_seguidas(fresh):
    seen = []

    def script(messages):
        seen.append(messages[-1]["content"][-1]["text"])
        return text("Olá. Sou o assistente virtual da IATO. O que vende e a quem?")

    agent.set_client(FakeClient(script))
    for i, t in enumerate(["Olá", "tenho uma loja", "de roupa em Luanda"]):
        await main.handle_incoming(IncomingMessage("244911111111", t, f"w{i}", "Ana"))
    await asyncio.sleep(0.15)
    await main.debouncer.drain()
    assert seen == ["Olá\ntenho uma loja\nde roupa em Luanda"]  # uma só chamada
    assert len(fresh.sent) == 1


async def test_webhook_duplicado_ignorado(fresh):
    calls = []
    agent.set_client(FakeClient(lambda m: calls.append(1) or text("Olá.")))
    m = IncomingMessage("244922222222", "Olá", "dup-1")
    await main.handle_incoming(m)
    await main.handle_incoming(m)
    await asyncio.sleep(0.1)
    await main.debouncer.drain()
    assert len(calls) == 1


async def test_fluxo_completo_agenda_e_crm(fresh):
    state: dict[str, Any] = {}

    def script(messages):
        n = len(messages)
        if n == 1:
            return tool("registar_lead", {
                "nome": "Carlos", "empresa": "Clínica Sorriso", "sector": "saúde", "perfil": "dono_negocio",
                "origem": None, "presenca_actual": None, "objectivo": "mais pacientes", "momento": "este mês",
                "decisor": "o próprio", "areas_interesse": ["conteudo", "trafego_pago"],
                "sinais": {"decisor": True, "comeca_em_3_meses": True, "negocio_a_funcionar": True,
                           "objectivo_concreto": True, "varias_areas": True, "so_preco_baixo": None,
                           "sem_negocio_sem_prazo": None},
                "fase": None, "proximo_passo": None, "data_proximo_passo": None, "motivo_perda": None,
                "notas": None})
        if n == 3:
            assert last_tool_result(messages)["classificacao"] == "quente"
            return tool("verificar_agenda", {"data_inicio": None, "data_fim": None, "periodo": "qualquer"}, "t2")
        if n == 5:
            slots = last_tool_result(messages)["horarios"]
            assert slots, "deve haver horários"
            state["slot"] = slots[0]["inicio"]
            return tool("agendar_reuniao", {"inicio": state["slot"], "modalidade": "videochamada",
                                            "nome": "Carlos", "empresa": "Clínica Sorriso",
                                            "email": "carlos@sorriso.test",
                                            "resumo_lead": "Clínica dentária; quer mais pacientes."}, "t3")
        if n == 7:
            r = last_tool_result(messages)
            assert r["ok"], r
            return text(f"Ficou marcado: {r['quando']}, por videochamada.\n\nTraga os endereços das suas páginas.")
        raise AssertionError(n)

    agent.set_client(FakeClient(script))
    out = await agent.respond("244933333333", ["Quero marcar já o diagnóstico"], "Carlos")
    assert len(out) == 2 and "Ficou marcado" in out[0]

    from app.db import get_db
    lead = get_db().get_lead("244933333333")
    assert lead["fase"] == "Conversa marcada" and lead["classificacao"] == "quente"
    assert lead["reuniao_inicio"] == state["slot"]
    # a memória ficou gravada e é reutilizada no turno seguinte
    hist = get_db().load_history("244933333333", 1)
    assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant", "user", "assistant",
                                          "user", "assistant"]
    # confirmação ao cliente + aviso à equipa, por e-mail
    destinos = [e["to"] for e in email_service.sent_console]
    assert ["carlos@sorriso.test"] in destinos and ["equipa@iato.test"] in destinos
    assert lead["email"] == "carlos@sorriso.test"
    # o mesmo horário já não pode ser marcado de novo
    ok, _ = await calendar_service.is_slot_bookable(datetime.fromisoformat(state["slot"]))
    assert not ok


async def test_bloqueia_valores_no_chat(fresh):
    agent.set_client(FakeClient(lambda m: text("O pacote custa 250.000 Kz por mês.")))
    out = await agent.respond("244944444444", ["Quanto custa?"])
    assert out == [agent.RESPOSTA_PRECO_SEGURA]


@pytest.mark.parametrize("t,expected", [
    ("Custa 150 000 Kz", True), ("Kz 90.000", True), ("uns 200 mil kwanzas", True), ("$500", True),
    ("300 USD", True), ("Temos 4 áreas e 30 minutos de conversa", False), ("10 mil seguidores", False),
])
def test_detector_de_precos(t, expected):
    assert agent.contains_price(t) is expected


async def test_transferencia_silencia_o_agente(fresh):
    def script(messages):
        if len(messages) == 1:
            return tool("transferir_para_humano", {"motivo": "reclamacao", "resumo": "Lead irritado.",
                                                   "urgencia": "alta"})
        return text("A equipa da IATO responde-lhe em breve.")

    agent.set_client(FakeClient(script))
    out = await agent.respond("244955555555", ["Isto é uma vergonha!"])
    assert out == ["A equipa da IATO responde-lhe em breve."]
    alerta = email_service.sent_console[-1]
    assert alerta["to"] == ["equipa@iato.test"] and alerta["assunto"].startswith("[URGENTE]")
    assert "Lead irritado." in alerta["texto"]
    # próxima mensagem: o agente não responde
    assert await agent.respond("244955555555", ["Alô?"]) == []


def test_slots_respeitam_regras():
    start = datetime.now(settings.tz).date()
    for s in calendar_service.candidate_slots(start, start + timedelta(days=10)):
        assert s.isoweekday() in settings.meeting_weekdays
        assert any(a <= s.time() and (s + timedelta(minutes=settings.meeting_duration_min)).time() <= b
                   for a, b in settings.meeting_hours)


def test_parse_cloud():
    cloud = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "244911", "profile": {"name": "Ana"}}],
        "messages": [{"from": "244911", "id": "A1", "type": "text", "text": {"body": "Olá"}},
                     {"from": "244911", "id": "A2", "type": "audio", "audio": {}}]}}]}]}
    msgs = parse_cloud_webhook(cloud)
    assert msgs[0].texto == "Olá" and msgs[0].nome == "Ana"
    assert "áudio" in msgs[1].texto

    reaction = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "244911", "id": "A3", "type": "reaction", "reaction": {"emoji": "👍"}}]}}]}]}
    assert parse_cloud_webhook(reaction) == []


# ---------------------------------------------------------------- resiliência da API
def _req():
    return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def _erro_500():
    return anthropic.InternalServerError("sobrecarga", response=httpx.Response(500, request=_req()), body=None)


async def test_retry_recupera_depois_de_falhas(fresh):
    falhas = {"n": 0}

    def script(messages):
        if falhas["n"] < 2:
            falhas["n"] += 1
            raise anthropic.APIConnectionError(request=_req())
        return text("Olá. O que vende e a quem?")

    agent.set_client(FakeClient(script))
    out = await agent.respond("244966666666", ["Olá"])
    assert out == ["Olá. O que vende e a quem?"]
    assert email_service.sent_console == []  # não houve transferência


async def test_retry_esgotado_transfere(fresh):
    calls = []

    def script(messages):
        calls.append(1)
        raise _erro_500()

    agent.set_client(FakeClient(script))
    out = await agent.respond("244977777777", ["Olá"])
    assert len(calls) == 4  # chamada original + 3 novas tentativas (1 s, 2 s, 4 s)
    assert out == [agent.FALLBACK_TECNICO]
    assert "agente_bloqueado" in email_service.sent_console[-1]["assunto"]


async def test_erro_400_nao_repete(fresh):
    calls = []

    def script(messages):
        calls.append(1)
        raise anthropic.BadRequestError("schema", response=httpx.Response(400, request=_req()), body=None)

    agent.set_client(FakeClient(script))
    await agent.respond("244988888888", ["Olá"])
    assert len(calls) == 1


# ---------------------------------------------------------------- lembretes, opt-out, modelos
async def test_lembrete_envia_so_o_mais_proximo_uma_vez(fresh):
    from app.db import get_db
    inicio = datetime.now(settings.tz) + timedelta(minutes=50)
    get_db().upsert_lead("244911112222", {
        "nome": "Rita", "email": "rita@test.ao", "reuniao_inicio": inicio.isoformat(),
        "reuniao_modalidade": "videochamada", "reuniao_local": "https://meet.google.com/abc", "lembretes_enviados": [],
    })
    assert await reminders.check_once() == 1
    assert await reminders.check_once() == 0  # não repete
    msg = email_service.sent_console[-1]
    assert msg["to"] == ["rita@test.ao"] and "dentro de 1 hora" in msg["texto"]
    assert "meet.google.com/abc" in msg["texto"]


async def test_opt_out_silencia_e_retoma(fresh):
    calls = []
    agent.set_client(FakeClient(lambda m: calls.append(1) or text("Olá de novo.")))
    await main.handle_incoming(IncomingMessage("244922223333", "PARAR", "o1"))
    assert fresh.sent[-1][1] == main.MSG_OPT_OUT
    await main.handle_incoming(IncomingMessage("244922223333", "Olá, afinal quero saber mais", "o2"))
    await asyncio.sleep(0.1)
    await main.debouncer.drain()
    assert calls == [1]


async def test_enviar_template_whatsapp(fresh):
    ok = await enviar_template_whatsapp("244933334444", "lembrete_reuniao", ["Rita", "terça\nàs 10:00"])
    assert ok and fresh.sent[-1] == ("244933334444", "[modelo lembrete_reuniao/pt_PT] Rita | terça\nàs 10:00")
    from app.whatsapp import template_param
    assert template_param("linha1\nlinha2\t    x") == "linha1 · linha2 ·   x"


# ---------------------------------------------------------------- openWA (só testes)
def test_parse_openwa():
    from app.whatsapp import parse_openwa_webhook
    m = parse_openwa_webhook({"telefone": "244911000111", "texto": "Olá", "tipo": "chat",
                              "wa_id": "w1", "nome": "Ana"})[0]
    assert (m.telefone, m.texto, m.nome, m.tipo) == ("244911000111", "Olá", "Ana", "text")
    audio = parse_openwa_webhook({"telefone": "244911000111", "texto": "", "tipo": "ptt", "wa_id": "w2"})[0]
    assert "áudio" in audio.texto
    assert parse_openwa_webhook({"telefone": "244911000111", "tipo": "revoked"}) == []
    assert parse_openwa_webhook({"texto": "sem número"}) == []


async def test_webhook_openwa_exige_provider_e_token(fresh, monkeypatch):
    import httpx as _httpx
    calls = []
    agent.set_client(FakeClient(lambda m: calls.append(1) or text("Olá.")))
    transport = _httpx.ASGITransport(app=main.app)
    async with _httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        body = {"telefone": "244911000222", "texto": "Olá", "tipo": "chat", "wa_id": "ow1"}
        # Com outro provider, o endpoint nem existe
        assert (await c.post("/webhook/openwa", json=body, headers={"X-Bridge-Token": "x"})).status_code == 404
        monkeypatch.setattr(settings, "whatsapp_provider", "openwa")
        monkeypatch.setattr(settings, "openwa_bridge_token", "segredo")
        assert (await c.post("/webhook/openwa", json=body)).status_code == 401
        assert (await c.post("/webhook/openwa", json=body, headers={"X-Bridge-Token": "errado"})).status_code == 401
        r = await c.post("/webhook/openwa", json=body, headers={"X-Bridge-Token": "segredo"})
        assert r.status_code == 200
    await asyncio.sleep(0.1)
    await main.debouncer.drain()
    assert calls == [1] and fresh.sent[-1] == ("244911000222", "Olá.")


# ---------------------------------------------------------------- Gemini (API simulada)
async def test_gemini_fluxo_com_ferramentas(fresh, monkeypatch):
    from app import llm_gemini
    from app.db import get_db
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    pedidos = []

    async def fake_generate(system, contents, tools, allow_tools=True):
        pedidos.append([dict(c) for c in contents])
        ultimo = contents[-1]["parts"][0]
        if "functionResponse" in ultimo:
            res = ultimo["functionResponse"]["response"]
            return {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
                {"text": f"Tenho {res['horarios'][0]['descricao']}. Serve?"}]}}]}
        return {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
            {"functionCall": {"name": "verificar_agenda", "id": "c1",
                              "args": {"data_inicio": None, "data_fim": None, "periodo": "qualquer"}},
             "thoughtSignature": "SIG123"}]}}]}

    monkeypatch.setattr(llm_gemini, "generate", fake_generate)
    out = await agent.respond("244911999000", ["Quero marcar"])
    assert out and out[0].startswith("Tenho ") and out[0].endswith("Serve?")
    # A segunda chamada leva a functionCall com a assinatura e a functionResponse com o mesmo id
    segundo = pedidos[1]
    assert segundo[-2]["parts"][0]["thoughtSignature"] == "SIG123"
    assert segundo[-1]["parts"][0]["functionResponse"]["id"] == "c1"
    hist = get_db().load_history("244911999000", 1, "gemini")
    assert [m["role"] for m in hist] == ["user", "model", "user", "model"]
    assert get_db().load_history("244911999000", 1, "anthropic") == []  # formatos separados


async def test_gemini_402_transfere_para_equipa(fresh, monkeypatch):
    from app import llm_gemini
    monkeypatch.setattr(settings, "llm_provider", "gemini")

    async def sem_saldo(*a, **k):
        raise llm_gemini.GeminiError(402, "Your prepayment credits are depleted.")

    monkeypatch.setattr(llm_gemini, "generate", sem_saldo)
    out = await agent.respond("244911999111", ["Olá"])
    assert out == [agent.FALLBACK_TECNICO]
    assert "agente_bloqueado" in email_service.sent_console[-1]["assunto"]


async def test_gemini_bloqueio_de_seguranca(fresh, monkeypatch):
    from app import llm_gemini
    monkeypatch.setattr(settings, "llm_provider", "gemini")

    async def bloqueia(*a, **k):
        return {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]}

    monkeypatch.setattr(llm_gemini, "generate", bloqueia)
    assert await agent.respond("244911999222", ["..."]) == [agent.FALLBACK_TECNICO]


def test_gemini_retry_so_em_erros_temporarios():
    from app.llm_gemini import GeminiError
    assert GeminiError(503, "x").retryable and GeminiError(429, "x").retryable
    assert not GeminiError(402, "x").retryable and not GeminiError(400, "x").retryable
