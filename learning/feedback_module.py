"""
learning/feedback_module.py
-----------------------------
Self-Learning Feedback Module.

Tracks every signal → decision → outcome and:
  • Computes precision, recall, accuracy, win-rate
  • Identifies systematic error patterns
  • Persists metrics to Google Sheets
  • Proposes score weight adjustments (stub for future auto-tuning)
"""

from __future__ import annotations
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from data.models import (
    ActiveTrade, Decision, LearningMetrics, LearningRecord, TradeResult
)
from connectors.sheets_connector import SheetsConnector
from utils.logger import get_logger, log_learning_update
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("learning", settings.log_file, settings.log_level)

LEARNING_DB_FILE = Path("data/learning_db.json")


class FeedbackModule:
    """
    In-process learning store (also persists to JSON and Google Sheets).
    """

    def __init__(self, sheets: Optional[SheetsConnector] = None) -> None:
        self._sheets   = sheets or SheetsConnector()
        self._records: List[LearningRecord] = []
        self._load_local()

    # ── Public API ─────────────────────────────────────────────────────────────

    async def record_trade(self, trade: ActiveTrade) -> None:
        """Call when a trade closes."""
        rec = LearningRecord(
            signal_id     = trade.signal_id,
            strategy_name = safe_signal(trade.signal, "strategy_name", "unknown"),
            decision      = Decision.BUY,
            score         = getattr(trade, "decision", None).score if hasattr(trade, "decision") and trade.decision else getattr(trade, "score", 0.0),
            entry_price   = trade.entry_price,
            exit_price    = trade.exit_price,
            trade_result  = trade.trade_result,
            reason        = trade.exit_reason or "",
        )
        self._records.append(rec)
        self._save_local()

        await self._sheets.append_learning_record(rec)

        metrics = self.compute_metrics()
        log_learning_update(logger, metrics.model_dump())
        await self._sheets.update_metrics(metrics)

    async def record_hold(self, signal_id: str, strategy_name: str,
                          score: float, reason: str) -> None:
        """Record a HOLD decision for feedback tracking."""
        rec = LearningRecord(
            signal_id     = signal_id,
            strategy_name = strategy_name,
            decision      = Decision.HOLD,
            score         = score,
            entry_price   = 0.0,
            trade_result  = TradeResult.OPEN,
            reason        = reason,
        )
        self._records.append(rec)
        self._save_local()

    # ── Metrics computation ────────────────────────────────────────────────────

    def compute_metrics(self) -> LearningMetrics:
        buys  = [r for r in self._records if r.decision == Decision.BUY]
        holds = [r for r in self._records if r.decision == Decision.HOLD]

        wins       = [r for r in buys if r.trade_result == TradeResult.WIN]
        losses     = [r for r in buys if r.trade_result == TradeResult.LOSS]
        early_exit = [r for r in buys if r.trade_result == TradeResult.EXITED_EARLY]

        total = len(self._records)
        tp    = len(wins)
        fp    = len(losses) + len(early_exit)
        fn    = sum(1 for r in holds if self._was_profitable_hold(r))

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall    = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        accuracy  = (tp + len(holds) - fn) / total if total > 0 else 0.0
        win_rate  = tp / len(buys) if buys else 0.0

        return LearningMetrics(
            total_signals    = total,
            total_buys       = len(buys),
            total_holds      = len(holds),
            wins             = tp,
            losses           = len(losses),
            early_exits      = len(early_exit),
            precision        = round(precision, 4),
            recall           = round(recall, 4),
            accuracy         = round(accuracy, 4),
            win_rate         = round(win_rate, 4),
            false_buy_rate   = round(fp / len(buys), 4) if buys else 0.0,
            missed_profit_rate = round(fn / len(holds), 4) if holds else 0.0,
        )

    # ── Error pattern analysis ─────────────────────────────────────────────────

    def identify_error_patterns(self) -> Dict[str, int]:
        """Return a dict of exit reasons → frequency for failed trades."""
        pattern: dict[str, int] = defaultdict(int)
        for r in self._records:
            if r.trade_result in (TradeResult.LOSS, TradeResult.EXITED_EARLY):
                pattern[r.reason] += 1
        return dict(pattern)

    # ── Persistence ───────────────────────────────────────────────────────────

    def _save_local(self) -> None:
        LEARNING_DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = [r.model_dump() for r in self._records]
        # Make serializable
        for d in data:
            d["timestamp"]    = d["timestamp"].isoformat()
            d["decision"]     = d["decision"].value
            d["trade_result"] = d["trade_result"].value
        LEARNING_DB_FILE.write_text(json.dumps(data, indent=2))

    def _load_local(self) -> None:
        if not LEARNING_DB_FILE.exists():
            return
        try:
            raw = json.loads(LEARNING_DB_FILE.read_text())
            self._records = [LearningRecord(**r) for r in raw]
            logger.info("Learning DB loaded", extra={"records": len(self._records)})
        except Exception as exc:
            logger.warning("Failed to load learning DB", extra={"error": str(exc)})

    @staticmethod
    def _was_profitable_hold(rec: LearningRecord) -> bool:
        """
        Heuristic: a hold was 'wrong' if the score was above the threshold
        (meaning we might have been too conservative).
        """
        return rec.score >= settings.min_trade_score
