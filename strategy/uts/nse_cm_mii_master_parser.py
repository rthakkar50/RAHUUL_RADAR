"""Offline parser for NSE CM MII daily security-master gzip CSV files.

This parser preserves the source's security token and record-update timestamp.
It does not fetch, authenticate, receipt, or independently approve the file.
"""
import csv
import gzip
import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from strategy.uts.angel_exchange_reconciliation import ExchangeCashReference
from strategy.uts.cash_tick_decoder import decode_nse_cash_tick_paise

_REQUIRED = {
    "FinInstrmId", "TckrSymb", "SctySrs", "ISIN",
    "NewBrdLotQty", "BidIntrvl", "UpdDt", "DelFlg",
}
_TOKEN = re.compile(r"[1-9][0-9]*")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]*")
_NSE_EPOCH = datetime(1980, 1, 1, tzinfo=timezone.utc)
_MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class NSECashMasterRecord(ExchangeCashReference):
    """Active EQ reference row with NSE-specific identity and timestamp."""

    token: str
    isin: str
    record_updated_at: datetime


def parse_nse_cm_mii_master(payload, *, retrieved_at):
    """Parse original .csv.gz bytes into active NSE EQ references.

    Only SctySrs=EQ and DelFlg=N rows are returned. BidIntrvl is decoded from
    paise to rupees using the NSE CM price-unit rule. PrtdToTrad and market
    status flags are deliberately retained in the raw file only; this parser
    does not claim to decide real-time order eligibility.
    """
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Original non-empty gzip payload required")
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
        updated_raw = row.get("UpdDt")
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
        try:
            record_updated_at = _NSE_EPOCH + timedelta(seconds=int(updated_raw))
        except (OverflowError, ValueError) as exc:
            raise ValueError("Invalid NSE record update timestamp") from exc

        tick_size = decode_nse_cash_tick_paise(tick_raw)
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
        ))

    if not result:
        raise ValueError("No active NSE EQ records in master")
    return tuple(result)
