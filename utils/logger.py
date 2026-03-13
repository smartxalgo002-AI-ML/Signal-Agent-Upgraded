"""
utils/logger.py
---------------
Dual-output logging for the AI trading agent.

• JSON handler  → log file  (machine-readable, unchanged schema)
• Console handler → stdout   (human-readable, colour-coded banners)

All existing log_* helpers are preserved with identical signatures so
no call-site changes are required in existing agents.
"""

import logging
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# ── ANSI colour helpers ───────────────────────────────────────────────────────

_RESET  = "\033[0m"
_BOLD   = "\033[1m"
_DIM    = "\033[2m"
_GREEN  = "\033[92m"
_YELLOW = "\033[93m"
_RED    = "\033[91m"
_CYAN   = "\033[96m"
_BLUE   = "\033[94m"
_MAGENTA = "\033[95m"
_WHITE  = "\033[97m"

SEP = f"{_DIM}{'━' * 52}{_RESET}"

_LEVEL_COLOUR = {
    "DEBUG":    _DIM,
    "INFO":     _GREEN,
    "WARNING":  _YELLOW,
    "ERROR":    _RED,
    "CRITICAL": _RED + _BOLD,
}


# ── JSON formatter (unchanged — for file handler) ─────────────────────────────

class JSONFormatter(logging.Formatter):
    """Emit log records as single-line JSON objects."""

    RESERVED = {"message", "asctime", "levelname", "name", "pathname", "lineno"}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level":     record.levelname,
            "logger":    record.name,
            "message":   record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if (key not in self.RESERVED
                    and not key.startswith("_")
                    and key not in logging.LogRecord.__dict__):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


# ── Human-readable console formatter ─────────────────────────────────────────

class ConsoleFormatter(logging.Formatter):
    """
    Formats log records into readable terminal output.

    Recognised 'event' extras drive special banner formatting.
    All other records fall back to a compact  [LEVEL] logger: message  line.
    """

    def format(self, record: logging.LogRecord) -> str:  # noqa: C901
        extras: dict = {
            k: v for k, v in record.__dict__.items()
            if k not in logging.LogRecord.__dict__
            and not k.startswith("_")
        }
        event     = extras.pop("event", None)
        msg       = record.getMessage()
        level_col = _LEVEL_COLOUR.get(record.levelname, "")

        # ── Special-cased events ──────────────────────────────────────────────

        if event == "signal_received":
            ns = extras.get("normalized_signal", {})
            direction = ns.get('direction', 'UNKNOWN')
            direction_col = _GREEN if direction == "LONG" else _RED
            return (
                f"\n{SEP}\n"
                f"{_CYAN}{_BOLD}📡 SIGNAL RECEIVED{_RESET}\n\n"
                f"Strategy   : {ns.get('strategy_name', '')}\n"
                f"Symbol     : {ns.get('symbol', '')}\n"
                f"Direction  : {direction_col}{_BOLD}{direction}{_RESET}\n"
                f"SignalType : {ns.get('signal_type', '')}\n"
                f"Option     : {ns.get('option_type', '')}\n"
                f"Strike     : {ns.get('strike', '')}\n"
                f"Expiry     : {ns.get('expiry', '')}\n"
                f"Price      : {ns.get('ltp', '')}\n"
                f"Channel    : {ns.get('channel', '')}\n\n"
                f"{SEP}"
            )

        if event == "signal_validated":
            valid  = extras.get("valid", True)
            reason = extras.get("reason", "")
            if valid:
                return f"{_GREEN}✔  Validation passed{_RESET}  {_DIM}({reason}){_RESET}"
            else:
                return f"{_RED}✖  Validation FAILED{_RESET}  {reason}"

        if event == "agent_start":
            name = extras.get("agent", msg)
            return (
                f"\n{_BLUE}{_BOLD}▶  Running Agent: {name}{_RESET}\n"
                f"   {_DIM}{'─' * 40}{_RESET}"
            )

        if event == "market_context":
            ctx = extras.get("context", {})
            lines = [f"\n{_MAGENTA}📊  Market Context{_RESET}"]
            for k, v in ctx.items():
                lines.append(f"  {k:<22}: {v}")
            return "\n".join(lines)

        if event == "news_analysis":
            penalty = extras.get("penalty", 0)
            summary = extras.get("summary", "")
            risk    = extras.get("risk_level", "")
            col     = _GREEN if penalty == 0 else (_YELLOW if penalty < 10 else _RED)
            return (
                f"\n{_YELLOW}🧠  News / Macro Analysis{_RESET}\n"
                f"  Risk level   : {col}{risk}{_RESET}\n"
                f"  Macro penalty: {col}{penalty}{_RESET}\n"
                f"  {_DIM}{summary}{_RESET}"
            )

        if event == "tool_call":
            return (
                f"  {_CYAN}🔧 TOOL CALL{_RESET}\n"
                f"     Agent : {extras.get('agent', '')}\n"
                f"     Tool  : {extras.get('tool', '')}\n"
                f"     Query : {_DIM}{extras.get('query', '')}{_RESET}"
            )

        if event == "tool_response":
            return (
                f"  {_CYAN}🔧 TOOL RESPONSE{_RESET}\n"
                f"     {extras.get('summary', msg)}"
            )

        if event == "trade_score_calculated":
            score     = extras.get("score", 0)
            breakdown = extras.get("breakdown", {})
            col       = _GREEN if score >= 65 else (_YELLOW if score >= 45 else _RED)
            lines = [
                f"\n{_BLUE}📈  TRADE SCORE{_RESET}",
                f"  {_BOLD}Total Score  : {col}{score:.1f} / 100{_RESET}",
                f"\n  {_DIM}Breakdown:{_RESET}",
            ]
            for factor, val in breakdown.items():
                if factor == "macro_risk_penalty":
                    continue
                label = factor.replace("_", " ").title()
                lines.append(f"    {label:<28}: {val:.0f}")
            penalty = breakdown.get("macro_risk_penalty", 0)
            if penalty:
                lines.append(f"    {'Macro Risk Penalty':<28}: -{penalty:.1f}")
            return "\n".join(lines)

        if event in ("trade_approved", "trade_rejected"):
            decision = extras.get("decision", "")
            reason   = extras.get("reason", "")
            score    = extras.get("score", 0)
            col      = _GREEN if decision == "BUY" else _YELLOW
            icon     = "🟢" if decision == "BUY" else "🟡"
            return (
                f"\n{SEP}\n"
                f"{col}{_BOLD}{icon}  TRADE DECISION: {decision}{_RESET}\n"
                f"  Score  : {score:.1f} / 100\n"
                f"  Reason : {reason}\n"
                f"{SEP}"
            )

        # ── Default compact one-liner ─────────────────────────────────────────
        ts      = datetime.now().strftime("%H:%M:%S")
        prefix  = f"{_DIM}{ts}{_RESET} {level_col}[{record.levelname[0]}]{_RESET}"
        name    = f"{_DIM}{record.name}{_RESET}"
        details = ""
        if extras:
            details = "  " + "  ".join(f"{k}={v}" for k, v in list(extras.items())[:3])
        return f"{prefix} {name}: {msg}{details}"


# ── Logger factory ────────────────────────────────────────────────────────────

def get_logger(name: str, log_file: Optional[str] = None, level: str = "INFO") -> logging.Logger:
    """
    Return a logger with:
    • ConsoleFormatter on stdout  (human readable)
    • JSONFormatter on log_file   (structured, machine-readable)
    """
    logger = logging.getLogger(name)
    if logger.handlers:          # avoid duplicate handlers on re-import
        return logger

    logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Console handler — human readable
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(ConsoleFormatter())
    ch.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.addHandler(ch)

    # File handler — JSON (optional)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file)
        fh.setFormatter(JSONFormatter())
        logger.addHandler(fh)

    logger.propagate = False
    return logger


# ── Public banner helpers (called directly from agents) ───────────────────────

def print_agent_start(agent_name: str) -> None:
    """Print a section header when an agent begins executing."""
    _console_logger = logging.getLogger("_console")
    if not _console_logger.handlers:
        _h = logging.StreamHandler(sys.stdout)
        _h.setFormatter(ConsoleFormatter())
        _console_logger.addHandler(_h)
        _console_logger.propagate = False
        _console_logger.setLevel(logging.INFO)
    _console_logger.info(agent_name, extra={"event": "agent_start", "agent": agent_name})


def print_tool_call(agent: str, tool: str, query: str) -> None:
    _console_logger = logging.getLogger("_console")
    _console_logger.info("tool_call", extra={
        "event": "tool_call", "agent": agent, "tool": tool, "query": query,
    })


def print_tool_response(summary: str) -> None:
    _console_logger = logging.getLogger("_console")
    _console_logger.info("tool_response", extra={
        "event": "tool_response", "summary": summary,
    })


# ── Typed log helpers ─────────────────────────────────────────────────────────
# All signatures are IDENTICAL to the originals — no call-site changes needed.

def log_signal_received(
    logger: logging.Logger,
    normalized_signal: dict
) -> None:
    logger.info("Signal received", extra={
        "event": "signal_received",
        "normalized_signal": normalized_signal,
    })


def log_signal_validated(logger: logging.Logger, signal_id: str, strategy_name: str,
                         valid: bool, reason: str) -> None:
    logger.info("Signal validated", extra={
        "event":         "signal_validated",
        "signal_id":     signal_id,
        "strategy_name": strategy_name,
        "valid":         valid,
        "reason":        reason,
    })


def log_trade_score(logger: logging.Logger, signal_id: str, strategy_name: str,
                    score: float, breakdown: dict) -> None:
    logger.info("Trade score calculated", extra={
        "event":         "trade_score_calculated",
        "signal_id":     signal_id,
        "strategy_name": strategy_name,
        "score":         score,
        "breakdown":     breakdown,
    })


def log_trade_decision(logger: logging.Logger, signal_id: str, strategy_name: str,
                       decision: str, score: float, reason: str) -> None:
    event = "trade_approved" if decision == "BUY" else "trade_rejected"
    level = logging.INFO if decision == "BUY" else logging.WARNING
    logger.log(level, f"Trade decision: {decision}", extra={
        "event":         event,
        "signal_id":     signal_id,
        "strategy_name": strategy_name,
        "decision":      decision,
        "score":         score,
        "reason":        reason,
    })


def log_monitor_update(logger: logging.Logger, signal_id: str,
                       monitoring_score: float, detail: str) -> None:
    logger.info("Monitor update", extra={
        "event":             "trade_monitor_update",
        "signal_id":         signal_id,
        "monitoring_score":  monitoring_score,
        "detail":            detail,
    })


def log_risk_warning(logger: logging.Logger, signal_id: str, warning: str) -> None:
    logger.warning("Risk warning", extra={
        "event":     "risk_warning",
        "signal_id": signal_id,
        "warning":   warning,
    })


def log_trade_exit(logger: logging.Logger, signal_id: str,
                   reason: str, exit_price: float) -> None:
    logger.info("Trade exit", extra={
        "event":      "trade_exit",
        "signal_id":  signal_id,
        "reason":     reason,
        "exit_price": exit_price,
    })


def log_learning_update(logger: logging.Logger, metrics: dict) -> None:
    logger.info("Learning update", extra={
        "event": "learning_update",
        **metrics,
    })
