"""
services/signal_parser.py
--------------------------
Translation layer: converts the external Redis signal envelope
(published by the strategy engine) into the internal TradeSignal
domain object consumed by all agents.

External shape:
  {
    "eventName": "strategy:signal:paper:trade",
    "signal": {
      "type": "ENTRY",
      "strategy": { "_id": ..., "name": ..., "risk": {...}, ... },
      "instrument": { "marketData": {...}, "candle": {...} },
      "legs": [ { "legId": ..., "marketData": {...} } ]
    }
  }

This module is imported by redis_connector._build_trade_signal() and
exposed here so other consumers (tests, CLI tools) can reuse it cleanly.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from data.models import (
    TradeSignal,
    MarketData,
    OptionLeg,
    OptionType,
    EntryCondition,
    RiskParameters,
)


# ── Public API ────────────────────────────────────────────────────────────────

def parse_strategy_signal(payload: dict) -> dict:
    """
    Return a plain dict with all fields extracted from the raw Redis envelope.

    Returned keys match TradeSignal field names so callers can do
    `TradeSignal(**parse_strategy_signal(raw))` or inspect individually.
    """
    # ── 1. Unwrap envelope ────────────────────────────────────────────────────
    if "signal" in payload and isinstance(payload["signal"], dict):
        sig = payload["signal"]
    else:
        sig = payload  # already unwrapped

    strategy  = sig.get("strategy",  {})
    instr_blk = sig.get("instrument", {})
    market_md = instr_blk.get("marketData", {})
    candle_md = instr_blk.get("candle",     {})
    legs_raw  = sig.get("legs", [])

    # ── 2. Identity ───────────────────────────────────────────────────────────
    signal_id     = strategy.get("_id") or str(uuid.uuid4())
    strategy_name = strategy.get("name", "Unknown Strategy")
    symbol        = (
        market_md.get("underlyingSymbol")
        or market_md.get("symbolName")
        or strategy.get("signalSource", {}).get("underlyingSymbol", "UNKNOWN")
    )
    timeframe = strategy.get("timeframe", "5m")
    sig_type  = sig.get("type", "ENTRY")

    # ── Direction: derived from optionType of first leg ──────────────────────
    # CE → LONG (buying calls), PE → SHORT (buying puts)
    # Falls back to signal type (ENTRY→LONG) when legs are absent.
    direction = "UNKNOWN"
    if legs_raw:
        first_leg_md  = legs_raw[0].get("marketData", {})
        opt_type_raw  = (
            first_leg_md.get("optionType")
            or legs_raw[0].get("optionType", "")
        ).upper()
        if opt_type_raw == "CE":
            direction = "LONG"
        elif opt_type_raw == "PE":
            direction = "SHORT"
        else:
            direction = "LONG" if sig_type == "ENTRY" else "SHORT"
    else:
        direction = "LONG" if sig_type == "ENTRY" else "SHORT"

    # ── 3. Entry conditions (from strategy execution rules) ───────────────────
    entry_rules = strategy.get("execution", {}).get("entry", {}).get("rules", [])
    entry_conditions = [
        EntryCondition(
            indicator=f"rule_{i}",
            condition="defined",
            value=rule,
        )
        for i, rule in enumerate(entry_rules)
    ]

    # ── 4. Market data ────────────────────────────────────────────────────────
    market_data: Optional[MarketData] = None
    if market_md:
        market_data = MarketData(
            symbol = market_md.get("displayName", symbol),
            ltp    = float(market_md.get("ltp",    0)),
            open   = float(market_md.get("open",   0)),
            high   = float(market_md.get("high",   0)),
            low    = float(market_md.get("low",    0)),
            close  = float(market_md.get("close",  0)),
            volume = float(market_md.get("volume", 0)),
        )

    # ── 5. Option legs ────────────────────────────────────────────────────────
    option_legs = []
    for leg in legs_raw:
        leg_md  = leg.get("marketData", {})
        opt_raw = (leg_md.get("optionType") or leg.get("optionType", "CE")).upper()
        try:
            opt_type = OptionType(opt_raw)
        except ValueError:
            opt_type = OptionType.CALL

        option_legs.append(OptionLeg(
            symbol          = leg_md.get("displayName") or leg.get("displayName", symbol),
            option_type     = opt_type,
            strike          = float(leg_md.get("strikePrice", 0)),
            expiry          = str(leg_md.get("expiryDate", "")),
            lot_size        = int(leg_md.get("lotSize", leg.get("positionSizeValue", 1))),
            entry_premium   = float(leg_md.get("ltp", 0)) or None,
            current_premium = float(leg_md.get("ltp", 0)) or None,
            oi              = float(leg_md.get("oi",  0)) or None,
            volume          = float(leg_md.get("volume", 0)) or None,
        ))

    # ── 6. Risk parameters ────────────────────────────────────────────────────
    risk_raw  = strategy.get("risk", {})
    sl_raw    = risk_raw.get("stoploss", {})
    tgt_raw   = risk_raw.get("target",   {})
    trail_raw = risk_raw.get("trailing", {})

    # Strategy uses POINTS (e.g. 30 pts SL). We store them directly in the
    # `max_loss_pct` / `target_pct` fields and adjust the validator range check.
    sl_pts    = float(sl_raw.get("value",   30)) if sl_raw.get("enabled")    else 30.0
    tgt_pts   = float(tgt_raw.get("value",  50)) if tgt_raw.get("enabled")   else 50.0
    trail_pts = float(trail_raw.get("value", 0)) if trail_raw.get("enabled") else None

    risk_parameters = RiskParameters(
        max_loss_pct      = sl_pts,
        target_pct        = tgt_pts,
        trailing_stop_pct = trail_pts,
    )

    return dict(
        signal_id        = signal_id,
        strategy_name    = strategy_name,
        strategy_version = str(strategy.get("__v", "1.0")),
        event            = sig.get("event", "settings.signal_channel"),
        symbol           = symbol,
        index            = symbol,
        timeframe        = timeframe,
        direction        = direction,
        signal_type      = sig_type,
        entry_conditions = entry_conditions,
        option_legs      = option_legs,
        market_data      = market_data,
        risk_parameters  = risk_parameters,
        raw_payload      = payload,
    )
