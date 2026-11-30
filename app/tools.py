"""Ferramentas do agente: definições (JSON Schema) e execução.

O telefone do lead NUNCA vem do modelo: é injectado pelo servidor (ToolContext).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from .calendar_service import free_slots, get_calendar, is_slot_bookable, label
from .config import settings
from .db import get_db, now_utc
from .sheets import sync_lead
from .whatsapp import get_whatsapp

log = logging.getLogger("iato.tools")


@dataclass
class ToolContext:
    telefone: str
    nome_whatsapp: str | None = None
    handoff_done: bool = False


def _nullable(t: str, desc: str, **extra: Any) -> dict[str, Any]:
    return {"type": [t, "null"], "description": desc, **extra}


SINAIS = {
    "decisor": _nullable("boolean", "É dono/CEO ou decide o investimento."),
    "comeca_em_3_meses": _nullable("boolean", "Quer começar nos próximos 3 meses."),
    "negocio_a_funcionar": _nullable("boolean", "Tem negócio a funcionar, com vendas."),
    "objectivo_concreto": _nullable("boolean", "Tem um objectivo concreto e mensurável."),
    "varias_areas": _nullable("boolean", "Interesse em 2+ áreas ou no ecossistema completo."),
    "so_preco_baixo": _nullable("boolean", "Procura só 'um post' ou 'o mais barato'."),
    "sem_negocio_sem_prazo": _nullable("boolean", "Ainda é só uma ideia, sem negócio nem prazo."),
}
PESOS = {
    "decisor": 2, "comeca_em_3_meses": 2, "negocio_a_funcionar": 2, "objectivo_concreto": 1,
    "varias_areas": 1, "so_preco_baixo": -2, "sem_negocio_sem_prazo": -2,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "verificar_agenda",
        "description": (
            "Consulta os horários livres dos CEOs para a reunião de diagnóstico (30 min). "
            "Chame SEMPRE antes de propor horários ao lead; nunca invente horários. "
            "Devolve uma lista de horários com 'inicio' (ISO) e 'descricao' (texto para o lead)."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "data_inicio": _nullable("string", "Primeiro dia a consultar, AAAA-MM-DD. null = a partir de hoje."),
                "data_fim": _nullable("string", "Último dia a consultar, AAAA-MM-DD. null = 7 dias depois do início."),
                "periodo": {"type": "string", "enum": ["manha", "tarde", "qualquer"],
                            "description": "Preferência do lead."},
            },
            "required": ["data_inicio", "data_fim", "periodo"],
            "additionalProperties": False,
        },
    },
    {
        "name": "agendar_reuniao",
        "description": (
            "Marca a reunião de diagnóstico na agenda dos CEOs. Use só depois de o lead escolher "
            "um horário devolvido por verificar_agenda. Confirma de novo a disponibilidade antes de marcar."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "inicio": {"type": "string", "description": "Campo 'inicio' exacto devolvido por verificar_agenda."},
                "modalidade": {"type": "string", "enum": ["chamada", "videochamada", "presencial"]},
                "nome": {"type": "string", "description": "Nome do lead."},
                "empresa": _nullable("string", "Empresa ou marca do lead."),
                "resumo_lead": {
                    "type": "string",
                    "description": "3 linhas para preparar os CEOs: negócio, objectivo, obstáculo/momento.",
                },
            },
            "required": ["inicio", "modalidade", "nome", "empresa", "resumo_lead"],
            "additionalProperties": False,
        },
    },
    {
        "name": "registar_lead",
        "description": (
            "Cria ou actualiza o lead no CRM. Chame sempre que souber algo novo sobre o lead e antes de "
            "terminar a conversa. Passe null nos campos que não sabe; os valores existentes mantêm-se. "
            "A pontuação é calculada pelo sistema a partir dos 'sinais'."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "nome": _nullable("string", "Nome do contacto."),
                "empresa": _nullable("string", "Empresa ou marca."),
                "sector": _nullable("string", "Sector de actividade."),
                "perfil": _nullable("string", "Papel do contacto.",
                                    enum=["dono_negocio", "marketing", "marca_pessoal", "outro", None]),
                "origem": _nullable("string", "Como chegou à IATO (Instagram, indicação, anúncio...)."),
                "presenca_actual": _nullable("string", "O que já faz no digital / como chegam os clientes."),
                "objectivo": _nullable("string", "O que quer alcançar, com as palavras do lead."),
                "momento": _nullable("string", "Quando quer começar."),
                "decisor": _nullable("string", "Quem decide."),
                "areas_interesse": {
                    "type": ["array", "null"],
                    "items": {"type": "string",
                              "enum": ["conteudo", "trafego_pago", "branding", "audiovisual", "ecossistema"]},
                },
                "sinais": {
                    "type": "object",
                    "properties": SINAIS,
                    "required": list(SINAIS),
                    "additionalProperties": False,
                },
                "fase": _nullable("string", "Fase no pipeline.",
                                  enum=["Novo contacto", "Conversa marcada", "Perdido", None]),
                "proximo_passo": _nullable("string", "Próximo passo combinado."),
                "data_proximo_passo": _nullable("string", "AAAA-MM-DD."),
                "motivo_perda": _nullable("string", "Se fase=Perdido: porquê."),
                "notas": _nullable("string", "Observações úteis para a equipa."),
            },
            "required": [
                "nome", "empresa", "sector", "perfil", "origem", "presenca_actual", "objectivo", "momento",
                "decisor", "areas_interesse", "sinais", "fase", "proximo_passo", "data_proximo_passo",
                "motivo_perda", "notas",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "transferir_para_humano",
        "description": (
            "Passa a conversa para a equipa da IATO e desliga o assistente nesta conversa. Use em: pedido de "
            "orçamento complexo ou proposta, negociação, reclamação, cliente existente, pedido para falar com "
            "uma pessoa, temas jurídicos/contratos/parcerias, insistência no preço após 2 tentativas, ou se não "
            "perceber o pedido duas vezes. Depois de chamar, envie só a mensagem de passagem ao lead."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "motivo": {"type": "string", "enum": [
                    "pedido_orcamento", "proposta", "reclamacao", "cliente_existente",
                    "pedido_humano", "fora_de_ambito", "agente_bloqueado",
                ]},
                "resumo": {"type": "string",
                           "description": "3 linhas: quem é, o que quer, o que já foi dito."},
                "urgencia": {"type": "string", "enum": ["normal", "alta"]},
            },
            "required": ["motivo", "resumo", "urgencia"],
            "additionalProperties": False,
        },
    },
]


# ---------------------------------------------------------------- execução
def _score(sinais: dict[str, Any]) -> tuple[int, str]:
    pts = sum(PESOS[k] for k, v in sinais.items() if v is True and k in PESOS)
    return pts, ("quente" if pts >= 6 else "morno" if pts >= 3 else "frio")


async def verificar_agenda(ctx: ToolContext, data_inicio: str | None, data_fim: str | None,
                           periodo: str = "qualquer") -> dict[str, Any]:
    today = now_utc().astimezone(settings.tz).date()
    d0 = date.fromisoformat(data_inicio) if data_inicio else today
    d1 = date.fromisoformat(data_fim) if data_fim else d0 + timedelta(days=7)
    if d1 < d0:
        d0, d1 = d1, d0
    slots = await free_slots(d0, d1, periodo)
    if not slots and not data_fim:  # alarga a janela uma vez
        slots = await free_slots(d0, d0 + timedelta(days=settings.meeting_max_days_ahead), periodo)
    if not slots:
        return {"horarios": [], "nota": "Sem horários livres neste intervalo. Peça outro período ao lead."}
    return {
        "horarios": [{"inicio": s.isoformat(), "descricao": label(s)} for s in slots],
        "nota": "Ofereça no máximo 2 opções ao lead, de dias diferentes se possível.",
    }


async def agendar_reuniao(ctx: ToolContext, inicio: str, modalidade: str, nome: str,
                          empresa: str | None, resumo_lead: str) -> dict[str, Any]:
    db = get_db()
    lead = db.get_lead(ctx.telefone) or {}
    if lead.get("reuniao_inicio"):
        existing = datetime.fromisoformat(lead["reuniao_inicio"])
        if existing > now_utc():
            return {"ok": False, "erro": f"O lead já tem reunião marcada para {label(existing)}. "
                                         "Para remarcar ou cancelar, transfira para humano."}
    try:
        start = datetime.fromisoformat(inicio)
    except ValueError:
        return {"ok": False, "erro": "Formato de 'inicio' inválido. Use o valor devolvido por verificar_agenda."}
    if start.tzinfo is None:
        start = start.replace(tzinfo=settings.tz)
    ok, why = await is_slot_bookable(start)
    if not ok:
        return {"ok": False, "erro": f"{why} Chame verificar_agenda e proponha outros horários."}

    end = start + timedelta(minutes=settings.meeting_duration_min)
    local = settings.meeting_address if modalidade == "presencial" else (
        settings.meeting_video_link if modalidade == "videochamada" else None)
    titulo = f"Diagnóstico IATO — {empresa or nome}"
    descricao = (
        f"Lead: {nome}\nEmpresa: {empresa or '-'}\nWhatsApp: +{ctx.telefone}\nModalidade: {modalidade}\n\n"
        f"Resumo:\n{resumo_lead}\n\n"
        f"Objectivo: {lead.get('objectivo') or '-'}\nMomento: {lead.get('momento') or '-'}\n"
        f"Classificação: {lead.get('classificacao') or '-'} ({lead.get('pontuacao') or '-'} pts)\n\n"
        "Marcado automaticamente pelo assistente de WhatsApp da IATO."
    )
    ev = await get_calendar().create_event(start, end, titulo, descricao, local)
    updated = db.upsert_lead(ctx.telefone, {
        "nome": nome, "empresa": empresa, "fase": "Conversa marcada",
        "reuniao_inicio": start.isoformat(), "reuniao_modalidade": modalidade,
        "reuniao_evento_id": ev.get("id"), "proximo_passo": "Conversa de diagnóstico com os CEOs",
        "data_proximo_passo": start.astimezone(settings.tz).date().isoformat(),
    })
    await sync_lead(updated)
    res: dict[str, Any] = {"ok": True, "quando": label(start), "duracao_min": settings.meeting_duration_min,
                           "modalidade": modalidade}
    if modalidade == "videochamada":
        res["link"] = settings.meeting_video_link or "A equipa envia o link antes da reunião."
    if modalidade == "presencial":
        res["morada"] = settings.meeting_address or "A equipa confirma a morada."
    if modalidade == "chamada":
        res["nota"] = f"Os CEOs ligam para +{ctx.telefone} à hora marcada."
    return res


async def registar_lead(ctx: ToolContext, **campos: Any) -> dict[str, Any]:
    db = get_db()
    existing = db.get_lead(ctx.telefone) or {}
    sinais_old = json.loads(existing["sinais"]) if existing.get("sinais") else {}
    sinais_new = {k: v for k, v in (campos.pop("sinais", None) or {}).items() if v is not None}
    sinais = {**sinais_old, **sinais_new}
    pts, cls = _score(sinais)
    data = {**campos, "sinais": sinais or None, "pontuacao": pts, "classificacao": cls}
    if not existing:
        data.setdefault("fase", None)
        data["fase"] = data["fase"] or "Novo contacto"
        data["nome"] = data.get("nome") or ctx.nome_whatsapp
        data["origem"] = data.get("origem") or "WhatsApp"
    # O agente nunca desfaz uma marcação nem recua de fase por engano
    if existing.get("fase") == "Conversa marcada" and data.get("fase") == "Novo contacto":
        data["fase"] = None
    lead = db.upsert_lead(ctx.telefone, data)
    await sync_lead(lead)
    return {"ok": True, "pontuacao": pts, "classificacao": cls, "fase": lead.get("fase")}


async def transferir_para_humano(ctx: ToolContext, motivo: str, resumo: str, urgencia: str) -> dict[str, Any]:
    db = get_db()
    db.add_handoff(ctx.telefone, motivo, resumo, urgencia)
    db.set_mode(ctx.telefone, "humano")
    ctx.handoff_done = True
    lead = db.get_lead(ctx.telefone) or {}
    alerta = (
        f"{'🔴 URGENTE · ' if urgencia == 'alta' else ''}Transferência do assistente IATO\n"
        f"Lead: {lead.get('nome') or ctx.nome_whatsapp or '-'} ({lead.get('empresa') or '-'})\n"
        f"WhatsApp: +{ctx.telefone}\nMotivo: {motivo}\n\n{resumo}\n\n"
        f"O assistente está em pausa nesta conversa. Para o reactivar: POST /admin/conversas/{ctx.telefone}/devolver"
    )
    wa = get_whatsapp()
    for num in settings.handoff_notify_numbers:
        try:
            await wa.send_text(num, alerta)
        except Exception:
            log.exception("Falha ao notificar %s", num)
    log.warning("HANDOFF %s motivo=%s urgencia=%s", ctx.telefone, motivo, urgencia)
    return {"ok": True, "horario_equipa": settings.human_hours,
            "instrucao": "Diga ao lead, numa mensagem curta, que a equipa da IATO responde em breve "
                         "dentro deste horário. Não prometa outra hora."}


EXECUTORS = {
    "verificar_agenda": verificar_agenda,
    "agendar_reuniao": agendar_reuniao,
    "registar_lead": registar_lead,
    "transferir_para_humano": transferir_para_humano,
}


async def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Executa uma ferramenta. Devolve (conteúdo JSON, is_error)."""
    fn = EXECUTORS.get(name)
    if fn is None:
        return json.dumps({"erro": f"Ferramenta desconhecida: {name}"}), True
    try:
        result = await fn(ctx, **args)
        return json.dumps(result, ensure_ascii=False), not result.get("ok", True)
    except Exception as e:  # erro técnico: o modelo decide (normalmente transfere)
        log.exception("Erro na ferramenta %s", name)
        return json.dumps({"erro": f"Falha técnica em {name}: {type(e).__name__}. "
                                   "Se for a agenda, transfira para humano com motivo agente_bloqueado."},
                          ensure_ascii=False), True
