"""
connectors/dhan_connector.py
-----------------------------
Thin wrapper around the DhanHQ Python SDK.
Provides live market data, option chain data, candles, and index quotes.
"""

from __future__ import annotations
import asyncio
import os
from datetime import date, timedelta
from typing import Optional
from functools import lru_cache

from config.settings import get_settings
from utils.logger import get_logger

settings = get_settings()
logger = get_logger("dhan_connector", settings.log_file, settings.log_level)


SECURITY_MAP = {
    "NIFTY": 13,
    "NIFTY 50": 13,
    "BANKNIFTY": 25,
    "NIFTY BANK": 25,
    "FINNIFTY": 27,
    "MIDCPNIFTY": 442,
    "SENSEX": 1,
}

def symbol_to_security_id(symbol: str) -> str:
    return str(SECURITY_MAP.get(symbol.upper().strip(), "25"))

def exchange_segment(symbol: str) -> str:
    # Based on user mapping: INDEX -> NSE_EQ, OPTIONS -> IDX_I
    # If the symbol suffix indicates option (CE/PE), we treat it as OPTIONS
    s = symbol.upper()
    if any(x in s for x in [" CE", " PE", "-CE", "-PE"]):
        return "IDX_I"
    return "NSE_EQ"

def instrument_type(symbol: str) -> str:
    # Based on user mapping: INDEX -> INDEX, OPTIONS -> OPTIDX
    s = symbol.upper()
    if any(x in s for x in [" CE", " PE", "-CE", "-PE"]):
        return "OPTIDX"
    return "INDEX"


class DhanConnector:
    """
    Async-compatible wrapper for Dhan market data APIs.
    All heavy I/O calls are wrapped with asyncio.to_thread so they can
    be awaited from an async context without blocking the event loop.
    """

    def __init__(self) -> None:
        self._client = None
        self._initialized = False

    def _init_client(self) -> None:
        if self._initialized:
            return
        try:
            from dhanhq import dhanhq  # type: ignore
            self._client = dhanhq(settings.dhan_client_id, settings.dhan_access_token)
            self._initialized = True
            logger.info("Dhan client initialized")
        except ImportError:
            logger.warning("dhanhq package not installed; market data calls will return mock data")
        except Exception as exc:
            logger.error("Dhan client init failed", extra={"error": str(exc)})

    def reinitialize(self, new_token: str) -> None:
        try:
            from dhanhq import dhanhq  # type: ignore
            client_id = os.environ.get("DHAN_CLIENT_ID", settings.dhan_client_id)
            self._client      = dhanhq(client_id, new_token)
            self._initialized = True
            logger.info("Dhan client re-initialised with new token")
        except Exception as exc:
            logger.error("Dhan client re-init failed", extra={"error": str(exc)})
            self._initialized = False

    # ── Public API ────────────────────────────────────────────────────────────

    from langsmith import traceable

    @traceable(name="DhanMarketDataFetch")
    async def get_quote(self, security_id: str, exchange_segment: str = "NSE_EQ") -> dict:
        self._init_client()
        if not self._client:
            return self._mock_quote(security_id)

        def _call():
            payload = {exchange_segment: [int(security_id)]}
            logger.info(f"[Dhan Request]\nendpoint: quote_data\npayload: {payload}")
            try:
                res = self._client.quote_data(payload)
                status = res.get('status', 'unknown') if isinstance(res, dict) else 'unknown'
                body_str = str(res)[:500]
                logger.info(f"[Dhan Response]\nstatus: {status}\nbody: {body_str}")
                
                if isinstance(res, dict) and res.get('status', '').lower() == 'failure':
                    raise Exception(f"API Error: {res.get('remarks', str(res))}")
                return res
            except Exception as e:
                logger.error(f"[Dhan Error]\nHTTP/Exception: {type(e).__name__}\nMessage: {str(e)}")
                raise

        try:
            result = await asyncio.to_thread(_call)
            return result.get("data", {}) if isinstance(result, dict) else result
        except Exception:
            return self._mock_quote(security_id)

    @traceable(name="DhanMarketDataFetch")
    async def get_index_quote(self, security_id: str, exchange_segment: str = "NSE_EQ") -> dict:
        self._init_client()
        if not self._client:
            return self._mock_index_quote(security_id)

        def _call():
            payload = {exchange_segment: [int(security_id)]}
            logger.info(f"[Dhan Request]\nendpoint: quote_data\npayload: {payload}")
            try:
                res = self._client.quote_data(payload)
                
                status = res.get('status', 'unknown') if isinstance(res, dict) else 'unknown'
                body_str = str(res)[:500]
                logger.info(f"[Dhan Response]\nstatus: {status}\nbody: {body_str}")
                
                if isinstance(res, dict) and res.get('status', '').lower() == 'failure':
                    raise Exception(f"API Error: {res.get('remarks', str(res))}")
                return res
            except Exception as e:
                logger.error(f"[Dhan Error]\nHTTP/Exception: {type(e).__name__}\nMessage: {str(e)}")
                raise

        try:
            result = await asyncio.to_thread(_call)
            data = result.get("data", {}) if isinstance(result, dict) else {}
            if isinstance(data, dict):
                inner = data.get(security_id, data.get(str(security_id), {}))
                if isinstance(inner, dict) and inner:
                    return inner
            return self._mock_index_quote(security_id)
        except Exception:
            return self._mock_index_quote(security_id)

    async def get_nearest_expiry(self, underlying_security_id: str, underlying_segment: str) -> str:
        self._init_client()
        if not self._client:
            return ""
            
    def _extract_data_list(self, res: any) -> list:
        if isinstance(res, list):
            return res
        if not isinstance(res, dict):
            return []
            
        # Try 'data' key first as it's the most common
        d = res.get("data", [])
        if isinstance(d, list):
            return d
        if isinstance(d, dict):
            # Recurse one level if data is a dict (e.g., {'data': {'data': [...]}})
            return self._extract_data_list(d)
        
        # Try 'oc' for option chains
        oc = res.get("oc", [])
        if isinstance(oc, list):
            return oc
            
        return []

    async def get_nearest_expiry(self, underlying_security_id: str, underlying_segment: str) -> str:
        self._init_client()
        if not self._client:
            return ""
            
        def _call():
            logger.info(f"[Dhan Request]\nendpoint: expiry_list\nunderlying_security_id: {underlying_security_id}\nunderlying_segment: {underlying_segment}")
            try:
                res = self._client.expiry_list(int(underlying_security_id), underlying_segment)
                status = res.get('status', 'unknown') if isinstance(res, dict) else 'unknown'
                logger.info(f"[Dhan Response]\nstatus: {status}\nbody: {str(res)[:100]}")
                if isinstance(res, dict) and res.get('status', '').lower() == 'failure':
                    raise Exception(f"API Error: {res.get('remarks', str(res))}")
                return res
            except Exception as e:
                logger.error(f"[Dhan Error]\nexception_type: {type(e).__name__}\nmessage: {str(e)}")
                raise
                
        try:
            result = await asyncio.to_thread(_call)
            data = self._extract_data_list(result)
            
            if data:
                # Filter to get the nearest future expiry (>= today)
                today_str = date.today().strftime("%Y-%m-%d")
                future_expiries = [e for e in data if isinstance(e, str) and e >= today_str]
                selected = future_expiries[0] if future_expiries else data[0]
                
                logger.info(f"\n[Dhan Expiry Resolver]\nAvailable expiries: {data}\nSelected expiry: {selected}\n")
                return selected
            
            logger.info(f"\n[Dhan Expiry Resolver]\nAvailable expiries: []\nSelected expiry: fallback\n")
            return ""
        except Exception:
            return ""

    @traceable(name="OptionChainFetch")
    async def get_option_chain_for_pcr(self, underlying: str) -> list[dict]:
        self._init_client()
        if not self._client:
            return self._mock_option_chain()

        sec_id = symbol_to_security_id(underlying)
        # Use IDX_I for underlying segment as required by current prompt for Indices
        underlying_segment = "IDX_I"
        
        expiry_str = await self.get_nearest_expiry(sec_id, underlying_segment)
        if not expiry_str:
            today = date.today()
            days_to_thursday = (3 - today.weekday()) % 7
            nearest_expiry = today + timedelta(days=days_to_thursday if days_to_thursday else 7)
            expiry_str = nearest_expiry.strftime("%Y-%m-%d")

        def _call():
            req_str = f"[Dhan Request]\nendpoint: option_chain\nunderlying_security_id: {int(sec_id)}\nunderlying_segment: {underlying_segment}\nexpiry: {expiry_str}"
            logger.info(req_str)
            try:
                # Use positional arguments as audited in SDK signature: (under_security_id, under_exchange_segment, expiry)
                res = self._client.option_chain(
                    int(sec_id),
                    underlying_segment,
                    expiry_str
                )
                
                status = res.get('status', 'unknown') if isinstance(res, dict) else 'unknown'
                body_str = str(res)[:500]
                logger.info(f"[Dhan Response]\nstatus: {status}\nbody: {body_str}")
                
                if isinstance(res, dict) and res.get('status', '').lower() == 'failure':
                    raise Exception(f"API Error: {res.get('remarks', str(res))}")
                return res
            except Exception as e:
                logger.error(f"[Dhan Error]\nHTTP/Exception: {type(e).__name__}\nMessage: {str(e)}")
                raise

        try:
            result = await asyncio.to_thread(_call)
            oc_data = self._extract_data_list(result)
            
            logger.info(f"Option Chain Data size: {len(oc_data)}")
            flat: list[dict] = []
            for entry in oc_data:
                if not isinstance(entry, dict):
                    continue
                for opt_type in ("CE", "PE"):
                    leg = entry.get(opt_type, {})
                    if leg:
                        flat.append({
                            "optionType":  opt_type,
                            "strikePrice": entry.get("strikePrice", 0),
                            "oi":          float(leg.get("oi", 0)),
                            "volume":      float(leg.get("volume", 0)),
                        })
            return flat
        except Exception:
            return self._mock_option_chain()

    @traceable(name="DhanCandleFetch")
    async def get_intraday_candles(
        self,
        security_id: str,
        exchange_segment: str = "NSE_EQ",
        instrument_type: str = "INDEX",
        interval: str = "15",
        lookback_days: int = 1,
    ) -> list[dict]:
        self._init_client()
        if not self._client:
            return self._mock_candles(interval)

        today     = date.today()
        from_date = (today - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        to_date   = today.strftime("%Y-%m-%d")

        def _call():
            req_str = f"[Dhan Request]\nendpoint: intraday_minute_data\nsecurity_id: {security_id}\nexchange_segment: {exchange_segment}\ninstrument_type: {instrument_type}\nfrom_date: {from_date}\nto_date: {to_date}\ninterval: {int(interval)}"
            logger.info(req_str)
            try:
                # Dhan SDK explicit signature: (self, security_id, exchange_segment, instrument_type, from_date, to_date, interval)
                # The SDK internally checks `if interval in [1, 5, 15, 25, 60]`, so it MUST be an integer!
                res = self._client.intraday_minute_data(str(security_id), exchange_segment, instrument_type, from_date, to_date, int(interval))
                
                status = res.get('status', 'unknown') if isinstance(res, dict) else 'unknown'
                body_str = str(res)[:500]
                logger.info(f"[Dhan Response]\nstatus: {status}\nbody: {body_str}")
                
                if isinstance(res, dict) and res.get('status', '').lower() == 'failure':
                    raise Exception(f"API Error: {res.get('remarks', str(res))}")
                return res
            except Exception as e:
                logger.error(f"[Dhan Error]\nHTTP/Exception: {type(e).__name__}\nMessage: {str(e)}")
                raise

        try:
            result = await asyncio.to_thread(_call)
            raw = result.get("data", []) if isinstance(result, dict) else []
            if raw and isinstance(raw[0], (list, tuple)):
                return [
                    {
                        "timestamp": r[0],
                        "open":      float(r[1]),
                        "high":      float(r[2]),
                        "low":       float(r[3]),
                        "close":     float(r[4]),
                        "volume":    float(r[5]) if len(r) > 5 else 0.0,
                    }
                    for r in raw
                ]
            if isinstance(raw, list):
                 return raw
            return self._mock_candles(interval)
        except Exception:
            return self._mock_candles(interval)

    async def get_candles(self, security_id: str, exchange_segment: str,
                          instrument_type: str, from_date: str, to_date: str,
                          interval: str = "5") -> list[dict]:
        self._init_client()
        if not self._client:
            return []

        def _call():
            return self._client.intraday_minute_data(
                security_id=str(security_id),
                exchange_segment=exchange_segment,
                instrument_type=instrument_type,
                interval=str(interval),
                from_date=from_date,
                to_date=to_date,
            )

        try:
            result = await asyncio.to_thread(_call)
            return result.get("data", [])
        except Exception as exc:
            logger.error("Dhan get_candles failed", extra={"error": str(exc)})
            return []

    # ── Mock helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _mock_quote(security_id: str) -> dict:
        return {
            "ltp": 22500.0, "open": 22400.0, "high": 22600.0,
            "low": 22350.0, "close": 22450.0, "volume": 1_000_000,
        }

    @staticmethod
    def _mock_index_quote(security_id: str) -> dict:
        return {"ltp": 15.5, "open": 15.2, "high": 16.0, "low": 14.9, "close": 15.5}

    @staticmethod
    def _mock_candles(interval: str = "15") -> list[dict]:
        base = 22400.0
        candles = []
        for i in range(25):
            close = base + i * 20
            candles.append({
                "timestamp": f"2026-03-13T{9 + i // 4:02d}:{(i % 4) * 15:02d}:00",
                "open":  close - 10,
                "high":  close + 15,
                "low":   close - 15,
                "close": close,
                "volume": 500_000.0,
            })
        return candles

    @staticmethod
    def _mock_option_chain() -> list[dict]:
        records = []
        for s in range(22000, 23100, 100):
            records.append({"optionType": "CE", "strikePrice": s, "oi": 1_000_000.0, "volume": 50_000.0})
            records.append({"optionType": "PE", "strikePrice": s, "oi": 1_200_000.0, "volume": 60_000.0})
        return records

async def test_dhan_connection():
    """Diagnostic test function for Dhan API."""
    import logging
    print("\n--- STARTING DHAN API DIAGNOSTICS ---")
    dhan = DhanConnector()
    print("\nTest 1: NIFTY quote (Index)")
    quote = await dhan.get_quote(security_id="13", exchange_segment="NSE_EQ")
    print(f"Quote result: {bool(quote)}")
    
    print("\nTest 2: BANKNIFTY candles (Index)")
    candles = await dhan.get_intraday_candles(security_id="25", exchange_segment="NSE_EQ", instrument_type="INDEX", interval="15")
    print(f"Candles received: {len(candles)}")
    
    print("\nTest 3: BANKNIFTY option chain (IDX_I, OPTIDX)")
    oc = await dhan.get_option_chain_for_pcr("BANKNIFTY")
    print(f"Option legs received: {len(oc)}")
    print("\n--- DIAGNOSTICS COMPLETE ---\n")

if __name__ == "__main__":
    asyncio.run(test_dhan_connection())
