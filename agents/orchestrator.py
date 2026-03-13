"""
agents/orchestrator.py
-----------------------
LangGraph Orchestrator.

Wires all agents into a directed graph:

  validate_signal
       ↓
  market_context
       ↓
  news_analysis
       ↓
  score_trade
       ↓
  decide
       ↓
  (if BUY) → start_monitoring
  (if HOLD) → log_hold

Each node receives and returns an AgentState.
"""

from __future__ import annotations
from typing import Literal

from langgraph.graph import StateGraph, END

from data.models import AgentState, Decision, ActiveTrade
from agents.signal_validator  import validate_signal_node
from agents.market_context_agent import market_context_node
from agents.news_agent         import news_analysis_node
from agents.trade_scorer       import score_trade_node
from agents.decision_agent     import decision_node
from monitoring.trade_monitor  import TradeMonitor
from learning.feedback_module  import FeedbackModule
from utils.logger import get_logger
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("orchestrator", settings.log_file, settings.log_level)


def _should_proceed_after_validation(state: AgentState) -> Literal["continue", "reject"]:
    return "continue" if state.validation_passed else "reject"


def _route_decision(state: AgentState) -> Literal["buy", "hold"]:
    if state.decision and state.decision.decision == Decision.BUY:
        return "buy"
    return "hold"


def _reject_node(state: AgentState) -> AgentState:
    logger.warning("Signal rejected at validation", extra={
        "signal_id": safe_signal(state.signal, "signal_id", "unknown"),
        "reason": state.validation_reason,
    })
    return state


class TradingOrchestrator:
    """
    High-level orchestrator that:
    1. Builds and compiles the LangGraph workflow
    2. Processes signals end-to-end
    3. Hands off approved trades to the monitor
    """

    def __init__(self,
                 monitor: TradeMonitor | None = None,
                 feedback: FeedbackModule | None = None) -> None:
        self._monitor  = monitor  or TradeMonitor()
        self._feedback = feedback or FeedbackModule()
        self._graph    = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(AgentState)

        # ── Nodes ──────────────────────────────────────────────────────────────
        builder.add_node("validate_signal",   validate_signal_node)
        builder.add_node("market_context",    market_context_node)
        builder.add_node("news_analysis",     news_analysis_node)
        builder.add_node("score_trade",       score_trade_node)
        builder.add_node("decide",            decision_node)
        builder.add_node("reject",            _reject_node)

        # ── Entry ──────────────────────────────────────────────────────────────
        builder.set_entry_point("validate_signal")

        # ── Edges ──────────────────────────────────────────────────────────────
        builder.add_conditional_edges(
            "validate_signal",
            _should_proceed_after_validation,
            {"continue": "market_context", "reject": "reject"},
        )
        builder.add_edge("market_context", "news_analysis")
        builder.add_edge("news_analysis",  "score_trade")
        builder.add_edge("score_trade",    "decide")
        builder.add_edge("decide",         END)
        builder.add_edge("reject",         END)

        return builder.compile()

    # ── Signal processing entry point ─────────────────────────────────────────
    from langsmith import traceable

    @traceable(name="TradingOrchestrator")
    async def process_signal(self, signal) -> AgentState:
        """Run the full workflow for one signal. Returns final AgentState."""
        from utils.signal_helpers import safe_signal
        from langsmith.run_helpers import get_current_run_tree
        
        run = get_current_run_tree()
        if run:
            run.metadata.update({
                "symbol": safe_signal(signal, "symbol", "unknown"),
                "strategy": safe_signal(signal, "strategy_name", "unknown")
            })

        from data.models import AgentState as _AS
        initial_state = _AS(signal=signal)

        # Use ainvoke so LangGraph runs all nodes (including async ones like
        # news_analysis_node) natively on the current event loop.
        # to_thread + invoke was used previously but it spawned a worker thread
        # with no event loop, crashing any node that uses await.
        result = await self._graph.ainvoke(initial_state)

        # LangGraph may return a plain dict instead of the typed AgentState model
        # depending on version / graph config; handle both safely.
        if isinstance(result, dict):
            try:
                final_state: AgentState = _AS(**result)
            except Exception:
                final_state = _AS(signal=signal, errors=["Failed to deserialise graph output"])
        else:
            final_state = result

        decision = final_state.decision
        if decision is None:
            logger.error("No decision produced", extra={"signal_id": safe_signal(signal, "signal_id", "unknown")})
            return final_state

        if decision.decision == Decision.BUY:
            # Create ActiveTrade and start monitoring
            entry_price = safe_signal(signal, "ltp", 0.0)
            if not entry_price and getattr(signal, "market_data", None):
                entry_price = signal.market_data.ltp
            
            trade = ActiveTrade(
                signal_id   = safe_signal(signal, "signal_id", "unknown"),
                signal      = signal,
                decision    = decision,
                entry_price = entry_price,
            )
            self._monitor.start_monitoring(trade)
        else:
            # Record hold for learning
            await self._feedback.record_hold(
                signal_id     = safe_signal(signal, "signal_id", "unknown"),
                strategy_name = safe_signal(signal, "strategy_name", "unknown"),
                score         = decision.score,
                reason        = decision.reason,
            )

        return final_state

