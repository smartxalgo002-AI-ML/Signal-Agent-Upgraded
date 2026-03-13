"""
agents/decision_agent.py
-------------------------
Decision Engine.

Combines:
  • Signal validation result
  • Trade score + grade
  • Market context
  • Macro risk summary

Uses an LLM to produce a final structured BUY / HOLD decision with a
clear explanation for audit purposes.
"""

from __future__ import annotations
import json
import asyncio

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from config.settings import get_settings
from data.models import AgentState, TradeDecision, Decision
from services.llm_factory import get_llm
from utils.logger import get_logger, log_trade_decision, print_agent_start
from utils.signal_helpers import safe_signal

settings = get_settings()
logger = get_logger("decision_agent", settings.log_file, settings.log_level)

SYSTEM_PROMPT = """You are a strict, risk-aware AI trading supervisor for Indian equity options.

Your role is to validate the quality of a trading signal and approve or reject it.
You must be conservative — a missed profit is better than an unexpected loss.

Decision rules:
- If score >= 80: almost always BUY unless a specific red flag overrides
- If score 60-79: BUY only if context is supportive, no macro risk
- If score 40-59: HOLD, flag as weak
- If score < 40: HOLD, reject firmly

Respond ONLY with a JSON object:
{{"decision": "BUY" | "HOLD", "reason": "<one clear sentence explaining the decision>"}}

No preamble. No markdown. JSON only."""

USER_TEMPLATE = """Signal ID: {signal_id}
Strategy: {strategy_name}
Direction: {direction}
Symbol: {symbol}

Validation: {validation_status} — {validation_reason}

Trade Score: {score} / 100 (Grade: {grade})
Score Breakdown:
{breakdown}

Market Context:
{market_context}

Macro Context:
{macro_context}

Option Legs: {option_legs}

Risk Parameters: {risk_params}

Make your decision."""


class DecisionAgent:

    def __init__(self) -> None:
        self._llm = get_llm()
        self._chain = (
            ChatPromptTemplate.from_messages([
                ("system", SYSTEM_PROMPT),
                ("human", USER_TEMPLATE),
            ])
            | self._llm
            | StrOutputParser()
        )

    def decide(self, state: AgentState) -> TradeDecision:
        signal    = state.signal
        ts        = state.trade_score

        # Fast reject: validation failed
        if not state.validation_passed:
            return TradeDecision(
                signal_id     = safe_signal(signal, "signal_id", "unknown"),
                strategy_name = safe_signal(signal, "strategy_name", "unknown"),
                decision      = Decision.HOLD,
                score         = ts.total_score if ts else 0.0,
                reason        = f"Signal validation failed: {state.validation_reason}",
            )

        # Fast reject: score below minimum
        if ts and ts.total_score < settings.min_trade_score:
            return TradeDecision(
                signal_id     = safe_signal(signal, "signal_id", "unknown"),
                strategy_name = safe_signal(signal, "strategy_name", "unknown"),
                decision      = Decision.HOLD,
                score         = ts.total_score,
                reason        = f"Trade score {ts.total_score:.1f} below threshold {settings.min_trade_score}",
            )

        # LLM decision for borderline / qualifying trades
        breakdown_text = json.dumps(ts.breakdown.model_dump(), indent=2) if ts else "{}"
        option_legs_text = json.dumps(
            [leg.model_dump(exclude_none=True) for leg in signal.option_legs[:3]], indent=2
        )
        risk_text = signal.risk_parameters.model_dump() if signal.risk_parameters else {}

        try:
            raw = self._chain.invoke({
                "signal_id":         safe_signal(signal, "signal_id", "unknown"),
                "strategy_name":     safe_signal(signal, "strategy_name", "unknown"),
                "direction":         safe_signal(signal, "direction", "unknown"),
                "symbol":            safe_signal(signal, "symbol", "unknown"),
                "validation_status": "PASSED" if state.validation_passed else "FAILED",
                "validation_reason": state.validation_reason,
                "score":             ts.total_score if ts else 0,
                "grade":             ts.grade if ts else "N/A",
                "breakdown":         breakdown_text,
                "market_context":    state.macro_context or "Not available",
                "macro_context":     f"Macro penalty: {state.macro_risk_penalty}",
                "option_legs":       option_legs_text,
                "risk_params":       str(risk_text),
            })

            clean = raw.strip().removeprefix("```json").removesuffix("```").strip()
            parsed = json.loads(clean)
            decision_str = parsed.get("decision", "HOLD").upper()
            reason = parsed.get("reason", "LLM decision")
            decision = Decision.BUY if decision_str == "BUY" else Decision.HOLD

        except Exception as exc:
            logger.error("LLM decision failed; defaulting to HOLD", extra={"error": str(exc)})
            decision = Decision.HOLD
            reason = f"LLM decision error: {exc}"

        td = TradeDecision(
            signal_id     = safe_signal(signal, "signal_id", "unknown"),
            strategy_name = safe_signal(signal, "strategy_name", "unknown"),
            decision      = decision,
            score         = ts.total_score if ts else 0.0,
            reason        = reason,
        )
        log_trade_decision(logger, td.signal_id, td.strategy_name, td.decision.value, td.score, td.reason)
        return td


# ── LangGraph node ────────────────────────────────────────────────────────────

from langsmith import traceable

@traceable(name="DecisionAgent")
def decision_node(state: AgentState) -> AgentState:
    from utils.signal_helpers import safe_signal
    from langsmith.run_helpers import get_current_run_tree
    
    print_agent_start("DecisionAgent")
    agent = DecisionAgent()
    state.decision = agent.decide(state)
    
    run = get_current_run_tree()
    if run and state.decision:
        run.metadata.update({
            "symbol":        safe_signal(state.signal, "symbol", "unknown"),
            "strategy":      safe_signal(state.signal, "strategy_name", "unknown"),
            "trade_score":   state.decision.score,
            "threshold":     settings.min_trade_score,
            "final_decision": state.decision.decision.value,
            "reasoning":     state.decision.reason
        })

    return state
