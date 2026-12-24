"""Offline Angel cash-master parser; no authentication or production adapter."""
import json
import math
from dataclasses import dataclass
import re
from decimal import Decimal
from datetime import datetime
from strategy.uts.market_profiles import InstrumentContractSpec

_TOKEN = re.compile(r"[1-9][0-9]*")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]*-EQ")

def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


@dataclass(frozen=True)
class AngelCashRawRecord:
    """NSE cash identity and source tick value without canonical unit meaning."""

    token: str
    symbol: str
    lot_size: int
    raw_tick_size: Decimal


def parse_angel_cash_master_raw(payload):
    """Parse Angel NSE EQ rows as raw source records, without rupee tick semantics."""
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Original non-empty Angel bytes required")
    data = json.loads(payload, object_pairs_hook=_object)
    if not isinstance(data, list) or not data:
        raise ValueError("Non-empty master list required")
    result, tokens, symbols = [], set(), set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Malformed master record")
        if item.get("exch_seg") not in ("NSE", "nse_cm"):
            continue
        symbol = item.get("symbol")
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
            continue
        if item.get("instrumenttype") not in ("", "EQ") or item.get("expiry") != "":
            raise ValueError("Unverified cash equity classification")
        token, lot, raw_tick = item.get("token"), item.get("lotsize"), item.get("tick_size")
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise ValueError("Invalid token")
        if not isinstance(lot, str) or not _TOKEN.fullmatch(lot):
            raise ValueError("Invalid lot size")
        if not isinstance(raw_tick, str) or not raw_tick.strip():
            raise ValueError("Missing tick size")
        try:
            tick = Decimal(raw_tick)
        except Exception as exc:
            raise ValueError("Invalid raw tick size") from exc
        if not tick.is_finite() or tick <= 0:
            raise ValueError("Invalid raw tick size")
        if token in tokens or symbol in symbols:
            raise ValueError("Duplicate token or symbol")
        tokens.add(token)
        symbols.add(symbol)
        result.append(AngelCashRawRecord(token, symbol[:-3], int(lot), tick))
    if not result:
        raise ValueError("No eligible cash equity records")
    return tuple(result)

def parse_angel_cash_master(payload, *, retrieved_at, decode_tick):
    """Parse only NSE cash equities. Caller must authenticate source separately.

    decode_tick is an approved source-unit decoder; no production decoder is supplied.
    Reject the entire batch on ambiguous or invalid eligible records.
    """
    if not isinstance(payload, bytes) or not payload or not callable(decode_tick):
        raise ValueError("Original bytes and tick decoder required")
    if not isinstance(retrieved_at, datetime) or retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
        raise ValueError("Aware retrieval timestamp required")
    data = json.loads(payload, object_pairs_hook=_object)
    if not isinstance(data, list) or not data:
        raise ValueError("Non-empty master list required")
    result, tokens, symbols = [], set(), set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Malformed master record")
        if item.get("exch_seg") not in ("NSE", "nse_cm"):
            continue
        symbol = item.get("symbol")
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
            continue
        if item.get("instrumenttype") not in ("", "EQ") or item.get("expiry") != "":
            raise ValueError("Unverified cash equity classification")
        token, lot, raw_tick = item.get("token"), item.get("lotsize"), item.get("tick_size")
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise ValueError("Invalid token")
        if not isinstance(lot, str) or not _TOKEN.fullmatch(lot):
            raise ValueError("Invalid lot size")
        if not isinstance(raw_tick, str) or not raw_tick.strip():
            raise ValueError("Missing tick size")
        tick = decode_tick(raw_tick)
        if (not isinstance(tick, Decimal) or not tick.is_finite() or tick <= 0
                or not math.isfinite(float(tick)) or float(tick) <= 0):
            raise ValueError("Invalid decoded tick size")
        if token in tokens or symbol in symbols:
            raise ValueError("Duplicate token or symbol")
        tokens.add(token)
        symbols.add(symbol)
        contract = InstrumentContractSpec(
            symbol=symbol[:-3], market_id="NSE_CASH", exchange_segment="NSE",
            instrument_type="EQUITY", instrument_token=token, lot_size=int(lot),
            quantity_step=1, point_value_per_quantity_unit=1.0,
            tick_size=float(tick), product="I", source="BROKER_INSTRUMENT_MASTER",
            retrieved_at=retrieved_at)
        result.append((token, contract))
    if not result:
        raise ValueError("No eligible cash equity records")
    return tuple(result)
