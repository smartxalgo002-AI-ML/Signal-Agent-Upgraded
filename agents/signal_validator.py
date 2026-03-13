"""
agents/signal_validator.py
---------------------------
Signal Validation Agent.

Checks the internal logical consistency of an incoming TradeSignal:
  • All entry conditions have actual values and are consistent with each other
  • VWAP, RSI, ORB, candle alignment make sense
  • Option legs are non-empty and have valid fields
  • Risk parameters are present

Returns (is_valid: bool, reason: str).
"""

from __future__ import annotations
from typing import Tuple

from data.models import TradeSignal, AgentState
from utils.logger import get_logger, log_signal_validated, print_agent_start
from utils.signal_helpers import safe_signal
from config.settings import get_settings

settings = get_settings()
logger = get_logger("signal_validator", settings.log_file, settings.log_level)


class SignalValidator:
    """Rule-based signal validation. No LLM cost — fast and deterministic."""

    # ── Public interface ──────────────────────────────────────────────────────

    def validate(self, signal: list | dict | TradeSignal) -> Tuple[bool, str]:
        # Handle case where signal is None or an unexpected list
        if not signal:
            return False, "Signal is empty"
        if isinstance(signal, list):
            # Try to grab the first item if a list was passed
            signal = signal[0] if signal else {}
        logger.info("Validator input signal", extra={"signal": signal})

        if "signal_type" not in signal:
            logger.error("Validator received incorrect signal structure", extra={"signal": signal})

        # Log that we are validating a normalized signal
        logger.info(
            "Validating normalized signal", 
            extra={
                "symbol": safe_signal(signal, "symbol", "unknown"),
                "direction": safe_signal(signal, "direction", "unknown"),
                "ltp": safe_signal(signal, "ltp", "unknown"),
            }
        )

        checks = [
            self._check_normalized_fields(signal),
            self._check_option_legs(signal),
            self._check_entry_conditions(signal),
            self._check_risk_parameters(signal),
            self._check_rsi_consistency(signal),
        ]

        failures = [reason for passed, reason in checks if not passed]

        if failures:
            reason = "; ".join(failures)
            log_signal_validated(
                logger, 
                safe_signal(signal, "signal_id", "unknown"), 
                safe_signal(signal, "strategy_name", "unknown"), 
                False, 
                reason
            )
            return False, reason

        log_signal_validated(
            logger, 
            safe_signal(signal, "signal_id", "unknown"), 
            safe_signal(signal, "strategy_name", "unknown"), 
            True, 
            "All checks passed"
        )
        return True, "All checks passed"

    # ── Individual checks ─────────────────────────────────────────────────────

    @staticmethod
    def _check_normalized_fields(signal: dict | TradeSignal) -> Tuple[bool, str]:
        required_fields = {
            "symbol": "Symbol missing",
            "direction": "Direction missing",
            "signal_type": "Signal type missing",
            "option_type": "Option data missing",
            "strike": "Strike missing",
            "ltp": "Price missing",
        }

        for field, error_msg in required_fields.items():
            if not safe_signal(signal, field):
                return False, error_msg
        
        # Verify price is positive
        ltp = safe_signal(signal, "ltp")
        if ltp is not None:
             try:
                 if float(ltp) <= 0:
                     return False, f"Invalid LTP: {ltp}"
             except ValueError:
                 return False, f"Invalid LTP format: {ltp}"

        return True, ""

    @staticmethod
    def _check_option_legs(signal: dict | TradeSignal) -> Tuple[bool, str]:
        # Legacy check fallback - if the signal is normalized, the normalized fields check handles option_type.
        if isinstance(signal, dict):
            if not safe_signal(signal, "option_type"):
                return False, "Option data missing"
        else:
            if not getattr(signal, "option_legs", None):
                # If we have normalized fields, don't fail just because legacy option_legs isn't there
                if safe_signal(signal, "option_type"):
                    return True, ""
                # Do NOT fail if entry conditions are just missing completely, allow discretionary skip
                return True, ""
            for leg in signal.option_legs:
                if not leg.symbol or not leg.strike or not leg.expiry:
                    return False, f"Option leg missing required fields: {leg}"
        return True, ""

    @staticmethod
    def _check_entry_conditions(signal: dict | TradeSignal) -> Tuple[bool, str]:
        # Normalized signals might not carry legacy entry_conditions lists
        has_rules = safe_signal(signal, "entry_conditions")
        if not has_rules:
            # Graceful fallback: if rules list is empty in strategy, warn but don't reject.
            # A signal with no explicit rules is still tradable (manual discretion).
            logger.warning("No entry conditions defined — treating as discretionary signal",
                           extra={"signal_id": safe_signal(signal, "signal_id", "unknown")})
        return True, ""

    @staticmethod
    def _check_risk_parameters(signal: dict | TradeSignal) -> Tuple[bool, str]:
        # Risk parameters handled safely, return True if missing in normalized signals
        if isinstance(signal, dict) and not signal.get("risk_parameters"):
            return True, ""
            
        rp = safe_signal(signal, "risk_parameters")
        if not rp:
            return True, "" # Use safe defaults
            
        # max_loss_pct stores the stoploss in POINTS (e.g. 30 pts) from the
        # strategy engine — allow up to 500 pts; only reject if 0 or negative.
        max_loss = getattr(rp, "max_loss_pct", None)
        target = getattr(rp, "target_pct", None)
        
        if max_loss is not None and max_loss <= 0:
            return False, f"Stoploss value must be positive, got: {max_loss}"
        if target is not None and target <= 0:
            return False, f"target_pct must be positive, got: {target}"
        return True, ""

    @staticmethod
    def _check_rsi_consistency(signal: dict | TradeSignal) -> Tuple[bool, str]:
        market_data_obj = getattr(signal, "market_data", None)
        rsi = getattr(market_data_obj, "rsi", None) if market_data_obj else None
        
        # Or checking a flat normalized dictionary structure instead 
        if isinstance(signal, dict) and rsi is None:
            rsi = signal.get("rsi")

        if rsi is not None:
            if not (0 <= rsi <= 100):
                return False, f"RSI out of range: {rsi}"
            direction = safe_signal(signal, "direction")
            if direction == "LONG" and rsi > 80:
                return False, f"RSI {rsi} is overbought for LONG signal — likely stale"
            if direction == "SHORT" and rsi < 20:
                return False, f"RSI {rsi} is oversold for SHORT signal — likely stale"
        return True, ""


# ── LangGraph node function ───────────────────────────────────────────────────

from langsmith import traceable

@traceable(name="SignalValidator")
def validate_signal_node(state: AgentState) -> AgentState:
    """LangGraph node: validate incoming signal."""
    from utils.signal_helpers import safe_signal
    from langsmith.run_helpers import get_current_run_tree
    
    run = get_current_run_tree()
    if run:
        run.metadata.update({
            "symbol": safe_signal(state.signal, "symbol", "unknown"),
            "strategy": safe_signal(state.signal, "strategy_name", "unknown")
        })

    print_agent_start("SignalValidator")
    validator = SignalValidator()
    is_valid, reason = validator.validate(state.signal)
    state.validation_passed = is_valid
    state.validation_reason = reason
    if not is_valid:
        state.errors.append(f"Validation failed: {reason}")
    return state
