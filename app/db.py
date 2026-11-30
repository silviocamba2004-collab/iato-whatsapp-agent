"""SQLite: histórico das conversas (memória), leads (CRM), transferências e agenda local."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import settings

LEAD_FIELDS = [
    "nome", "email", "empresa", "sector", "perfil", "origem", "presenca_actual", "objectivo",
    "momento", "decisor", "areas_interesse", "sinais", "pontuacao", "classificacao", "fase",
    "proximo_passo", "data_proximo_passo", "motivo_perda", "notas",
    "reuniao_inicio", "reuniao_modalidade", "reuniao_evento_id", "reuniao_local",
    "lembretes_enviados",
]

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS conversations (
    telefone        TEXT PRIMARY KEY,
    session_id      INTEGER NOT NULL DEFAULT 1,
    modo            TEXT NOT NULL DEFAULT 'agente',   -- agente | humano
    nota_pendente   TEXT,                             -- nota da equipa para o próximo turno
    last_activity   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telefone    TEXT NOT NULL,
    session_id  INTEGER NOT NULL,
    role        TEXT NOT NULL,                        -- user | assistant
    content     TEXT NOT NULL,                        -- JSON (blocos da API)
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(telefone, session_id, id);
CREATE TABLE IF NOT EXISTS transcript (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telefone    TEXT NOT NULL,
    direcao     TEXT NOT NULL,                        -- entrada | saida
    autor       TEXT NOT NULL,                        -- lead | agente | humano | sistema
    texto       TEXT NOT NULL,
    wa_id       TEXT,
    created_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_transcript_waid ON transcript(wa_id) WHERE wa_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS leads (
    telefone        TEXT PRIMARY KEY,
    {", ".join(f"{f} TEXT" for f in LEAD_FIELDS)},
    criado_em       TEXT NOT NULL,
    actualizado_em  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telefone    TEXT NOT NULL,
    motivo      TEXT NOT NULL,
    resumo      TEXT NOT NULL,
    urgencia    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS local_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio      TEXT NOT NULL,
    fim         TEXT NOT NULL,
    titulo      TEXT NOT NULL,
    descricao   TEXT
);
"""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or now_utc()).isoformat()


class DB:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            # Migração simples: acrescenta colunas novas a bases de dados antigas
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(leads)")}
            for f in LEAD_FIELDS:
                if f not in cols:
                    self.conn.execute(f"ALTER TABLE leads ADD COLUMN {f} TEXT")
            # Cada fornecedor de LLM tem o seu formato de histórico (Claude ≠ Gemini)
            mcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(messages)")}
            if "provider" not in mcols:
                self.conn.execute("ALTER TABLE messages ADD COLUMN provider TEXT NOT NULL DEFAULT 'anthropic'")
            self.conn.commit()

    # ------------------------------------------------------------ conversa
    def get_conversation(self, telefone: str) -> sqlite3.Row:
        """Devolve a conversa; abre nova sessão se passou SESSION_RESET_DAYS sem actividade."""
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM conversations WHERE telefone=?", (telefone,)
            ).fetchone()
            if row is None:
                self.conn.execute(
                    "INSERT INTO conversations(telefone, last_activity) VALUES(?,?)",
                    (telefone, _iso()),
                )
                self.conn.commit()
            else:
                last = datetime.fromisoformat(row["last_activity"])
                if now_utc() - last > timedelta(days=settings.session_reset_days):
                    self.conn.execute(
                        "UPDATE conversations SET session_id=session_id+1 WHERE telefone=?",
                        (telefone,),
                    )
                    self.conn.commit()
            return self.conn.execute(
                "SELECT * FROM conversations WHERE telefone=?", (telefone,)
            ).fetchone()

    def touch(self, telefone: str) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE conversations SET last_activity=? WHERE telefone=?", (_iso(), telefone)
            )
            self.conn.commit()

    def set_mode(self, telefone: str, modo: str) -> None:
        self.get_conversation(telefone)
        with self.lock:
            self.conn.execute("UPDATE conversations SET modo=? WHERE telefone=?", (modo, telefone))
            self.conn.commit()

    def set_note(self, telefone: str, nota: str | None) -> None:
        self.get_conversation(telefone)
        with self.lock:
            self.conn.execute("UPDATE conversations SET nota_pendente=? WHERE telefone=?", (nota, telefone))
            self.conn.commit()

    def pop_note(self, telefone: str) -> str | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT nota_pendente FROM conversations WHERE telefone=?", (telefone,)
            ).fetchone()
            if row and row["nota_pendente"]:
                self.conn.execute("UPDATE conversations SET nota_pendente=NULL WHERE telefone=?", (telefone,))
                self.conn.commit()
                return row["nota_pendente"]
        return None

    def load_history(self, telefone: str, session_id: int, provider: str = "anthropic") -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT role, content FROM messages WHERE telefone=? AND session_id=? AND provider=? ORDER BY id",
                (telefone, session_id, provider),
            ).fetchall()
        key = "parts" if provider == "gemini" else "content"
        return [{"role": r["role"], key: json.loads(r["content"])} for r in rows]

    def append_messages(self, telefone: str, session_id: int, msgs: list[dict[str, Any]],
                        provider: str = "anthropic") -> None:
        with self.lock:
            for m in msgs:
                corpo = m["parts"] if provider == "gemini" else m["content"]
                self.conn.execute(
                    "INSERT INTO messages(telefone, session_id, role, content, created_at, provider) "
                    "VALUES(?,?,?,?,?,?)",
                    (telefone, session_id, m["role"], json.dumps(corpo, ensure_ascii=False), _iso(), provider),
                )
            self.conn.commit()

    # ------------------------------------------------------------ transcrição
    def log(self, telefone: str, direcao: str, autor: str, texto: str, wa_id: str | None = None) -> bool:
        """Regista uma mensagem. Devolve False se o wa_id já existir (webhook repetido)."""
        with self.lock:
            try:
                self.conn.execute(
                    "INSERT INTO transcript(telefone, direcao, autor, texto, wa_id, created_at) VALUES(?,?,?,?,?,?)",
                    (telefone, direcao, autor, texto, wa_id, _iso()),
                )
                self.conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def transcript(self, telefone: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT direcao, autor, texto, created_at FROM transcript WHERE telefone=? ORDER BY id DESC LIMIT ?",
                (telefone, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ------------------------------------------------------------ leads
    def get_lead(self, telefone: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute("SELECT * FROM leads WHERE telefone=?", (telefone,)).fetchone()
        return dict(row) if row else None

    def upsert_lead(self, telefone: str, data: dict[str, Any]) -> dict[str, Any]:
        """Funde os campos não vazios em `data` no lead existente."""
        clean = {}
        for k, v in data.items():
            if k not in LEAD_FIELDS or v is None or v == "" or v == []:
                continue
            clean[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else str(v)
        with self.lock:
            existing = self.get_lead(telefone)
            if existing is None:
                cols = ["telefone", *clean.keys(), "criado_em", "actualizado_em"]
                vals = [telefone, *clean.values(), _iso(), _iso()]
                self.conn.execute(
                    f"INSERT INTO leads({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals
                )
            elif clean:
                sets = ", ".join(f"{k}=?" for k in clean) + ", actualizado_em=?"
                self.conn.execute(
                    f"UPDATE leads SET {sets} WHERE telefone=?", [*clean.values(), _iso(), telefone]
                )
            self.conn.commit()
        return self.get_lead(telefone) or {}

    def upcoming_meetings(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM leads WHERE reuniao_inicio IS NOT NULL").fetchall()
        # Comparação em datetime (as datas guardadas têm fusos diferentes, não dá para comparar texto)
        agora = now_utc()
        return [dict(r) for r in rows if datetime.fromisoformat(r["reuniao_inicio"]) > agora]

    def list_leads(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM leads ORDER BY actualizado_em DESC").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ transferências
    def add_handoff(self, telefone: str, motivo: str, resumo: str, urgencia: str) -> int:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO handoffs(telefone, motivo, resumo, urgencia, created_at) VALUES(?,?,?,?,?)",
                (telefone, motivo, resumo, urgencia, _iso()),
            )
            self.conn.commit()
            return int(cur.lastrowid)

    def resolve_handoffs(self, telefone: str) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE handoffs SET resolved_at=? WHERE telefone=? AND resolved_at IS NULL",
                (_iso(), telefone),
            )
            self.conn.commit()

    def open_handoffs(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM handoffs WHERE resolved_at IS NULL ORDER BY id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ agenda local
    def local_events_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        with self.lock:
            rows = self.conn.execute("SELECT inicio, fim FROM local_events").fetchall()
        out = []
        for r in rows:
            a, b = datetime.fromisoformat(r["inicio"]), datetime.fromisoformat(r["fim"])
            if a < end and b > start:
                out.append((a, b))
        return out

    def add_local_event(self, inicio: datetime, fim: datetime, titulo: str, descricao: str) -> str:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO local_events(inicio, fim, titulo, descricao) VALUES(?,?,?,?)",
                (inicio.isoformat(), fim.isoformat(), titulo, descricao),
            )
            self.conn.commit()
            return f"local-{cur.lastrowid}"


_db: DB | None = None


def get_db() -> DB:
    global _db
    if _db is None:
        _db = DB(settings.database_path)
    return _db


def set_db(db: DB) -> None:
    """Usado nos testes."""
    global _db
    _db = db
