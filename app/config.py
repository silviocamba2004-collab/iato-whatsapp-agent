"""Configuração lida do ambiente (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _int(name: str, default: int) -> int:
    v = os.getenv(name, "").strip()
    return int(v) if v else default


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


def _hours(raw: str) -> list[tuple[time, time]]:
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        a, b = part.split("-")
        out.append((time.fromisoformat(a.strip()), time.fromisoformat(b.strip())))
    return out


@dataclass
class Settings:
    port: int = _int("PORT", 8000)
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    timezone: str = os.getenv("TIMEZONE", "Africa/Luanda")
    admin_token: str = os.getenv("ADMIN_TOKEN", "")

    whatsapp_provider: str = os.getenv("WHATSAPP_PROVIDER", "console").lower()
    wa_access_token: str = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
    wa_phone_number_id: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    wa_verify_token: str = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    wa_app_secret: str = os.getenv("WHATSAPP_APP_SECRET", "")
    wa_api_version: str = os.getenv("WHATSAPP_API_VERSION", "v21.0")
    # Número oficial de WhatsApp da IATO (formato internacional, só dígitos)
    wa_business_number: str = os.getenv("WHATSAPP_BUSINESS_NUMBER", "244927032359")
    # openWA (SÓ TESTES, não oficial): ponte Node em openwa-bridge/
    openwa_bridge_url: str = os.getenv("OPENWA_BRIDGE_URL", "http://127.0.0.1:8002").rstrip("/")
    openwa_bridge_token: str = os.getenv("OPENWA_BRIDGE_TOKEN", "")
    wa_template_lang: str = os.getenv("WHATSAPP_TEMPLATE_LANG", "pt_PT")
    debounce_seconds: float = float(os.getenv("DEBOUNCE_SECONDS", "8") or 8)

    # anthropic (Claude) | gemini (Google)
    llm_provider: str = os.getenv("LLM_PROVIDER", "anthropic").lower()
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "") or "gemini-3.5-flash"
    llm_model: str = os.getenv("LLM_MODEL", "claude-opus-5-5")
    llm_effort: str = os.getenv("LLM_EFFORT", "low")
    llm_max_tokens: int = _int("LLM_MAX_TOKENS", 4000)
    llm_refusal_fallback: bool = _bool("LLM_REFUSAL_FALLBACK", True)
    # Esperas entre novas tentativas quando a API falha (segundos)
    llm_retry_delays: list[float] = field(
        default_factory=lambda: [float(x) for x in _list("LLM_RETRY_DELAYS")] or [1.0, 2.0, 4.0]
    )

    calendar_provider: str = os.getenv("CALENDAR_PROVIDER", "local").lower()
    google_sa_file: str = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "./credentials/google-service-account.json")
    google_calendar_id: str = os.getenv("GOOGLE_CALENDAR_ID", "")
    google_busy_calendar_ids: list[str] = field(default_factory=lambda: _list("GOOGLE_BUSY_CALENDAR_IDS"))
    # Só com Google Workspace + delegação de domínio: e-mail do utilizador a representar
    # (permite convidar o cliente e criar link do Google Meet)
    google_impersonate_user: str = os.getenv("GOOGLE_IMPERSONATE_USER", "")

    meeting_duration_min: int = _int("MEETING_DURATION_MIN", 30)
    meeting_buffer_min: int = _int("MEETING_BUFFER_MIN", 15)
    meeting_weekdays: list[int] = field(
        default_factory=lambda: [int(x) for x in _list("MEETING_WEEKDAYS")] or [1, 2, 3, 4, 5]
    )
    meeting_hours: list[tuple[time, time]] = field(
        default_factory=lambda: _hours(os.getenv("MEETING_HOURS", "09:00-12:00,14:00-17:00"))
    )
    meeting_min_notice_hours: int = _int("MEETING_MIN_NOTICE_HOURS", 3)
    meeting_max_days_ahead: int = _int("MEETING_MAX_DAYS_AHEAD", 21)
    meeting_blocked_dates: list[date] = field(
        default_factory=lambda: [date.fromisoformat(d) for d in _list("MEETING_BLOCKED_DATES")]
    )
    meeting_video_link: str = os.getenv("MEETING_VIDEO_LINK", "")
    meeting_address: str = os.getenv("MEETING_ADDRESS", "")

    database_path: str = os.getenv("DATABASE_PATH", "./data/iato_agent.db")
    sheets_enabled: bool = _bool("SHEETS_ENABLED", False)
    sheets_spreadsheet_id: str = os.getenv("SHEETS_SPREADSHEET_ID", "")
    sheets_tab_name: str = os.getenv("SHEETS_TAB_NAME", "Leads")

    # E-mail: alertas à equipa, confirmações e lembretes ao cliente
    email_provider: str = os.getenv("EMAIL_PROVIDER", "console").lower()  # resend | smtp | console
    email_from: str = os.getenv("EMAIL_FROM", "")
    # Para onde vão as respostas dos clientes aos e-mails do agente (ex.: a equipa)
    email_reply_to: list[str] = field(default_factory=lambda: _list("EMAIL_REPLY_TO"))
    resend_api_key: str = os.getenv("RESEND_API_KEY", "")
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = _int("SMTP_PORT", 587)
    smtp_user: str = os.getenv("SMTP_USER", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_starttls: bool = _bool("SMTP_STARTTLS", True)
    team_alert_emails: list[str] = field(default_factory=lambda: _list("TEAM_ALERT_EMAILS"))
    reminders_enabled: bool = _bool("REMINDERS_ENABLED", True)
    reminder_hours: list[float] = field(
        default_factory=lambda: [float(x) for x in _list("REMINDER_HOURS")] or [24.0, 1.0]
    )
    human_hours: str = os.getenv("HUMAN_HOURS", "segunda a sexta, das 8h às 17h")

    session_reset_days: int = _int("SESSION_RESET_DAYS", 30)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def wa_business_number_fmt(self) -> str:
        """244927032359 → +244 927 032 359"""
        n = self.wa_business_number
        if n.startswith("244") and len(n) == 12:
            return f"+244 {n[3:6]} {n[6:9]} {n[9:]}"
        return f"+{n}"

    @property
    def busy_calendars(self) -> list[str]:
        return self.google_busy_calendar_ids or [self.google_calendar_id]


settings = Settings()
