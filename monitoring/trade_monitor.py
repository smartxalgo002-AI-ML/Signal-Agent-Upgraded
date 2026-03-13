"""
monitoring/trade_monitor.py
----------------------------
Live Trade Monitoring Engine.

For every approved trade, a monitoring loop runs every N seconds and:
  1. Fetches live price data
  2. Computes a monitoring score (0-100) across 5 sub-scores
  3. Triggers early exit if composite score < threshold
  4. Logs every snapshot for audit and learning

Each trade runs in its own asyncio Task — fully parallel.
"""

from __future__ import annotations
import asyncio
from datetime import datetime
from typing import Dict

from config.settings import get_settings
from connectors.dhan_connector import DhanConnector
from data.models import (
    ActiveTrade, MonitoringSnapshot, TradeResult, TradeDecision
)
from utils.logger import get_logger, log_monitor_update, log_risk_warning, log_trade_exit
from utils.signal_helpers import safe_signal

settings = get_settings()
logger = get_logger("trade_monitor", settings.log_file, settings.log_level)


class TradeMonitor:
    """
    Manages the lifecycle of all active trades.
    Call `start_monitoring(trade)` after approval.
    """

    def __init__(self, dhan: DhanConnector | None = None) -> None:
        self._dhan = dhan or DhanConnector()
        self._active: Dict[str, ActiveTrade] = {}
        self._tasks:  Dict[str, asyncio.Task] = {}

    # ── Public API ─────────────────────────────────────────────────────────────

    def start_monitoring(self, trade: ActiveTrade) -> None:
        if len(self._active) >= settings.max_concurrent_trades:
            logger.warning("Max concurrent trades reached; trade NOT monitored",
                           extra={"signal_id": trade.signal_id})
            return

        self._active[trade.signal_id] = trade
        task = asyncio.create_task(self._monitor_loop(trade))
        self._tasks[trade.signal_id] = task
        logger.info("Monitoring started", extra={"signal_id": trade.signal_id})

    def get_active_trades(self) -> list[ActiveTrade]:
        return list(self._active.values())

    def stop_all(self) -> None:
        for task in self._tasks.values():
            task.cancel()

    # ── Monitoring loop ────────────────────────────────────────────────────────

    async def _monitor_loop(self, trade: ActiveTrade) -> None:
        interval = settings.monitoring_interval_seconds
        exit_threshold = settings.monitoring_exit_score_threshold

        while trade.status == "ACTIVE":
            await asyncio.sleep(interval)

            try:
                snapshot = await self._take_snapshot(trade)
                trade.snapshots.append(snapshot)

                log_monitor_update(
                    logger,
                    trade.signal_id,
                    snapshot.composite_monitoring_score,
                    f"pnl={snapshot.pnl_pct:.2f}%",
                )

                if snapshot.should_exit:
                    await self._exit_trade(trade, snapshot.exit_reason or "monitoring_score_low",
                                           snapshot.current_price)
                    break

                # Hard stop-loss check
                rp = trade.signal.risk_parameters
                if rp and rp.stop_loss_price and snapshot.current_price <= rp.stop_loss_price:
                    log_risk_warning(logger, trade.signal_id,
                                     f"Stop-loss hit at {snapshot.current_price}")
                    await self._exit_trade(trade, "stop_loss_hit", snapshot.current_price)
                    break

                # Target check
                if rp and rp.target_price and snapshot.current_price >= rp.target_price:
                    await self._exit_trade(trade, "target_hit", snapshot.current_price)
                    break

                # Max holding time
                elapsed_min = (datetime.utcnow() - trade.entry_time).seconds / 60
                if rp and elapsed_min >= rp.max_holding_minutes:
                    await self._exit_trade(trade, "max_time_reached", snapshot.current_price)
                    break

            except Exception as exc:
                logger.error("Monitor loop error", extra={
                    "signal_id": trade.signal_id, "error": str(exc)
                })

    # ── Snapshot computation ───────────────────────────────────────────────────

    async def _take_snapshot(self, trade: ActiveTrade) -> MonitoringSnapshot:
        signal = trade.signal
        md = signal.market_data

        # Try to get fresh price from Dhan
        try:
            quote = await self._dhan.get_quote(safe_signal(signal, "symbol", "NIFTY"))
            current_price = float(quote.get("ltp", trade.entry_price))
        except Exception:
            current_price = trade.entry_price

        pnl_pct = (current_price - trade.entry_price) / trade.entry_price * 100
        direction = safe_signal(signal, "direction", "LONG")
        if direction == "SHORT":
            pnl_pct = -pnl_pct

        price_progress   = self._score_price_progress(pnl_pct, getattr(signal, "risk_parameters", None))
        vwap_hold        = self._score_vwap_hold(current_price, md.vwap if md else None, direction)
        volume_cont      = self._score_volume_continuation(md)
        premium_strength = self._score_premium_strength(signal)
        time_decay       = self._score_time_decay(trade)

        composite = (
            price_progress   * 0.30 +
            vwap_hold        * 0.20 +
            volume_cont      * 0.20 +
            premium_strength * 0.20 +
            time_decay       * 0.10
        )

        should_exit = composite < settings.monitoring_exit_score_threshold
        exit_reason = "composite_monitoring_score_below_threshold" if should_exit else None

        return MonitoringSnapshot(
            signal_id                    = trade.signal_id,
            current_price                = current_price,
            entry_price                  = trade.entry_price,
            pnl_pct                      = round(pnl_pct, 3),
            price_progress_score         = round(price_progress, 1),
            vwap_hold_score              = round(vwap_hold, 1),
            volume_continuation_score    = round(volume_cont, 1),
            option_premium_strength_score= round(premium_strength, 1),
            time_decay_risk_score        = round(time_decay, 1),
            composite_monitoring_score   = round(composite, 1),
            should_exit                  = should_exit,
            exit_reason                  = exit_reason,
        )

    # ── Sub-scorers ────────────────────────────────────────────────────────────

    @staticmethod
    def _score_price_progress(pnl_pct: float, rp) -> float:
        if pnl_pct >= 2.0:  return 100
        if pnl_pct >= 1.0:  return 80
        if pnl_pct >= 0.0:  return 60
        if pnl_pct >= -0.5: return 40
        if pnl_pct >= -1.0: return 20
        return 0

    @staticmethod
    def _score_vwap_hold(price: float, vwap: float | None, direction: str) -> float:
        if not vwap:
            return 60
        diff = (price - vwap) / vwap * 100
        if direction == "LONG":
            if diff >= 0.2:   return 100
            if diff >= 0:     return 70
            if diff >= -0.2:  return 40
            return 10
        else:
            if diff <= -0.2:  return 100
            if diff <= 0:     return 70
            if diff <= 0.2:   return 40
            return 10

    @staticmethod
    def _score_volume_continuation(md) -> float:
        if not md or not md.avg_volume or md.avg_volume == 0:
            return 50
        ratio = md.volume / md.avg_volume
        if ratio >= 1.5: return 90
        if ratio >= 1.0: return 70
        if ratio >= 0.7: return 50
        return 25

    @staticmethod
    def _score_premium_strength(signal) -> float:
        legs = signal.option_legs
        if not legs:
            return 50
        scores = []
        for leg in legs:
            if leg.entry_premium and leg.current_premium:
                change_pct = (leg.current_premium - leg.entry_premium) / leg.entry_premium * 100
                if change_pct >= 5:    scores.append(100)
                elif change_pct >= 0:  scores.append(70)
                elif change_pct >= -5: scores.append(40)
                else:                  scores.append(10)
        return sum(scores) / len(scores) if scores else 60

    @staticmethod
    def _score_time_decay(trade: ActiveTrade) -> float:
        elapsed_min = (datetime.utcnow() - trade.entry_time).seconds / 60
        max_hold = trade.signal.risk_parameters.max_holding_minutes if trade.signal.risk_parameters else 180
        ratio = elapsed_min / max_hold
        if ratio < 0.3:   return 90
        if ratio < 0.6:   return 70
        if ratio < 0.8:   return 50
        if ratio < 0.95:  return 30
        return 10

    # ── Exit handler ───────────────────────────────────────────────────────────

    async def _exit_trade(self, trade: ActiveTrade, reason: str, exit_price: float) -> None:
        trade.status      = "CLOSED"
        trade.exit_price  = exit_price
        trade.exit_time   = datetime.utcnow()
        trade.exit_reason = reason

        pnl = (exit_price - trade.entry_price) / trade.entry_price * 100
        if safe_signal(trade.signal, "direction", "LONG") == "SHORT":
            pnl = -pnl

        if pnl > 0:
            trade.trade_result = TradeResult.WIN
        elif reason in ("stop_loss_hit", "composite_monitoring_score_below_threshold"):
            trade.trade_result = TradeResult.EXITED_EARLY
        else:
            trade.trade_result = TradeResult.LOSS

        log_trade_exit(logger, trade.signal_id, reason, exit_price)
        self._active.pop(trade.signal_id, None)
        self._tasks.pop(trade.signal_id, None)
