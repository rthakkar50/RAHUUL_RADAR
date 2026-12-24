"""Offline parser for NSE CM MII daily security-master gzip CSV files.

Source unit conversion is intentionally injected. The parser preserves the
raw BidIntrvl value and never assumes that a similarly named field in another
NSE master format has the same unit contract.
"""
import csv
import gzip
import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from strategy.uts.angel_exchange_reconciliation import ExchangeCashReference

_REQUIRED = {
    "FinInstrmId", "TckrSymb", "SctySrs", "ISIN",
    "NewBrdLotQty", "BidIntrvl", "TickSz", "UpdDt", "DelFlg",
    "PrtdToTrad", "SctyStsNrmlMkt", "ElgbltyNrmlMkt",
}
_TOKEN = re.compile(r"[1-9][0-9]*")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]*")
_NSE_EPOCH = datetime(1980, 1, 1, tzinfo=timezone.utc)
_MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class NSECashMasterRecord(ExchangeCashReference):
    """Active EQ reference row; tick_size unit is decoder-defined, not implied."""

    token: str
    isin: str
    record_updated_at: datetime
    raw_bid_interval: str
    raw_tick_sz: str
    permitted_to_trade_raw: str
    normal_market_status_raw: str
    normal_market_eligible_raw: str


def parse_nse_cm_mii_master(payload, *, retrieved_at, decode_tick):
    """Parse original .csv.gz bytes into active NSE EQ references.

    Only SctySrs=EQ and DelFlg=N rows are returned. decode_tick must be
    explicitly supplied by a caller. For raw cross-source comparison, use
    parse_raw_tick_decimal (which performs no unit conversion). Do not treat
    that raw numeric as a rupee tick size or live order permission.

    Trading/eligibility values are preserved verbatim; no order eligibility
    is inferred from this offline reference parser.
    """
    if not isinstance(payload, bytes) or not payload or not callable(decode_tick):
        raise ValueError("Original gzip bytes and explicit tick decoder required")
    if (not isinstance(retrieved_at, datetime) or retrieved_at.tzinfo is None
            or retrieved_at.utcoffset() is None):
        raise ValueError("Aware retrieval timestamp required")
    if not payload.startswith(b"\x1f\x8b"):
        raise ValueError("NSE master must be gzip-compressed")

    try:
        with gzip.GzipFile(fileobj=io.BytesIO(payload), mode="rb") as stream:
            raw_csv = stream.read(_MAX_UNCOMPRESSED_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise ValueError("Invalid or incomplete NSE gzip payload") from exc
    if len(raw_csv) > _MAX_UNCOMPRESSED_BYTES:
        raise ValueError("NSE master exceeds uncompressed size limit")

    try:
        text = raw_csv.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("NSE master is not valid UTF-8") from exc

    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("Missing or duplicate NSE CSV headers")
    if not _REQUIRED.issubset(set(reader.fieldnames)):
        raise ValueError("NSE CSV schema is missing required MII fields")

    result, tokens, symbols = [], set(), set()
    for row in reader:
        if None in row:
            raise ValueError("NSE CSV row has unexpected extra columns")
        if row.get("SctySrs") != "EQ":
            continue
        delete_flag = row.get("DelFlg")
        if delete_flag == "Y":
            continue
        if delete_flag != "N":
            raise ValueError("Invalid NSE delete flag")

        token = row.get("FinInstrmId")
        symbol = row.get("TckrSymb")
        isin = row.get("ISIN")
        lot_raw = row.get("NewBrdLotQty")
        tick_raw = row.get("BidIntrvl")
        tick_sz_raw = row.get("TickSz")
        updated_raw = row.get("UpdDt")
        permitted_raw = row.get("PrtdToTrad")
        status_raw = row.get("SctyStsNrmlMkt")
        eligible_raw = row.get("ElgbltyNrmlMkt")
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise ValueError("Invalid NSE cash token")
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
            raise ValueError("Invalid NSE cash symbol")
        if not isinstance(isin, str) or not isin.strip():
            raise ValueError("Missing NSE ISIN")
        if not isinstance(lot_raw, str) or not _TOKEN.fullmatch(lot_raw):
            raise ValueError("Invalid NSE board lot quantity")
        if not isinstance(updated_raw, str) or not _TOKEN.fullmatch(updated_raw):
            raise ValueError("Invalid NSE record update timestamp")
        if not isinstance(tick_sz_raw, str):
            raise ValueError("Invalid NSE TickSz raw field")
        if not isinstance(permitted_raw, str) or not permitted_raw.strip():
            raise ValueError("Missing NSE permitted-to-trade raw field")
        if not isinstance(status_raw, str) or not status_raw.strip().isdigit():
            raise ValueError("Invalid NSE normal-market status raw field")
        if not isinstance(eligible_raw, str) or not eligible_raw.strip():
            raise ValueError("Missing NSE normal-market eligibility raw field")
        try:
            record_updated_at = _NSE_EPOCH + timedelta(seconds=int(updated_raw))
        except (OverflowError, ValueError) as exc:
            raise ValueError("Invalid NSE record update timestamp") from exc

        tick_size = decode_tick(tick_raw)
        if not isinstance(tick_size, Decimal) or not tick_size.is_finite() or tick_size <= 0:
            raise ValueError("Explicit tick decoder must return a positive finite Decimal")
        if token in tokens or symbol in symbols:
            raise ValueError("Duplicate active NSE EQ token or symbol")
        tokens.add(token)
        symbols.add(symbol)
        result.append(NSECashMasterRecord(
            symbol=symbol,
            lot_size=int(lot_raw),
            tick_size=tick_size,
            token=token,
            isin=isin.strip(),
            record_updated_at=record_updated_at,
            raw_bid_interval=tick_raw,
            raw_tick_sz=tick_sz_raw,
            permitted_to_trade_raw=permitted_raw,
            normal_market_status_raw=status_raw,
            normal_market_eligible_raw=eligible_raw,
        ))

    if not result:
        raise ValueError("No active NSE EQ records in master")
    return tuple(result)
