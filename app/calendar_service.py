"""Agenda dos diagnósticos: Google Calendar ou agenda local (SQLite) para testes."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Protocol

from .config import settings
from .db import get_db, now_utc

log = logging.getLogger("iato.agenda")

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho",
         "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]

Interval = tuple[datetime, datetime]


def label(dt: datetime) -> str:
    dt = dt.astimezone(settings.tz)
    return f"{DIAS[dt.weekday()]}, {dt.day} de {MESES[dt.month - 1]}, às {dt:%H:%M}"


# ---------------------------------------------------------------- back-ends
class CalendarBackend(Protocol):
    async def busy(self, start: datetime, end: datetime) -> list[Interval]: ...
    async def create_event(self, start: datetime, end: datetime, titulo: str, descricao: str,
                           local: str | None, convidado: str | None = None,
                           criar_meet: bool = False) -> dict: ...


class LocalCalendar:
    async def busy(self, start: datetime, end: datetime) -> list[Interval]:
        return get_db().local_events_between(start, end)

    async def create_event(self, start, end, titulo, descricao, local, convidado=None, criar_meet=False):
        event_id = get_db().add_local_event(start, end, titulo, descricao)
        return {"id": event_id, "link": None, "meet_link": None, "convite_enviado": False}


class GoogleCalendar:
    SCOPES = ["https://www.googleapis.com/auth/calendar"]

    def __init__(self) -> None:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(settings.google_sa_file, scopes=self.SCOPES)
        # Com delegação de domínio (Google Workspace) a conta de serviço age como um utilizador real:
        # pode convidar o cliente e criar o link do Google Meet. Sem ela, a Google bloqueia convidados.
        self.can_invite = bool(settings.google_impersonate_user)
        if self.can_invite:
            creds = creds.with_subject(settings.google_impersonate_user)
        self.svc = build("calendar", "v3", credentials=creds, cache_discovery=False)

    async def busy(self, start: datetime, end: datetime) -> list[Interval]:
        body = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "timeZone": settings.timezone,
            "items": [{"id": c} for c in settings.busy_calendars],
        }
        res = await asyncio.to_thread(lambda: self.svc.freebusy().query(body=body).execute())
        out: list[Interval] = []
        for cal_id, cal in res.get("calendars", {}).items():
            if cal.get("errors"):
                # Sem acesso a uma agenda = não podemos garantir que está livre
                raise RuntimeError(f"Sem acesso à agenda {cal_id}: {cal['errors']}")
            for b in cal.get("busy", []):
                out.append((datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])))
        return out

    async def create_event(self, start, end, titulo, descricao, local, convidado=None, criar_meet=False):
        body: dict = {
            "summary": titulo,
            "description": descricao,
            "start": {"dateTime": start.isoformat(), "timeZone": settings.timezone},
            "end": {"dateTime": end.isoformat(), "timeZone": settings.timezone},
            # Lembretes nativos para os CEOs (donos da agenda): e-mail 24 h antes e aviso 1 h antes.
            # Os lembretes ao cliente são enviados pelo agente (app/reminders.py).
            "reminders": {"useDefault": False, "overrides": [
                {"method": "email", "minutes": 24 * 60},
                {"method": "popup", "minutes": 60},
            ]},
        }
        if local:
            body["location"] = local
        convite = bool(convidado and self.can_invite)
        if convite:
            body["attendees"] = [{"email": convidado}]
        meet = criar_meet and self.can_invite
        if meet:
            body["conferenceData"] = {"createRequest": {
                "requestId": f"iato-{int(start.timestamp())}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }}
        ev = await asyncio.to_thread(lambda: self.svc.events().insert(
            calendarId=settings.google_calendar_id, body=body,
            sendUpdates="all" if convite else "none",
            conferenceDataVersion=1 if meet else 0,
        ).execute())
        return {"id": ev.get("id"), "link": ev.get("htmlLink"), "meet_link": ev.get("hangoutLink"),
                "convite_enviado": convite}


_backend: CalendarBackend | None = None


def get_calendar() -> CalendarBackend:
    global _backend
    if _backend is None:
        _backend = GoogleCalendar() if settings.calendar_provider == "google" else LocalCalendar()
    return _backend


def set_calendar(backend: CalendarBackend) -> None:
    global _backend
    _backend = backend


# ---------------------------------------------------------------- regras
def _window_bounds() -> tuple[datetime, datetime]:
    now = now_utc().astimezone(settings.tz)
    earliest = now + timedelta(hours=settings.meeting_min_notice_hours)
    latest = now + timedelta(days=settings.meeting_max_days_ahead)
    return earliest, latest


def candidate_slots(d0: date, d1: date) -> list[datetime]:
    """Todos os inícios possíveis entre d0 e d1, segundo dias, horas e bloqueios configurados."""
    earliest, latest = _window_bounds()
    dur = timedelta(minutes=settings.meeting_duration_min)
    out: list[datetime] = []
    day = max(d0, earliest.date())
    while day <= min(d1, latest.date()):
        if day.isoweekday() in settings.meeting_weekdays and day not in settings.meeting_blocked_dates:
            for a, b in settings.meeting_hours:
                t = datetime.combine(day, a, tzinfo=settings.tz)
                end_window = datetime.combine(day, b, tzinfo=settings.tz)
                while t + dur <= end_window:
                    if earliest <= t <= latest:
                        out.append(t)
                    t += dur
        day += timedelta(days=1)
    return out


def _is_free(start: datetime, busy: list[Interval]) -> bool:
    buf = timedelta(minutes=settings.meeting_buffer_min)
    end = start + timedelta(minutes=settings.meeting_duration_min)
    return all(not (b0 < end + buf and b1 > start - buf) for b0, b1 in busy)


def _spread(slots: list[datetime], max_total: int, per_day: int) -> list[datetime]:
    by_day: dict[date, list[datetime]] = {}
    for s in slots:
        by_day.setdefault(s.date(), []).append(s)
    picked: list[datetime] = []
    for day_slots in by_day.values():
        if len(day_slots) <= per_day:
            picked.extend(day_slots)
        else:  # um de manhã e outro mais tarde, se possível
            picked.extend([day_slots[0], day_slots[len(day_slots) // 2 + len(day_slots) // 4]][:per_day])
        if len(picked) >= max_total:
            break
    return picked[:max_total]


async def free_slots(d0: date, d1: date, periodo: str = "qualquer", max_total: int = 6) -> list[datetime]:
    cands = candidate_slots(d0, d1)
    if periodo == "manha":
        cands = [c for c in cands if c.hour < 12]
    elif periodo == "tarde":
        cands = [c for c in cands if c.hour >= 12]
    if not cands:
        return []
    busy = await get_calendar().busy(cands[0] - timedelta(hours=1), cands[-1] + timedelta(hours=2))
    free = [c for c in cands if _is_free(c, busy)]
    return _spread(free, max_total=max_total, per_day=2)


async def is_slot_bookable(start: datetime) -> tuple[bool, str]:
    start = start.astimezone(settings.tz)
    if start not in candidate_slots(start.date(), start.date()):
        return False, "Horário fora das regras da agenda (dia, hora, antecedência ou data bloqueada)."
    busy = await get_calendar().busy(start - timedelta(hours=1), start + timedelta(hours=2))
    if not _is_free(start, busy):
        return False, "Horário já ocupado."
    return True, "ok"
