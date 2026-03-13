"""
main.py
--------
Application entry point.

Starts the Redis Pub/Sub listener and routes each incoming signal
through the LangGraph orchestrator.

Usage:
    python main.py
"""

import asyncio
import signal as os_signal
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── LangSmith Tracing Initialization ─────────────────────────────────────────
import os
# These are loaded via load_dotenv() above or system environment
if os.getenv("LANGCHAIN_API_KEY"):
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    # os.environ["LANGCHAIN_API_KEY"] already set by .env
    os.environ["LANGCHAIN_PROJECT"]    = os.getenv("LANGCHAIN_PROJECT", "upgraded-signal-agent")

from langsmith import traceable

from config.settings import get_settings
from connectors.redis_connector import RedisSignalListener
from connectors.dhan_connector  import DhanConnector
from agents.orchestrator import TradingOrchestrator
from services.dhan_token_refresher import get_refresher
from utils.logger import get_logger

settings = get_settings()
logger   = get_logger("main", settings.log_file, settings.log_level)


async def main() -> None:
    logger.info("Trading Agent starting", extra={
        "provider":      settings.llm_provider,
        "model":         settings.llm_model,
        "min_score":     settings.min_trade_score,
        "max_trades":    settings.max_concurrent_trades,
    })

    listener     = RedisSignalListener()
    orchestrator = TradingOrchestrator()

    # ── Dhan token auto-refresh ───────────────────────────────────────────────
    dhan_connector = DhanConnector()
    refresher      = get_refresher()
    refresher.attach_connector(dhan_connector)   # enables hot-swap on refresh
    asyncio.create_task(refresher.run())          # background watcher

    # ── Graceful shutdown on SIGINT / SIGTERM ─────────────────────────────────
    loop = asyncio.get_running_loop()

    def _shutdown(*_):
        logger.info("Shutdown signal received")
        orchestrator._monitor.stop_all()
        asyncio.create_task(listener.disconnect())
        sys.exit(0)

    if sys.platform != "win32":
        # POSIX (Linux / macOS): asyncio event-loop signal handlers are supported
        for sig in (os_signal.SIGINT, os_signal.SIGTERM):
            loop.add_signal_handler(sig, _shutdown)
    else:
        # Windows: event-loop signal handlers raise NotImplementedError;
        # fall back to the stdlib signal module so Ctrl+C still works.
        os_signal.signal(os_signal.SIGINT, lambda s, f: _shutdown())

    logger.info("Listening for signals on Redis…")
    
    @traceable(name="RedisSignalReceived")
    async def handle_signal(trade_signal):
        """Wrapper to record incoming signal in LangSmith."""
        from utils.signal_helpers import safe_signal
        from langsmith.run_helpers import get_current_run_tree
        
        # Add metadata to the root trace
        run = get_current_run_tree()
        if run:
            run.metadata.update({
                "strategy_name": safe_signal(trade_signal, "strategy_name", "unknown"),
                "symbol":        safe_signal(trade_signal, "symbol", "unknown"),
                "direction":     safe_signal(trade_signal, "direction", "unknown"),
                "strike":        str(safe_signal(trade_signal, "strike", "")),
                "expiry":        str(safe_signal(trade_signal, "expiry", "")),
                "signal_type":   safe_signal(trade_signal, "signal_type", "unknown"),
            })
            run.name = f"Signal: {safe_signal(trade_signal, 'strategy_name', 'unknown')}"

        return await orchestrator.process_signal(trade_signal)

    async for trade_signal in listener.listen():
        # Fire and forget — each signal is processed concurrently
        asyncio.create_task(handle_signal(trade_signal))


if __name__ == "__main__":
    asyncio.run(main())
