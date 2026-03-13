"""
risk/risk_evaluator.py
-----------------------
Risk Evaluation Engine.

Evaluates systemic risk factors BEFORE a trade is approved:
  • Portfolio-level exposure
  • Correlated open positions
  • VIX-adjusted position sizing advice
  • Concentration risk

Also used during monitoring for live risk checks.
"""

from __future__ import annotations
from typing import List

from data.models import TradeSignal, ActiveTrade, AgentState
from utils.logger import get_logger, log_risk_warning
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("risk_evaluator", settings.log_file, settings.log_level)


class RiskEvaluator:

    def __init__(self, active_trades: List[ActiveTrade] | None = None) -> None:
        self._active = active_trades or []

    # ── Pre-trade risk checks ─────────────────────────────────────────────────

    def evaluate_pre_trade(self, signal: TradeSignal) -> tuple[bool, str]:
        """
        Returns (approved: bool, reason: str).
        Called before the decision node.
        """
        checks = [
            self._check_max_positions(),
            self._check_vix_risk(signal),
            self._check_correlation(signal),
            self._check_position_size(signal),
        ]

        failures = [r for ok, r in checks if not ok]
        if failures:
            reason = "; ".join(failures)
            log_risk_warning(logger, safe_signal(signal, "signal_id", "unknown"), reason)
            return False, reason

        return True, "Pre-trade risk checks passed"

    # ── Individual checks ─────────────────────────────────────────────────────

    def _check_max_positions(self) -> tuple[bool, str]:
        if len(self._active) >= settings.max_concurrent_trades:
            return False, f"Max concurrent trades ({settings.max_concurrent_trades}) reached"
        return True, ""

    @staticmethod
    def _check_vix_risk(signal: TradeSignal) -> tuple[bool, str]:
        if getattr(signal, "market_data", None) and getattr(signal.market_data, "india_vix", None):
            vix = signal.market_data.india_vix
        else:
            vix = None
        if vix and vix > 25:
            return False, f"India VIX ({vix}) is EXTREME — no new trades"
        return True, ""

    def _check_correlation(self, signal: TradeSignal) -> tuple[bool, str]:
        """Reject if same symbol/direction already in a live trade."""
        for trade in self._active:
            if (safe_signal(trade.signal, "symbol") == safe_signal(signal, "symbol") and
                    safe_signal(trade.signal, "direction", "LONG") == safe_signal(signal, "direction", "LONG")):
                return False, f"Correlated position already open for {safe_signal(signal, 'symbol')} {safe_signal(signal, 'direction')}"
        return True, ""

    @staticmethod
    def _check_position_size(signal: TradeSignal) -> tuple[bool, str]:
        rp = getattr(signal, "risk_parameters", None)
        if rp and getattr(rp, "max_loss_pct", 0) > 5:
            return False, f"max_loss_pct {rp.max_loss_pct}% exceeds safety limit of 5%"
        return True, ""

    # ── Live risk scoring ──────────────────────────────────────────────────────

    @staticmethod
    def live_risk_score(trade: ActiveTrade) -> float:
        """
        Returns a 0-100 composite risk score (higher = safer).
        Used during monitoring to complement the monitoring score.
        """
        if not trade.snapshots:
            return 70.0
        latest = trade.snapshots[-1]
        return latest.composite_monitoring_score
