"""Fail-closed HTTPS acquisition for official UTS source masters.

This module captures real HTTP metadata and exact response bytes. It does not
invent report-page selection, does not mark the source independently approved,
and never publishes a production instrument catalog.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from email.message import Message
import json
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, unquote
from urllib.request import (
    HTTPSHandler,
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from strategy.uts.angel_master_receipt import (
    ANGEL_MASTER_URL,
    AngelMasterReceipt,
)
from strategy.uts.nse_cm_source_receipt import (
    NSE_REPORTS_PAGE,
    NSE_ARCHIVE_HOSTS,
    NSECMSourceReceipt,
)
from hashlib import sha256

ANGEL_ALLOWED_HOSTS = frozenset({
    "margincalculator.angelone.in",
    "margincalculator.angelbroking.com",
})
NSE_LISTED_EDITION = "NSE Listed securities"
NSE_OTHER_EDITION = "NSE Listed and BSE Exclusive securities"
MAX_ANGEL_BYTES = 128 * 1024 * 1024
MAX_NSE_BYTES = 64 * 1024 * 1024
_MAX_REDIRECTS = 3
_CHUNK_SIZE = 1024 * 1024
_NSE_NAME = re.compile(r"NSE_CM_security_[0-9]{8}\.csv\.gz")


class SourceAcquisitionError(RuntimeError):
    """The requested official source could not be captured safely."""


@dataclass(frozen=True)
class CapturedSource:
    payload: bytes
    receipt: object


class _AllowlistedRedirectHandler(HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        super().__init__()
        self.allowed_hosts = frozenset(allowed_hosts)
        self.redirect_chain = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname not in self.allowed_hosts:
            raise SourceAcquisitionError("Redirect left the official HTTPS host allowlist")
        if len(self.redirect_chain) >= _MAX_REDIRECTS:
            raise SourceAcquisitionError("Too many source redirects")
        self.redirect_chain.append(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _valid_https_url(url, allowed_hosts):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Non-empty source URL required")
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname not in allowed_hosts
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("Source URL is outside the official HTTPS host allowlist")
    return parsed


def _header_filename(content_disposition):
    if not content_disposition:
        return ""
    message = Message()
    message["content-disposition"] = content_disposition
    return message.get_filename() or ""


def _fetch_https(url, *, allowed_hosts, max_bytes, timeout, referer, expected_path):
    parsed = _valid_https_url(url, allowed_hosts)
    if expected_path is not None and parsed.path != expected_path:
        raise ValueError("Unexpected source file path")
    redirects = _AllowlistedRedirectHandler(allowed_hosts)
    request = Request(
        url,
        headers={
            "User-Agent": "RAHUUL_RADAR-UTS-Source-Capture/1.0",
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            **({"Referer": referer} if referer else {}),
        },
        method="GET",
    )
    opener = build_opener(
        HTTPSHandler(context=ssl.create_default_context()),
        redirects,
    )
    try:
        response = opener.open(request, timeout=timeout)
    except SourceAcquisitionError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise SourceAcquisitionError(
            f"Official source HTTPS request failed ({type(exc).__name__}): {exc}"
        ) from exc

    with response:
        status = response.getcode()
        if type(status) is not int or status != 200:
            raise SourceAcquisitionError("Source HTTP status must be exactly 200")
        final_url = response.geturl()
        final = _valid_https_url(final_url, allowed_hosts)
        if expected_path is not None and final.path != expected_path:
            raise SourceAcquisitionError("Final source URL path changed")
        if expected_path is not None:
            for redirect_url in redirects.redirect_chain:
                if urlparse(redirect_url).path != expected_path:
                    raise SourceAcquisitionError("Redirect changed the expected source file path")
        content_type = (response.headers.get("Content-Type") or "").strip()
        media_type = content_type.split(";", 1)[0].strip().lower()
        if not content_type or media_type in {"text/html", "application/xhtml+xml"}:
            raise SourceAcquisitionError("Source response is missing or has an HTML Content-Type")
        raw_length = response.headers.get("Content-Length")
        length_header = None
        if raw_length is not None:
            try:
                length_header = int(raw_length)
            except (TypeError, ValueError) as exc:
                raise SourceAcquisitionError("Invalid Content-Length header") from exc
            if length_header < 1 or length_header > max_bytes:
                raise SourceAcquisitionError("Content-Length outside allowed bounds")

        chunks = []
        byte_count = 0
        while True:
            chunk = response.read(_CHUNK_SIZE)
            if not chunk:
                break
            byte_count += len(chunk)
            if byte_count > max_bytes:
                raise SourceAcquisitionError("Source file exceeds configured size limit")
            chunks.append(chunk)
        if byte_count <= 0:
            raise SourceAcquisitionError("Empty source response")
        if length_header is not None and byte_count != length_header:
            raise SourceAcquisitionError("Downloaded bytes do not match Content-Length")

        disposition = response.headers.get("Content-Disposition", "")
        return (
            b"".join(chunks),
            status,
            content_type,
            length_header,
            disposition,
            final_url,
            tuple(redirects.redirect_chain),
        )


def download_angel_master(*, timeout=90):
    """Download and validate the official daily Angel One instrument JSON."""
    _valid_https_url(ANGEL_MASTER_URL, ANGEL_ALLOWED_HOSTS)
    payload, status, content_type, content_length, disposition, final_url, redirects = (
        _fetch_https(
            ANGEL_MASTER_URL,
            allowed_hosts=ANGEL_ALLOWED_HOSTS,
            max_bytes=MAX_ANGEL_BYTES,
            timeout=timeout,
            referer="https://smartapi.angelone.in/docs/",
            expected_path="/OpenAPI_File/files/OpenAPIScripMaster.json",
        )
    )
    if _header_filename(disposition) not in {"", "OpenAPIScripMaster.json"}:
        raise SourceAcquisitionError("Unexpected Angel Content-Disposition filename")
    try:
        decoded = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceAcquisitionError("Angel master response is not valid JSON") from exc
    if not isinstance(decoded, list) or not decoded:
        raise SourceAcquisitionError("Angel instrument master must be a non-empty JSON array")

    retrieved_at = datetime.now(timezone.utc)
    from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master_raw
    parse_angel_cash_master_raw(payload)
    from hashlib import sha256
    receipt = AngelMasterReceipt(
        source_url=ANGEL_MASTER_URL,
        retrieved_at=retrieved_at,
        http_status=status,
        content_type=content_type,
        byte_length=len(payload),
        payload_sha256=sha256(payload).hexdigest(),
        final_url=final_url,
        redirect_chain=redirects,
        content_length_header=content_length,
        content_disposition=disposition,
    )
    return CapturedSource(payload=payload, receipt=receipt)


def download_nse_cm_mii_master(source_url, *, report_edition, timeout=90):
    """Download the exact NSE-listed-only MII file selected on All Reports.

    The source URL must be copied from the report link after explicitly
    choosing the 'NSE Listed securities' edition. The alternate combined
    edition is rejected rather than silently substituted.
    """
    if report_edition != NSE_LISTED_EDITION:
        raise ValueError("Select the exact 'NSE Listed securities' edition")
    parsed = _valid_https_url(source_url, NSE_ARCHIVE_HOSTS)
    filename = unquote(parsed.path.rsplit("/", 1)[-1])
    if not _NSE_NAME.fullmatch(filename):
        raise ValueError("Expected dated NSE_CM_security_YYYYMMDD.csv.gz filename")
    expected_path = "/content/cm/" + filename
    if parsed.path != expected_path:
        raise ValueError("Unexpected NSE CM archive path")

    payload, status, content_type, content_length, disposition, final_url, redirects = (
        _fetch_https(
            source_url,
            allowed_hosts=NSE_ARCHIVE_HOSTS,
            max_bytes=MAX_NSE_BYTES,
            timeout=timeout,
            referer=NSE_REPORTS_PAGE,
            expected_path=expected_path,
        )
    )
    if not payload.startswith(b"\x1f\x8b"):
        raise SourceAcquisitionError("NSE MII response is not a gzip file")
    disposition_name = _header_filename(disposition)
    if disposition_name and disposition_name != filename:
        raise SourceAcquisitionError("NSE Content-Disposition filename mismatch")

    retrieved_at = datetime.now(timezone.utc)
    from strategy.uts.cash_tick_decoder import decode_nse_mii_bid_interval_paise
    from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
    parse_nse_cm_mii_master(
        payload,
        retrieved_at=retrieved_at,
        decode_tick=decode_nse_mii_bid_interval_paise,
    )
    from hashlib import sha256
    receipt = NSECMSourceReceipt(
        source_url=source_url,
        report_page_url=NSE_REPORTS_PAGE,
        report_edition=report_edition,
        file_name=filename,
        retrieved_at=retrieved_at,
        http_status=status,
        content_type=content_type,
        byte_length=len(payload),
        payload_sha256=sha256(payload).hexdigest(),
        final_url=final_url,
        redirect_chain=redirects,
        content_length_header=content_length,
        content_disposition=disposition,
    )
    return CapturedSource(payload=payload, receipt=receipt)


_CAPTURE_SCHEMA = "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1"


def _load_capture_sidecar(payload_path, receipt_path, *, source_kind, receipt_type, expected_name):
    """Load exact bytes and typed metadata without granting independent approval."""
    payload_path = Path(payload_path)
    receipt_path = Path(receipt_path)
    try:
        payload = payload_path.read_bytes()
        document = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceAcquisitionError("Unable to read source capture and receipt sidecar") from exc

    if not isinstance(document, dict) or document.get("schema") != _CAPTURE_SCHEMA:
        raise SourceAcquisitionError("Unsupported source receipt sidecar schema")
    if document.get("source_kind") != source_kind:
        raise SourceAcquisitionError("Receipt sidecar source kind mismatch")
    if document.get("approval_status") != "PENDING_INDEPENDENT_REVIEW":
        raise SourceAcquisitionError("Capture sidecar is not in pending-review state")
    fields = document.get("receipt")
    if not isinstance(fields, dict):
        raise SourceAcquisitionError("Receipt sidecar object is missing")

    fields = dict(fields)
    timestamp = fields.get("retrieved_at")
    if not isinstance(timestamp, str):
        raise SourceAcquisitionError("Receipt timestamp is missing")
    try:
        fields["retrieved_at"] = datetime.fromisoformat(timestamp)
    except ValueError as exc:
        raise SourceAcquisitionError("Receipt timestamp is invalid") from exc
    if isinstance(fields.get("redirect_chain"), list):
        fields["redirect_chain"] = tuple(fields["redirect_chain"])

    try:
        receipt = receipt_type(**fields)
    except (TypeError, ValueError) as exc:
        raise SourceAcquisitionError("Receipt sidecar fields do not match schema") from exc

    if payload_path.name != expected_name(receipt):
        raise SourceAcquisitionError("Payload filename does not match its receipt")
    digest = sha256(payload).hexdigest()
    if len(payload) != receipt.byte_length or digest != receipt.payload_sha256:
        raise SourceAcquisitionError("Receipt sidecar does not match exact payload bytes")
    return CapturedSource(payload=payload, receipt=receipt)


def load_angel_capture(payload_path, receipt_path):
    """Load an Angel capture sidecar; independent approval remains outstanding."""
    return _load_capture_sidecar(
        payload_path,
        receipt_path,
        source_kind="ANGEL_ONE_DAILY_INSTRUMENT_MASTER",
        receipt_type=AngelMasterReceipt,
        expected_name=lambda receipt: "OpenAPIScripMaster.json",
    )


def load_nse_cm_capture(payload_path, receipt_path):
    """Load an NSE capture sidecar; independent edition approval remains outstanding."""
    return _load_capture_sidecar(
        payload_path,
        receipt_path,
        source_kind="NSE_CM_MII_NSE_LISTED_SECURITIES",
        receipt_type=NSECMSourceReceipt,
        expected_name=lambda receipt: receipt.file_name,
    )
