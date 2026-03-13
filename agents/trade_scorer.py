"""
agents/trade_scorer.py
-----------------------
Trade Quality Scoring Engine (0 – 100).

Each factor is scored independently and multiplied by its weight.
The weighted sum is the total score.

Factor weights (must sum to 100):
  market_regime          10
  htf_alignment          10
  gap_condition           8
  vwap_alignment         12
  breakout_volume        10
  option_liquidity        8
  option_chain_imbalance 12
  support_resistance      8
  market_breadth          8
  time_window             7
  gamma_hedging           7
  ─────────────────────────
  total                 100   (before macro penalty)
"""

from __future__ import annotations
from datetime import time as dtime
from statistics import mean
from typing import Optional

from data.models import (
    TradeSignal, TradeScore, ScoreBreakdown, Decision, AgentState
)
from utils.logger import get_logger, log_trade_score, print_agent_start
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("trade_scorer", settings.log_file, settings.log_level)

WEIGHTS = {
    "market_regime":          10,
    "htf_alignment":          10,
    "gap_condition":           8,
    "vwap_alignment":         12,
    "breakout_volume":        10,
    "option_liquidity":        8,
    "option_chain_imbalance": 12,
    "support_resistance":      8,
    "market_breadth":          8,
    "time_window":             7,
    "gamma_hedging":           7,
}

assert sum(WEIGHTS.values()) == 100, "Weights must sum to 100"


class TradeScorer:

    def score(self, signal: TradeSignal, market_context: dict,
              macro_penalty: float = 0.0) -> TradeScore:

        raw = ScoreBreakdown(
            market_regime          = self._score_market_regime(market_context),
            htf_alignment          = self._score_htf_alignment(market_context),
            gap_condition          = self._score_gap(market_context),
            vwap_alignment         = self._score_vwap(signal, market_context),
            breakout_volume        = self._score_volume(signal),
            option_liquidity       = self._score_option_liquidity(signal),
            option_chain_imbalance = self._score_option_chain(signal),
            support_resistance     = self._score_sr(signal),
            market_breadth         = self._score_breadth(signal),
            time_window            = self._score_time(signal),
            gamma_hedging          = self._score_gamma(signal),
            macro_risk_penalty     = macro_penalty,
        )

        # Weighted sum
        bd_dict = raw.model_dump()
        total = sum(
            (bd_dict[factor] / 100) * WEIGHTS[factor]
            for factor in WEIGHTS
        )
        total = max(0.0, total - macro_penalty)
        total = round(min(total, 100.0), 2)

        recommendation = (
            Decision.BUY if total >= settings.min_trade_score else Decision.HOLD
        )

        ts = TradeScore(
            signal_id      = safe_signal(signal, "signal_id", "unknown"),
            total_score    = total,
            breakdown      = raw,
            recommendation = recommendation,
        )

        log_trade_score(logger, safe_signal(signal, "signal_id", "unknown"), safe_signal(signal, "strategy_name", "unknown"), total, bd_dict)
        return ts

    # ── Factor scorers (each returns 0-100 raw before weighting) ─────────────

    @staticmethod
    def _score_market_regime(ctx: dict) -> float:
        regime = ctx.get("regime", "UNKNOWN")
        return {
            "TRENDING_UP":   90,
            "TRENDING_DOWN": 80,
            "SIDEWAYS":      40,
            "VOLATILE":      20,
            "UNKNOWN":       30,
        }.get(regime, 30)

    @staticmethod
    def _score_htf_alignment(ctx: dict) -> float:
        return 100 if ctx.get("htf_aligned") else 20

    @staticmethod
    def _score_gap(ctx: dict) -> float:
        gap = ctx.get("gap_pct")
        if gap is None:
            return 50
        abs_gap = abs(gap)
        if abs_gap < 0.1:
            return 75      # flat open — neutral
        if 0.1 <= abs_gap < 0.5:
            return 90      # mild gap — good momentum
        if 0.5 <= abs_gap < 1.5:
            return 60      # moderate gap — acceptable
        return 30          # large gap — mean-reversion risk

    @staticmethod
    def _score_vwap(signal: TradeSignal, ctx: dict) -> float:
        vwap_pos = ctx.get("vwap_position", "UNKNOWN")
        direction = safe_signal(signal, "direction", "LONG")
        if direction == "LONG":
            return {"ABOVE": 95, "AT": 70, "BELOW": 20, "UNKNOWN": 40}.get(vwap_pos, 40)
        else:
            return {"BELOW": 95, "AT": 70, "ABOVE": 20, "UNKNOWN": 40}.get(vwap_pos, 40)

    @staticmethod
    def _score_volume(signal: TradeSignal) -> float:
        md = safe_signal(signal, "market_data")
        avg_volume = safe_signal(md, "avg_volume") if md else None
        volume = safe_signal(md, "volume") if md else None
        
        if not md or not avg_volume or avg_volume == 0 or volume is None:
            return 50
        ratio = volume / avg_volume
        if ratio >= 2.0:
            return 100
        if ratio >= 1.5:
            return 80
        if ratio >= 1.0:
            return 60
        if ratio >= 0.7:
            return 40
        return 20

    @staticmethod
    def _score_option_liquidity(signal: TradeSignal) -> float:
        option_legs = safe_signal(signal, "option_legs", [])
        if not option_legs:
            return 0
        scores = []
        for leg in option_legs:
            vol = safe_signal(leg, "volume", 0) or 0
            oi  = safe_signal(leg, "oi", 0) or 0
            if oi > 100_000 and vol > 10_000:
                scores.append(100)
            elif oi > 50_000 and vol > 5_000:
                scores.append(75)
            elif oi > 10_000:
                scores.append(50)
            else:
                scores.append(20)
        return mean(scores) if scores else 0

    @staticmethod
    def _score_option_chain(signal: TradeSignal) -> float:
        chain = safe_signal(signal, "option_chain", [])
        if not chain:
            return 50

        total_call_oi = sum(safe_signal(c, "call_oi", 0.0) for c in chain)
        total_put_oi  = sum(safe_signal(c, "put_oi", 0.0) for c in chain)

        if total_call_oi + total_put_oi == 0:
            return 50

        pcr = total_put_oi / (total_call_oi + 1e-6)

        direction = safe_signal(signal, "direction", "LONG")
        if direction == "LONG":
            # Healthy bullish: PCR between 0.7 and 1.3
            if 0.7 <= pcr <= 1.3:
                return 80
            if pcr > 1.3:
                return 95   # strong put writing → bullish
            return 40       # too many calls → resistance
        else:
            if 0.7 <= pcr <= 1.3:
                return 80
            if pcr < 0.7:
                return 90   # call writing dominant → bearish
            return 40

    @staticmethod
    def _score_sr(signal: TradeSignal) -> float:
        """
        Approximate S/R proximity using the option chain walls.
        Avoids scoring highly when price is right at a huge OI wall.
        """
        md = safe_signal(signal, "market_data")
        chain = safe_signal(signal, "option_chain", [])
        if not md or not chain:
            return 60

        ltp = safe_signal(md, "ltp", 0.0) if md else safe_signal(signal, "ltp", 0.0)
        max_call_oi_level = max(chain, key=lambda x: safe_signal(x, "call_oi", 0.0), default=None)
        max_put_oi_level  = max(chain, key=lambda x: safe_signal(x, "put_oi", 0.0), default=None)

        score = 70
        direction = safe_signal(signal, "direction", "LONG")
        if max_call_oi_level and direction == "LONG":
            coi_strike = safe_signal(max_call_oi_level, "strike", 0.0)
            if coi_strike and ltp:
                dist_pct = (coi_strike - ltp) / ltp * 100
                if 0 < dist_pct < 0.5:
                    score -= 40   # price running into heavy call wall
                elif dist_pct > 1.0:
                    score += 20   # room to run

        if max_put_oi_level and direction == "SHORT":
            poi_strike = safe_signal(max_put_oi_level, "strike", 0.0)
            if poi_strike and ltp:
                dist_pct = (ltp - poi_strike) / ltp * 100
                if 0 < dist_pct < 0.5:
                    score -= 40
                elif dist_pct > 1.0:
                    score += 20

        return max(0, min(100, score))

    @staticmethod
    def _score_breadth(signal: TradeSignal) -> float:
        md = safe_signal(signal, "market_data")
        if not md:
            return 50
        breadth = safe_signal(md, "market_breadth")
        if breadth is None:
            return 50
        direction = safe_signal(signal, "direction", "LONG")
        if direction == "LONG":
            if breadth >= 2.0:    return 100
            if breadth >= 1.5:    return 80
            if breadth >= 1.0:    return 60
            return 30
        else:
            if breadth <= 0.5:    return 100
            if breadth <= 0.75:   return 80
            if breadth <= 1.0:    return 60
            return 30

    @staticmethod
    def _score_time(signal: TradeSignal) -> float:
        """Prefer trades within power hours: 9:20–11:00 and 13:30–14:30 IST."""
        from datetime import datetime
        if isinstance(signal, dict):
            ts = datetime.utcnow().time()
        else:
            ts = signal.timestamp.time()
        power_hours = [
            (dtime(9, 20), dtime(11, 0)),
            (dtime(13, 30), dtime(14, 30)),
        ]
        for start, end in power_hours:
            if start <= ts <= end:
                return 100
        # Early morning close to open — decent
        if dtime(9, 0) <= ts < dtime(9, 20):
            return 60
        # Last 30 min — time decay risk
        if dtime(15, 0) <= ts <= dtime(15, 30):
            return 20
        return 50

    @staticmethod
    def _score_gamma(signal: TradeSignal) -> float:
        """High gamma positions near expiry are riskier."""
        option_legs = safe_signal(signal, "option_legs", [])
        if not option_legs:
            return 50
        gammas = [safe_signal(leg, "gamma") for leg in option_legs if safe_signal(leg, "gamma") is not None]
        if not gammas:
            return 60
        avg_gamma = mean(gammas)
        if avg_gamma < 0.01:
            return 80
        if avg_gamma < 0.05:
            return 60
        if avg_gamma < 0.1:
            return 40
        return 20   # extremely high gamma — expiry risk


# ── LangGraph node ────────────────────────────────────────────────────────────

from langsmith import traceable

@traceable(name="TradeScorer")
def score_trade_node(state: AgentState) -> AgentState:
    import json
    from utils.signal_helpers import safe_signal
    from langsmith.run_helpers import get_current_run_tree
    
    run = get_current_run_tree()
    if run:
        run.metadata.update({
            "symbol": safe_signal(state.signal, "symbol", "unknown"),
            "strategy": safe_signal(state.signal, "strategy_name", "unknown")
        })

    print_agent_start("TradeScorer")
    scorer = TradeScorer()
    ctx = {}
    if state.macro_context:
        try:
            ctx = json.loads(state.macro_context.replace("'", '"'))
        except Exception:
            ctx = {}

    state.trade_score = scorer.score(
        state.signal, ctx, state.macro_risk_penalty
    )
    return state
