"""Sincronização opcional dos leads com Google Sheets (uma linha por telefone)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from .config import settings
from .db import LEAD_FIELDS

log = logging.getLogger("iato.sheets")

HEADER = ["telefone", *LEAD_FIELDS, "criado_em", "actualizado_em"]


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class SheetsSync:
    SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

    def __init__(self) -> None:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(settings.google_sa_file, scopes=self.SCOPES)
        self.values = build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets().values()
        self.sid = settings.sheets_spreadsheet_id
        self.tab = settings.sheets_tab_name
        self.last = _col(len(HEADER))

    def _sync(self, lead: dict[str, Any]) -> None:
        rows = self.values.get(spreadsheetId=self.sid, range=f"{self.tab}!A:A").execute().get("values", [])
        if not rows:
            self.values.update(
                spreadsheetId=self.sid, range=f"{self.tab}!A1:{self.last}1",
                valueInputOption="RAW", body={"values": [HEADER]},
            ).execute()
            rows = [["telefone"]]
        row = [str(lead.get(h) or "") for h in HEADER]
        for i, r in enumerate(rows, start=1):
            if r and r[0] == lead["telefone"]:
                self.values.update(
                    spreadsheetId=self.sid, range=f"{self.tab}!A{i}:{self.last}{i}",
                    valueInputOption="RAW", body={"values": [row]},
                ).execute()
                return
        self.values.append(
            spreadsheetId=self.sid, range=f"{self.tab}!A:{self.last}",
            valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": [row]},
        ).execute()

    async def sync(self, lead: dict[str, Any]) -> None:
        try:
            await asyncio.to_thread(self._sync, lead)
        except Exception:
            # O SQLite continua a ser a fonte de verdade; a folha não pode travar a conversa
            log.exception("Falha ao sincronizar lead %s com Google Sheets", lead.get("telefone"))


_sheets: SheetsSync | None = None


async def sync_lead(lead: dict[str, Any]) -> None:
    global _sheets
    if not settings.sheets_enabled or not lead:
        return
    if _sheets is None:
        _sheets = SheetsSync()
    await _sheets.sync(lead)
