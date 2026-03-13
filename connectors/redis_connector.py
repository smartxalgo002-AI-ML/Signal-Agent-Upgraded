"""
connectors/redis_connector.py
------------------------------
Async Redis Pub/Sub listener.
Publishes incoming signals as TradeSignal objects via an async queue.
"""

import json
import uuid
from typing import AsyncIterator, Any, Optional

import redis.asyncio as aioredis

from config.settings import get_settings
from data.models import TradeSignal
from services.signal_parser import parse_strategy_signal
from parsers.signal_normalizer import normalize_signal
from utils.logger import get_logger, log_signal_received

settings = get_settings()
logger = get_logger("redis_connector", settings.log_file, settings.log_level)

# Channel is configured via SIGNAL_CHANNEL env var (see config/settings.py)
# Default: "signals.strategy.to_ai"


def _build_trade_signal(raw: dict) -> Optional[TradeSignal]:
    """
    Delegate to services.signal_parser to extract all fields from the
    incoming Redis envelope, then construct a validated TradeSignal.
    """
    try:
        fields = parse_strategy_signal(raw)
        return TradeSignal(**fields)
    except Exception as exc:
        logger.error(
            "Failed to map payload to TradeSignal",
            extra={"error": str(exc), "top_keys": list(raw.keys())},
        )
        return None


class RedisSignalListener:
    """
    Subscribes to Redis Pub/Sub channel and yields TradeSignal objects.

    Usage
    -----
    listener = RedisSignalListener()
    async for signal in listener.listen():
        await handle_signal(signal)
    """

    def __init__(self) -> None:
        self._client: aioredis.Redis | None = None
        self._pubsub: Any | None = None

    async def connect(self) -> None:
        self._client = aioredis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password or None,
            db=settings.redis_db,
            decode_responses=True,
        )
        self._pubsub = self._client.pubsub()
        await self._pubsub.subscribe(settings.signal_channel)
        logger.info("Subscribed to Redis channel", extra={"channel": settings.signal_channel})

    async def disconnect(self) -> None:
        if self._pubsub:
            await self._pubsub.unsubscribe(settings.signal_channel)
        if self._client:
            await self._client.aclose()

    async def listen(self) -> AsyncIterator[TradeSignal]:
        if not self._pubsub:
            await self.connect()

        async for message in self._pubsub.listen():
            if message["type"] != "message":
                continue

            raw_str = message["data"]

            # ── Parse JSON ────────────────────────────────────────────────────
            try:
                payload: dict = json.loads(raw_str)
            except json.JSONDecodeError as exc:
                logger.error(
                    "Failed to parse signal JSON",
                    extra={"error": str(exc), "raw": raw_str[:300]},
                )
                continue

            logger.debug(
                "Raw message received",
                extra={
                    "channel":  settings.signal_channel,
                    "top_keys": list(payload.keys()),
                },
            )

            # ── Map to domain model ────────────────────────────────────────────
            channel = message.get("channel", settings.signal_channel)
            normalized_signal = normalize_signal(payload, channel)

            # ── Emit human-readable banner + structured log ───────────────────
            log_signal_received(
                logger,
                normalized_signal=normalized_signal
            )
            yield normalized_signal

    # ── Helper for testing / simulation ──────────────────────────────────────

    async def publish_test_signal(self, payload: dict) -> None:
        """Push a test payload to the channel (useful in dev/test)."""
        if not self._client:
            await self.connect()
        await self._client.publish(settings.signal_channel, json.dumps(payload))
        logger.info(
            "Test signal published",
            extra={"signal_id": payload.get("signal_id", "unknown")},
        )
