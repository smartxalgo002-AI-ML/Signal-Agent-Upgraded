"""
data/models.py
--------------
Pydantic models for all domain objects flowing through the system.
These act as the canonical contracts between every module.
"""

from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


# ── Enumerations ─────────────────────────────────────────────────────────────

class Decision(str, Enum):
    BUY  = "BUY"
    HOLD = "HOLD"


class TradeResult(str, Enum):
    WIN  = "WIN"
    LOSS = "LOSS"
    OPEN = "OPEN"
    EXITED_EARLY = "EXITED_EARLY"


class OptionType(str, Enum):
    CALL = "CE"
    PUT  = "PE"


# ── Signal sub-models ────────────────────────────────────────────────────────

class CandleData(BaseModel):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    timeframe: str = "1m"


class OptionLeg(BaseModel):
    symbol: str
    option_type: OptionType
    strike: float
    expiry: str
    lot_size: int = 1
    entry_premium: Optional[float] = None
    current_premium: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta: Optional[float] = None
    iv: Optional[float] = None
    oi: Optional[float] = None
    volume: Optional[float] = None


class OptionChainLevel(BaseModel):
    strike: float
    call_oi: float = 0.0
    put_oi: float = 0.0
    call_oi_change: float = 0.0
    put_oi_change: float = 0.0
    call_iv: float = 0.0
    put_iv: float = 0.0
    call_volume: float = 0.0
    put_volume: float = 0.0


class EntryCondition(BaseModel):
    indicator: str
    condition: str
    value: Any
    actual_value: Optional[Any] = None
    passed: Optional[bool] = None


class ExitCondition(BaseModel):
    indicator: str
    condition: str
    value: Any
    description: Optional[str] = None


class RiskParameters(BaseModel):
    max_loss_pct: float = 2.0
    target_pct: float = 4.0
    stop_loss_price: Optional[float] = None
    target_price: Optional[float] = None
    max_holding_minutes: int = 180
    trailing_stop_pct: Optional[float] = None


class MarketData(BaseModel):
    symbol: str
    ltp: float
    open: float
    high: float
    low: float
    close: float
    vwap: Optional[float] = None
    rsi: Optional[float] = None
    atr: Optional[float] = None
    volume: float = 0.0
    avg_volume: Optional[float] = None
    market_breadth: Optional[float] = None   # advance/decline ratio
    india_vix: Optional[float] = None
    nifty_pcr: Optional[float] = None        # put-call ratio


# ── Core Signal model ────────────────────────────────────────────────────────

class TradeSignal(BaseModel):
    signal_id: str
    strategy_name: str
    strategy_version: str = "1.0"
    event: str = "settings.signal_channel"
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    symbol: str
    index: str = "NIFTY"
    timeframe: str = "5m"
    direction: str = "LONG"                  # LONG / SHORT
    entry_conditions: List[EntryCondition] = []
    exit_conditions: List[ExitCondition] = []
    option_legs: List[OptionLeg] = []
    option_chain: List[OptionChainLevel] = []
    candles_5m: List[CandleData] = []
    candles_15m: List[CandleData] = []
    market_data: Optional[MarketData] = None
    risk_parameters: Optional[RiskParameters] = None
    raw_payload: Dict[str, Any] = {}


# ── Scoring models ────────────────────────────────────────────────────────────

class ScoreBreakdown(BaseModel):
    market_regime: float = 0.0
    htf_alignment: float = 0.0
    gap_condition: float = 0.0
    vwap_alignment: float = 0.0
    breakout_volume: float = 0.0
    option_liquidity: float = 0.0
    option_chain_imbalance: float = 0.0
    support_resistance: float = 0.0
    market_breadth: float = 0.0
    time_window: float = 0.0
    gamma_hedging: float = 0.0
    macro_risk_penalty: float = 0.0


class TradeScore(BaseModel):
    signal_id: str
    total_score: float
    breakdown: ScoreBreakdown
    grade: str = ""
    recommendation: Decision = Decision.HOLD

    def model_post_init(self, __context: Any) -> None:
        s = self.total_score
        if s >= 80:
            self.grade = "EXCELLENT"
        elif s >= 60:
            self.grade = "GOOD"
        elif s >= 40:
            self.grade = "WEAK"
        else:
            self.grade = "REJECT"


# ── Decision model ────────────────────────────────────────────────────────────

class TradeDecision(BaseModel):
    signal_id: str
    strategy_name: str
    decision: Decision
    score: float
    reason: str
    llm_analysis: Optional[str] = None
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ── Monitoring models ─────────────────────────────────────────────────────────

class MonitoringSnapshot(BaseModel):
    signal_id: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    current_price: float = 0.0
    entry_price: float = 0.0
    pnl_pct: float = 0.0
    price_progress_score: float = 0.0
    vwap_hold_score: float = 0.0
    volume_continuation_score: float = 0.0
    option_premium_strength_score: float = 0.0
    time_decay_risk_score: float = 0.0
    composite_monitoring_score: float = 0.0
    should_exit: bool = False
    exit_reason: Optional[str] = None


class ActiveTrade(BaseModel):
    signal_id: str
    signal: Any
    decision: TradeDecision
    entry_price: float
    entry_time: datetime = Field(default_factory=datetime.utcnow)
    status: str = "ACTIVE"                  # ACTIVE / CLOSED
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_reason: Optional[str] = None
    trade_result: TradeResult = TradeResult.OPEN
    snapshots: List[MonitoringSnapshot] = []


# ── Learning models ───────────────────────────────────────────────────────────

class LearningRecord(BaseModel):
    signal_id: str
    strategy_name: str
    decision: Decision
    score: float
    entry_price: float
    exit_price: Optional[float] = None
    trade_result: TradeResult = TradeResult.OPEN
    reason: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class LearningMetrics(BaseModel):
    total_signals: int = 0
    total_buys: int = 0
    total_holds: int = 0
    wins: int = 0
    losses: int = 0
    early_exits: int = 0
    precision: float = 0.0
    recall: float = 0.0
    accuracy: float = 0.0
    win_rate: float = 0.0
    false_buy_rate: float = 0.0
    missed_profit_rate: float = 0.0
    score_adjustments: Dict[str, float] = {}


# ── Graph state (LangGraph) ───────────────────────────────────────────────────

class AgentState(BaseModel):
    """Shared state object passed through the LangGraph workflow."""
    signal: Optional[Any] = None
    validation_passed: bool = False
    validation_reason: str = ""
    trade_score: Optional[TradeScore] = None
    macro_context: Optional[str] = None
    macro_risk_penalty: float = 0.0
    decision: Optional[TradeDecision] = None
    errors: List[str] = []

    class Config:
        arbitrary_types_allowed = True
