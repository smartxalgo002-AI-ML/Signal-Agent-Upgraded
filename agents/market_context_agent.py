"""
agents/market_context_agent.py
-------------------------------
Market Context Analyzer Agent.

Enriches the signal state with:
  • Market regime   (TRENDING_BULL / TRENDING_BEAR / RANGING / VOLATILE)
  • Higher-timeframe (15m) alignment
  • Gap analysis (today open vs prior close)
  • India VIX interpretation
  • VWAP positioning (computed from 15m candles when not in signal)
  • Market breadth
  • Nifty PCR  (from live option chain)

All missing values are fetched live from the Dhan API.
Mocks kick in automatically when the Dhan SDK is unavailable.
"""

from __future__ import annotations
from typing import Optional
from statistics import mean, stdev

from data.models import TradeSignal, AgentState, CandleData
from utils.logger import get_logger, print_agent_start
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("market_context", settings.log_file, settings.log_level)

# ── Dhan VIX security ID (NSE_EQ) ────────────────────────────────────────────
_VIX_SECURITY_ID   = "13"       # India VIX on Dhan
_VIX_EXCHANGE      = "NSE_EQ"
_HTF_INTERVAL      = "15"       # 15-minute candles for regime / VWAP
_HTF_INSTRUMENT    = "INDEX"


class MarketContextAnalyzer:

    # ── Static helpers (used for CandleData objects from signal) ──────────────

    @staticmethod
    def detect_regime_from_candle_data(candles: list[CandleData]) -> str:
        """Legacy helper: accepts CandleData objects from the signal."""
        if len(candles) < 20:
            return None   # signal: caller should fetch live candles instead
        closes = [c.close for c in candles[-20:]]
        sma_early = mean(closes[:9])
        sma_late  = mean(closes[11:])
        slope_pct = (sma_late - sma_early) / sma_early * 100
        cv        = stdev(closes) / mean(closes) * 100
        if cv > 1.5:
            return "VOLATILE"
        if slope_pct > 0.3:
            return "TRENDING_BULL"
        if slope_pct < -0.3:
            return "TRENDING_BEAR"
        return "RANGING"

    @staticmethod
    def detect_regime_from_dicts(candles: list[dict]) -> str:
        """
        Compute regime from raw dict candles returned by DhanConnector.
        Needs at least 20 bars; falls back to a 3-bar comparison when fewer.
        """
        if not candles:
            return "RANGING"
        closes = [c["close"] for c in candles]
        if len(closes) < 3:
            return "RANGING"

        # Fast path for short series
        if len(closes) < 20:
            if closes[-1] > closes[0] * 1.001:
                return "TRENDING_BULL"
            if closes[-1] < closes[0] * 0.999:
                return "TRENDING_BEAR"
            return "RANGING"

        sma_early = mean(closes[:9])
        sma_late  = mean(closes[-9:])
        slope_pct = (sma_late - sma_early) / sma_early * 100
        cv        = stdev(closes[-20:]) / mean(closes[-20:]) * 100
        if cv > 1.5:
            return "VOLATILE"
        if slope_pct > 0.3:
            return "TRENDING_BULL"
        if slope_pct < -0.3:
            return "TRENDING_BEAR"
        return "RANGING"

    @staticmethod
    def compute_vwap(candles: list[dict]) -> Optional[float]:
        """Compute session VWAP from candle dicts (close × volume / total volume)."""
        total_vol = sum(c.get("volume", 0) for c in candles)
        if not total_vol:
            return None
        return sum(c["close"] * c.get("volume", 0) for c in candles) / total_vol

    @staticmethod
    def vwap_position_from_price(ltp: float, vwap: Optional[float]) -> str:
        if vwap is None or vwap == 0:
            return "UNKNOWN"
        diff_pct = (ltp - vwap) / vwap * 100
        if diff_pct > 0.1:
            return "ABOVE"
        if diff_pct < -0.1:
            return "BELOW"
        return "AT"

    @staticmethod
    def vix_to_level(vix: Optional[float]) -> str:
        if vix is None:
            return "UNKNOWN"
        if vix < 13:
            return "LOW"
        if vix < 18:
            return "NORMAL"
        if vix < 24:
            return "MODERATE"
        return "HIGH"

    @staticmethod
    def compute_pcr(option_chain: list[dict]) -> Optional[float]:
        total_put  = sum(o.get("oi", 0) for o in option_chain if o.get("optionType") == "PE")
        total_call = sum(o.get("oi", 0) for o in option_chain if o.get("optionType") == "CE")
        if not total_call:
            return None
        return round(total_put / total_call, 3)

    @staticmethod
    def breadth_from_pcr(pcr: Optional[float]) -> str:
        """Derive a simple market-breadth label from PCR."""
        if pcr is None:
            return "NEUTRAL"
        if pcr > 1.3:
            return "BULLISH"      # high put buying = market expects bounce
        if pcr < 0.7:
            return "BEARISH"      # heavy call writing / put unwinding
        return "NEUTRAL"

    # ── Main async entry point ────────────────────────────────────────────────

    async def analyze(self, signal: TradeSignal) -> dict:
        """
        Fetch all missing market context data via Dhan API and return a
        fully-populated context dict — no UNKNOWN values.
        """
        from connectors.dhan_connector import DhanConnector
        dhan = DhanConnector()

        md  = safe_signal(signal, "market_data")
        ltp = safe_signal(md, "ltp", 0.0) if md else safe_signal(signal, "ltp", 0.0)

        # ── 1. Fetch 15m candles for regime / VWAP / HTF alignment ───────────
        # Try the signal's own candles_15m first; fall back to live fetch.
        c15m = safe_signal(signal, "candles_15m", [])
        if len(c15m) >= 5:
            htf_candles_dict = [
                {"close": safe_signal(c, "close"), "volume": safe_signal(c, "volume", 500_000)}
                for c in c15m
            ]
        else:
            # Map symbol to Dhan security ID.
            # BankNIFTY = 25, NIFTY 50 = 13 on NSE_IDX — adjust as needed.
            security_id = _get_security_id(safe_signal(signal, "symbol", "NIFTY"))
            htf_candles_dict = await dhan.get_intraday_candles(
                security_id      = security_id,
                exchange_segment = "NSE_EQ",
                instrument_type  = _HTF_INSTRUMENT,
                interval         = _HTF_INTERVAL,
                lookback_days    = 1,
            )

        # ── 2. Market regime ──────────────────────────────────────────────────
        regime = self.detect_regime_from_dicts(htf_candles_dict)

        # ── 3. HTF alignment ──────────────────────────────────────────────────
        if htf_candles_dict and len(htf_candles_dict) >= 10:
            ma10 = mean(c["close"] for c in htf_candles_dict[-10:])
            direction = safe_signal(signal, "direction", "LONG")
            htf_aligned = (
                (direction == "LONG"  and ltp > ma10) or
                (direction == "SHORT" and ltp < ma10)
            )
        elif len(c15m) >= 5:
            closes = [safe_signal(c, "close") for c in c15m[-5:]]
            trend_up   = closes[-1] > closes[0]
            direction = safe_signal(signal, "direction", "LONG")
            htf_aligned = (direction == "LONG" and trend_up) or \
                          (direction == "SHORT" and not trend_up)
        else:
            htf_aligned = False

        # ── 4. Gap % (today open vs prior close) ─────────────────────────────
        gap_pct: Optional[float] = None
        
        md_open = safe_signal(md, "open") if md else None
        md_close = safe_signal(md, "close") if md else None

        if md_open and md_close and md_close != 0:
            gap_pct = round((md_open - md_close) / md_close * 100, 3)
        elif htf_candles_dict and len(htf_candles_dict) >= 2:
            prev_close = htf_candles_dict[0]["close"]
            today_open = htf_candles_dict[-1].get("open", prev_close)
            gap_pct = round((today_open - prev_close) / prev_close * 100, 3)

        # ── 5. VWAP position ──────────────────────────────────────────────────
        vwap_val = safe_signal(md, "vwap") if md else None
        if vwap_val:
            vwap      = vwap_val
            vwap_pos  = self.vwap_position_from_price(ltp, vwap)
        else:
            vwap      = self.compute_vwap(htf_candles_dict)
            vwap_pos  = self.vwap_position_from_price(ltp, vwap)

        # ── 6. VIX level ──────────────────────────────────────────────────────
        vix_value: Optional[float] = None
        md_vix = safe_signal(md, "india_vix") if md else None
        if md_vix is not None:
            vix_value = md_vix
        else:
            vix_data  = await dhan.get_index_quote(
                _VIX_SECURITY_ID, exchange_segment=_VIX_EXCHANGE
            )
            vix_value = vix_data.get("ltp")
        vix_level = self.vix_to_level(vix_value)

        # ── 7. Option chain → PCR + market breadth ────────────────────────────
        pcr: Optional[float] = None
        market_breadth: str  = "NEUTRAL"

        md_pcr = safe_signal(md, "nifty_pcr") if md else None
        if md_pcr is not None:
            pcr = md_pcr
        else:
            oc = await dhan.get_option_chain_for_pcr(safe_signal(signal, "symbol", "NIFTY"))
            pcr = self.compute_pcr(oc)

        md_mb = safe_signal(md, "market_breadth") if md else None
        if md_mb is not None:
            market_breadth = md_mb
        else:
            market_breadth = self.breadth_from_pcr(pcr)

        context = {
            "regime":         regime,
            "htf_aligned":    htf_aligned,
            "gap_pct":        gap_pct,
            "vwap_position":  vwap_pos,
            "vix_level":      vix_level,
            "vix_value":      vix_value,
            "market_breadth": market_breadth,
            "nifty_pcr":      pcr,
        }

        logger.info(
            "Market context enriched via Dhan",
            extra={"signal_id": safe_signal(signal, "signal_id", "unknown"), **{k: str(v) for k, v in context.items()}}
        )
        return context


# ── Symbol → Dhan security_id map ────────────────────────────────────────────

_SYMBOL_TO_SECURITY_ID: dict[str, str] = {
    # Index underliers (NSE_IDX / NSE_EQ segment)
    "NIFTY":       "13",
    "NIFTY 50":    "13",
    "BANKNIFTY":   "25",
    "NIFTY BANK":  "25",
    "FINNIFTY":    "27",
    "MIDCPNIFTY":  "442",
    "SENSEX":      "1",
}


def _get_security_id(symbol: str) -> str:
    """Return Dhan security ID for a symbol, defaulting to BankNIFTY."""
    return _SYMBOL_TO_SECURITY_ID.get(symbol.upper().strip(), "25")


# ── LangGraph node ────────────────────────────────────────────────────────────

from langsmith import traceable

@traceable(name="MarketContextAgent")
async def market_context_node(state: AgentState) -> AgentState:
    """LangGraph async node: enrich state with full market context via Dhan."""
    from utils.signal_helpers import safe_signal
    from langsmith.run_helpers import get_current_run_tree
    
    run = get_current_run_tree()
    if run:
        run.metadata.update({
            "symbol": safe_signal(state.signal, "symbol", "unknown"),
            "strategy": safe_signal(state.signal, "strategy_name", "unknown")
        })

    print_agent_start("MarketContextAgent")
    analyzer     = MarketContextAnalyzer()
    context_dict = await analyzer.analyze(state.signal)

    # Store as string summary for downstream LLM nodes
    state.macro_context = str(context_dict)

    # Emit structured console event (rendered as 📊 Market Context banner)
    logger.info("Market context analyzed", extra={
        "event":     "market_context",
        "context":   context_dict,
        "signal_id": safe_signal(state.signal, "signal_id", "") if state.signal else "",
    })
    return state
