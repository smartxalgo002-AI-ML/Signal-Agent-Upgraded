"""
services/dhan_token_refresher.py
----------------------------------
Automatic Dhan access-token refresh service.

HOW IT WORKS
────────────
1. At startup, decode the current JWT and read its `exp` claim.
2. Schedule a refresh 30 minutes BEFORE expiry (configurable via
   DHAN_TOKEN_REFRESH_BUFFER_MINUTES in .env).
3. Fetch a new token from the Dhan TOTP login API, or fall back to reading
   a token file that a separate CLI script can drop in.
4. Write the new token back to .env so it survives process restarts.
5. Hot-swap the token into the live DhanConnector instance — no restart needed.
6. Log everything clearly to the console and the structured file log.

REFRESH STRATEGIES (choose one in .env)
─────────────────────────────────────────
  DHAN_TOKEN_STRATEGY=totp           (automated — needs DHAN_TOTP_SECRET)
  DHAN_TOKEN_STRATEGY=file           (semi-automated — drop token in file)
  DHAN_TOKEN_STRATEGY=manual         (alert-only — sends log warning)

ENVIRONMENT VARIABLES
──────────────────────
  DHAN_CLIENT_ID                   your Dhan client ID
  DHAN_ACCESS_TOKEN                current JWT token (updated by this service)
  DHAN_TOTP_SECRET                 base-32 TOTP secret (for totp strategy)
  DHAN_PASSWORD                    account password    (for totp strategy)
  DHAN_TOKEN_FILE                  path to token drop-file (for file strategy)
                                   default: .dhan_token
  DHAN_TOKEN_REFRESH_BUFFER_MINUTES minutes before expiry to trigger refresh
                                   default: 30
  DHAN_TOKEN_STRATEGY              totp | file | manual   default: file
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config.settings import get_settings
from utils.logger import get_logger

settings = get_settings()
logger   = get_logger("dhan_token_refresher", settings.log_file, settings.log_level)

# ── Constants ─────────────────────────────────────────────────────────────────
_ENV_FILE          = Path(".env")
_DEFAULT_TOKEN_FILE = Path(".dhan_token")
_CHECK_INTERVAL_S  = 60          # how often the watcher loop ticks (seconds)
_MIN_BUFFER_S      = 5 * 60      # never refresh less than 5 min before expiry


# ── JWT helpers ───────────────────────────────────────────────────────────────

def _decode_jwt_payload(token: str) -> dict:
    """Decode JWT payload without verifying the signature (we trust Dhan's token)."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}


def token_expiry_utc(token: str) -> Optional[datetime]:
    """Return the UTC expiry datetime of the JWT, or None if unreadable."""
    payload = _decode_jwt_payload(token)
    exp = payload.get("exp")
    if not exp:
        return None
    return datetime.fromtimestamp(exp, tz=timezone.utc)


def seconds_until_expiry(token: str) -> float:
    """Seconds remaining until the token expires. Negative = already expired."""
    expiry = token_expiry_utc(token)
    if expiry is None:
        return -1.0
    return (expiry - datetime.now(tz=timezone.utc)).total_seconds()


def is_token_valid(token: str, buffer_seconds: float = 0.0) -> bool:
    """True if the token will still be valid buffer_seconds from now."""
    return seconds_until_expiry(token) > buffer_seconds


# ── .env writer ───────────────────────────────────────────────────────────────

def _update_env_file(new_token: str, env_path: Path = _ENV_FILE) -> None:
    """
    Replace the DHAN_ACCESS_TOKEN line in .env with the new token.
    Creates the file if it doesn't exist.  Thread-safe at OS level.
    """
    key = "DHAN_ACCESS_TOKEN"
    new_line = f"{key}={new_token}\n"

    if not env_path.exists():
        env_path.write_text(new_line, encoding="utf-8")
        logger.info(".env created with new Dhan token")
        return

    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    replaced = False
    for i, line in enumerate(lines):
        if line.startswith(f"{key}=") or line.startswith(f"{key} ="):
            lines[i] = new_line
            replaced = True
            break

    if not replaced:
        lines.append(new_line)

    env_path.write_text("".join(lines), encoding="utf-8")
    logger.info("✅  .env updated with new Dhan access token")


# ── Token acquisition strategies ──────────────────────────────────────────────

async def _fetch_via_totp() -> Optional[str]:
    """
    Automated login via Dhan's TOTP login API.

    Requires:
      DHAN_CLIENT_ID
      DHAN_PASSWORD
      DHAN_TOTP_SECRET  (base-32 string from the Dhan app's 2FA setup)

    Note: installs 'pyotp' and 'httpx' if not present.
    """
    client_id   = os.environ.get("DHAN_CLIENT_ID",   settings.dhan_client_id)
    password    = os.environ.get("DHAN_PASSWORD",    "")
    totp_secret = os.environ.get("DHAN_TOTP_SECRET", "")

    if not all([client_id, password, totp_secret]):
        logger.error(
            "TOTP strategy requires DHAN_CLIENT_ID, DHAN_PASSWORD, DHAN_TOTP_SECRET in .env"
        )
        return None

    try:
        import pyotp   # type: ignore
    except ImportError:
        logger.error("pyotp not installed — run: pip install pyotp")
        return None

    try:
        import httpx   # type: ignore
    except ImportError:
        logger.error("httpx not installed — run: pip install httpx")
        return None

    totp_code = pyotp.TOTP(totp_secret).now()

    login_url = "https://api.dhan.co/v2/login"
    payload   = {
        "loginId":  client_id,
        "password": password,
        "otpType":  "TOTP",
        "otp":      totp_code,
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(login_url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        token = (
            data.get("data", {}).get("accessToken")
            or data.get("accessToken")
        )
        if token:
            logger.info("🔑  New Dhan token obtained via TOTP login",
                        extra={"expiry": str(token_expiry_utc(token))})
            return token
        else:
            logger.error("TOTP login succeeded but no token in response",
                         extra={"response": str(data)[:200]})
            return None

    except Exception as exc:
        logger.error("TOTP login request failed", extra={"error": str(exc)})
        return None


async def _fetch_via_file() -> Optional[str]:
    """
    Semi-automated: read a fresh token from a drop-file.

    Usage:
      1. Run the Dhan web portal login manually.
      2. Paste your new access token into the file pointed to by
         DHAN_TOKEN_FILE  (default: .dhan_token) and save.
      3. This watcher will pick it up and hot-swap it.
    """
    token_file = Path(os.environ.get("DHAN_TOKEN_FILE", str(_DEFAULT_TOKEN_FILE)))

    if not token_file.exists():
        logger.warning(
            "⚠  Token drop-file not found",
            extra={"path": str(token_file.resolve())}
        )
        return None

    raw = token_file.read_text(encoding="utf-8").strip()
    if not raw:
        logger.warning("Token drop-file is empty", extra={"path": str(token_file)})
        return None

    if not is_token_valid(raw, buffer_seconds=0):
        logger.error(
            "Token in drop-file is already expired — paste a fresh one",
            extra={"path": str(token_file)}
        )
        return None

    # Remove the file so the same token isn't re-loaded next cycle
    try:
        token_file.unlink()
    except OSError:
        pass

    logger.info("🔑  New Dhan token loaded from drop-file",
                extra={"expiry": str(token_expiry_utc(raw))})
    return raw


async def _strategy_manual() -> Optional[str]:
    """Alert-only: log a prominent warning; operator must restart manually."""
    expiry = token_expiry_utc(settings.dhan_access_token)
    logger.warning(
        "━━━ ⚠  DHAN TOKEN EXPIRY ALERT ━━━\n"
        f"  Token expires at (UTC): {expiry}\n"
        "  Strategy is 'manual': update DHAN_ACCESS_TOKEN in .env\n"
        "  and restart the agent before expiry!\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )
    return None


# ── Core refresher ────────────────────────────────────────────────────────────

class DhanTokenRefresher:
    """
    Long-running async service that watches the current Dhan JWT and
    refreshes it before expiry according to the configured strategy.

    Usage in main.py:
        refresher = DhanTokenRefresher()
        asyncio.create_task(refresher.run())

    The refresher also exposes `get_token()` so any connector can always
    ask for the latest valid token without coupling to os.environ directly.
    """

    def __init__(self) -> None:
        self._token: str = os.environ.get(
            "DHAN_ACCESS_TOKEN", settings.dhan_access_token
        )
        self._strategy: str = os.environ.get(
            "DHAN_TOKEN_STRATEGY", "file"
        ).lower()
        self._buffer_s: float = float(
            os.environ.get("DHAN_TOKEN_REFRESH_BUFFER_MINUTES", "30")
        ) * 60
        self._buffer_s = max(self._buffer_s, _MIN_BUFFER_S)
        self._connector_ref = None   # set via attach_connector()

    # ── Public API ────────────────────────────────────────────────────────────

    def get_token(self) -> str:
        """Always returns the most recently refreshed valid token."""
        return self._token

    def attach_connector(self, connector) -> None:
        """
        Pass the live DhanConnector instance so hot-swapping works.
        Call this once from main.py after constructing both objects.
        """
        self._connector_ref = connector

    async def run(self) -> None:
        """Main watcher loop — runs for the lifetime of the process."""
        expiry = token_expiry_utc(self._token)
        logger.info(
            "🔑  DhanTokenRefresher started",
            extra={
                "strategy":       self._strategy,
                "buffer_minutes": self._buffer_s / 60,
                "current_expiry": str(expiry),
            }
        )

        while True:
            remaining = seconds_until_expiry(self._token)
            logger.info(
                f"  Token valid for {remaining/3600:.1f}h  "
                f"(refresh in {max(0, remaining - self._buffer_s)/3600:.1f}h)"
            )

            if remaining <= self._buffer_s:
                await self._do_refresh()

            await asyncio.sleep(_CHECK_INTERVAL_S)

    # ── Internals ─────────────────────────────────────────────────────────────

    async def _do_refresh(self) -> None:
        """Attempt token refresh via the configured strategy."""
        logger.info(f"⏳  Attempting Dhan token refresh [strategy={self._strategy}]")

        new_token: Optional[str] = None

        if self._strategy == "totp":
            new_token = await _fetch_via_totp()
        elif self._strategy == "file":
            new_token = await _fetch_via_file()
        elif self._strategy == "manual":
            await _strategy_manual()
        else:
            logger.error(f"Unknown DHAN_TOKEN_STRATEGY: '{self._strategy}'")

        if new_token and is_token_valid(new_token, buffer_seconds=60):
            self._token = new_token
            _update_env_file(new_token)
            os.environ["DHAN_ACCESS_TOKEN"] = new_token
            # Clear the lru_cache so get_settings() returns the new token
            get_settings.cache_clear()

            # Hot-swap into the live connector — no restart needed
            if self._connector_ref is not None:
                self._connector_ref.reinitialize(new_token)
                logger.info("✅  DhanConnector hot-swapped with new token")
            else:
                logger.info("✅  Token refreshed (no connector attached; restart may be needed)")
        else:
            if new_token is None and self._strategy != "manual":
                logger.error(
                    "❌  Token refresh FAILED — no valid token obtained. "
                    "API calls will fail when current token expires."
                )


# ── Module-level singleton ────────────────────────────────────────────────────

_refresher: Optional[DhanTokenRefresher] = None


def get_refresher() -> DhanTokenRefresher:
    """Return the process-wide singleton DhanTokenRefresher."""
    global _refresher
    if _refresher is None:
        _refresher = DhanTokenRefresher()
    return _refresher
