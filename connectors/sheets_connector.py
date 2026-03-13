"""
connectors/sheets_connector.py
--------------------------------
Google Sheets integration for trade logging and learning storage.
Uses gspread with service-account credentials.
"""

from __future__ import annotations
import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from config.settings import get_settings
from data.models import LearningRecord, LearningMetrics
from utils.logger import get_logger

settings = get_settings()
logger = get_logger("sheets_connector", settings.log_file, settings.log_level)

TRADE_LOG_SHEET   = "TradeLog"
METRICS_SHEET     = "Metrics"
LEARNING_SHEET    = "LearningRecords"

TRADE_LOG_HEADERS = [
    "signal_id", "strategy_name", "timestamp", "decision",
    "score", "entry_price", "exit_price", "trade_result", "reason",
]

LEARNING_HEADERS = [
    "signal_id", "strategy_name", "timestamp", "decision",
    "score", "entry_price", "exit_price", "trade_result", "reason",
]


class SheetsConnector:
    """
    Async-compatible Google Sheets writer.
    Falls back to local logging when credentials are missing.
    """

    def __init__(self) -> None:
        self._gc = None
        self._spreadsheet = None

    def _ensure_client(self) -> bool:
        if self._gc:
            return True
        try:
            import gspread
            from google.oauth2.service_account import Credentials

            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive",
            ]
            creds = Credentials.from_service_account_file(
                settings.google_sheets_credentials_file, scopes=scopes
            )
            self._gc = gspread.authorize(creds)
            self._spreadsheet = self._gc.open_by_key(settings.google_sheets_spreadsheet_id)
            logger.info("Google Sheets client initialized")
            return True
        except FileNotFoundError:
            logger.warning("Google Sheets credentials not found; skipping Sheets writes")
            return False
        except Exception as exc:
            logger.error("Google Sheets init failed", extra={"error": str(exc)})
            return False

    def _get_or_create_sheet(self, name: str, headers: list[str]):
        try:
            sheet = self._spreadsheet.worksheet(name)
        except Exception:
            sheet = self._spreadsheet.add_worksheet(title=name, rows="1000", cols=str(len(headers)))
            sheet.append_row(headers)
        return sheet

    # ── Public API ────────────────────────────────────────────────────────────

    async def append_trade_log(self, record: dict) -> None:
        def _write():
            if not self._ensure_client():
                return
            sheet = self._get_or_create_sheet(TRADE_LOG_SHEET, TRADE_LOG_HEADERS)
            row = [str(record.get(h, "")) for h in TRADE_LOG_HEADERS]
            sheet.append_row(row)

        await asyncio.to_thread(_write)
        logger.info("Trade log appended to Sheets", extra={"signal_id": record.get("signal_id")})

    async def append_learning_record(self, rec: LearningRecord) -> None:
        data = rec.model_dump()
        data["timestamp"] = data["timestamp"].isoformat()
        data["decision"] = data["decision"].value if hasattr(data["decision"], "value") else data["decision"]
        data["trade_result"] = data["trade_result"].value if hasattr(data["trade_result"], "value") else data["trade_result"]

        def _write():
            if not self._ensure_client():
                return
            sheet = self._get_or_create_sheet(LEARNING_SHEET, LEARNING_HEADERS)
            row = [str(data.get(h, "")) for h in LEARNING_HEADERS]
            sheet.append_row(row)

        await asyncio.to_thread(_write)

    async def update_metrics(self, metrics: LearningMetrics) -> None:
        def _write():
            if not self._ensure_client():
                return
            sheet = self._get_or_create_sheet(METRICS_SHEET, ["metric", "value", "updated_at"])
            now = datetime.utcnow().isoformat()
            for field, value in metrics.model_dump().items():
                if field == "score_adjustments":
                    continue
                sheet.append_row([field, str(value), now])

        await asyncio.to_thread(_write)
