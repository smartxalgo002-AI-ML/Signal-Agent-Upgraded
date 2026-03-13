"""
parsers/signal_normalizer.py
-----------------------------
Universal Signal Normalizer.
Converts any raw Redis signal JSON into a standardized flat signal object.
"""

from typing import Any, Dict, List, Union

def safe_get(data: Any, path: List[Union[str, int]], default: Any = None) -> Any:
    """
    Safely traverse nested dictionaries and lists to extract a value.
    If any path segment is missing or invalid, returns the default.
    """
    current = data
    for key in path:
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and isinstance(key, int) and 0 <= key < len(current):
            current = current[key]
        else:
            return default
    return current if current is not None else default


def normalize_signal(payload: dict, channel: str) -> dict:
    """
    Converts a nested Redis signal JSON into a standardized flat dictionary.
    Safe fallbacks prevent crashes if fields are missing.
    """
    # ── Strategy Name & ID ────────────────────────────────────────────────────
    strategy_name = safe_get(payload, ["signal", "strategy", "name"], "UNKNOWN")
    signal_id     = safe_get(payload, ["signal", "strategy", "_id"], "UNKNOWN")

    # ── Signal Type ───────────────────────────────────────────────────────────
    signal_type = safe_get(payload, ["signal", "type"], "UNKNOWN")

    # ── Symbol (tries multiple paths for backward compatibility) ──────────────
    symbol = safe_get(payload, ["signal", "instrument", "marketData", "symbolName"])
    if not symbol:
        symbol = safe_get(payload, ["signal", "instrument", "symbol"])
    if not symbol:
        symbol = safe_get(payload, ["signal", "market", "symbol"])
    if not symbol:
        symbol = "UNKNOWN"

    timestamp = safe_get(payload, ["signal", "instrument", "candle", "timestamp"])

    # ── Legs data (Option type, Strike, Expiry, Price) ────────────────────────
    # Attempt primary path
    option_type = safe_get(payload, ["signal", "legs", 0, "marketData", "optionType"])
    if not option_type:
        # Attempt fallback paths
        option_type = safe_get(payload, ["signal", "legs", 0, "optionType"])

    strike = safe_get(payload, ["signal", "legs", 0, "marketData", "strikePrice"])
    if strike is None:
        strike = safe_get(payload, ["signal", "legs", 0, "strikePrice"])

    expiry = safe_get(payload, ["signal", "legs", 0, "marketData", "expiryDate"])
    if not expiry:
        expiry = safe_get(payload, ["signal", "legs", 0, "expiryDate"], "UNKNOWN")

    ltp = safe_get(payload, ["signal", "legs", 0, "marketData", "ltp"])
    if ltp is None:
        ltp = safe_get(payload, ["signal", "legs", 0, "ltp"])

    # ── Direction ─────────────────────────────────────────────────────────────
    option_type_upper = str(option_type).upper() if option_type else ""
    if option_type_upper == "CE":
        direction = "LONG"
        option_type_out = "CE"
    elif option_type_upper == "PE":
        direction = "SHORT"
        option_type_out = "PE"
    else:
        direction = "UNKNOWN"
        option_type_out = "UNKNOWN"

    # ── Construct the standardized object ─────────────────────────────────────
    return {
        "signal_id": signal_id,
        "strategy_name": strategy_name,
        "symbol": symbol,
        "direction": direction,
        "signal_type": signal_type,
        "option_type": option_type_out,
        "strike": strike,
        "expiry": expiry,
        "ltp": ltp,
        "timestamp": timestamp,
        "channel": channel
    }
