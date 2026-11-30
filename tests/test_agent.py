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
    "MEETING_MIN_NOTICE_HOURS": "0", "HANDOFF_NOTIFY_NUMBERS": "244900000000",
})

import pytest  # noqa: E402

from app import agent, calendar_service, main  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import DB, set_db  # noqa: E402
from app.whatsapp import (  # noqa: E402
    ConsoleClient, IncomingMessage, parse_cloud_webhook, parse_evolution_webhook, set_whatsapp,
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
    assert any(num == "244900000000" and "URGENTE" in txt for num, txt in fresh.sent)
    # próxima mensagem: o agente não responde
    assert await agent.respond("244955555555", ["Alô?"]) == []


def test_slots_respeitam_regras():
    start = datetime.now(settings.tz).date()
    for s in calendar_service.candidate_slots(start, start + timedelta(days=10)):
        assert s.isoweekday() in settings.meeting_weekdays
        assert any(a <= s.time() and (s + timedelta(minutes=settings.meeting_duration_min)).time() <= b
                   for a, b in settings.meeting_hours)


def test_parse_cloud_e_evolution():
    cloud = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "244911", "profile": {"name": "Ana"}}],
        "messages": [{"from": "244911", "id": "A1", "type": "text", "text": {"body": "Olá"}},
                     {"from": "244911", "id": "A2", "type": "audio", "audio": {}}]}}]}]}
    msgs = parse_cloud_webhook(cloud)
    assert msgs[0].texto == "Olá" and msgs[0].nome == "Ana"
    assert "áudio" in msgs[1].texto

    evo = {"event": "messages.upsert", "data": {
        "key": {"remoteJid": "244922@s.whatsapp.net", "fromMe": False, "id": "E1"},
        "pushName": "Rui", "message": {"conversation": "Bom dia"}}}
    m = parse_evolution_webhook(evo)[0]
    assert (m.telefone, m.texto, m.nome) == ("244922", "Bom dia", "Rui")
    evo["data"]["key"]["fromMe"] = True
    assert parse_evolution_webhook(evo) == []
