"""Paytm-native Security Master capture (raw CSV + HTTP receipt).

This module is deliberately separate from PaytmMoneyProvider. It never places
orders, authenticates a broker session, or publishes an execution catalogue.
The supported file_name must be obtained from Paytm's developer documentation
for the user's app; this module does not guess or invent it.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import ssl
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from urllib.parse import quote, urlparse
from uuid import uuid4
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

PAYTM_SECURITY_MASTER_BASE_URL = "https://developer.paytmmoney.com/data/v1/scrips/"
PAYTM_SECURITY_MASTER_HOST = "developer.paytmmoney.com"
PAYTM_CAPTURE_SCHEMA = "RAHUUL_RADAR_PAYTM_SECURITY_MASTER_CAPTURE_V1"
MAX_PAYTM_MASTER_BYTES = 256 * 1024 * 1024
MAX_REDIRECTS = 3
_FILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


class PaytmSecurityMasterCaptureError(RuntimeError):
    """A Paytm Security Master response failed closed validation."""


@dataclass(frozen=True)
class PaytmSecurityMasterReceipt:
    file_name: str
    source_url: str
    retrieved_at: datetime
    http_status: int
    content_type: str
    byte_length: int
    payload_sha256: str
    final_url: str
    redirect_chain: tuple[str, ...]
    content_length_header: int | None
    csv_headers: tuple[str, ...]
    csv_row_count: int


@dataclass(frozen=True)
class PaytmSecurityMasterCapture:
    payload: bytes
    receipt: PaytmSecurityMasterReceipt


def validate_paytm_file_name(file_name: str) -> str:
    """Validate a single documented Paytm filename/path segment; never guess it."""
    if not isinstance(file_name, str) or not _FILE_NAME_RE.fullmatch(file_name):
        raise ValueError("A documented Paytm Security Master file_name is required")
    if file_name in {".", ".."}:
        raise ValueError("Invalid Paytm Security Master file_name")
    return file_name


def inspect_paytm_csv(payload: bytes) -> tuple[tuple[str, ...], int]:
    """Validate generic CSV structure without assigning meanings to its columns."""
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Non-empty Paytm CSV bytes required")
    try:
        content = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Paytm Security Master is not valid UTF-8 CSV") from exc
    if "\x00" in content:
        raise ValueError("NUL byte found in Paytm CSV")
    if content.lstrip().lower().startswith(("<!doctype html", "<html", "<head")):
        raise ValueError("Paytm endpoint returned an HTML page, not a CSV")
    try:
        rows = csv.reader(io.StringIO(content, newline=""), strict=True)
        header_row = next(rows, None)
        if header_row is None:
            raise ValueError("Paytm CSV has no header")
        headers = tuple(value.strip() for value in header_row)
        if len(headers) < 2 or any(not value for value in headers):
            raise ValueError("Paytm CSV header is empty or not multi-column")
        folded = [value.casefold() for value in headers]
        if len(set(folded)) != len(folded):
            raise ValueError("Paytm CSV contains duplicate header names")

        data_rows = 0
        for row in rows:
            if not row or all(not value.strip() for value in row):
                continue
            if len(row) != len(headers):
                raise ValueError("Paytm CSV row width differs from its header")
            data_rows += 1
    except csv.Error as exc:
        raise ValueError("Malformed Paytm CSV") from exc
    if data_rows == 0:
        raise ValueError("Paytm Security Master CSV has no data rows")
    return headers, data_rows


def preview_paytm_csv(payload: bytes, *, limit: int = 5) -> tuple[dict[str, str], ...]:
    """Return a small raw-string CSV preview without interpreting field names."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 20:
        raise ValueError("Preview row limit must be an integer from 0 to 20")
    headers, _ = inspect_paytm_csv(payload)
    if limit == 0:
        return ()
    reader = csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    next(reader, None)  # already validated header
    samples = []
    for row in reader:
        if not row or all(not value.strip() for value in row):
            continue
        samples.append(dict(zip(headers, row)))
        if len(samples) >= limit:
            break
    return tuple(samples)


class _PaytmRedirectHandler(HTTPRedirectHandler):
    """Allow HTTPS redirects only to the exact Paytm host and requested path."""

    def __init__(self, expected_path: str):
        super().__init__()
        self.expected_path = expected_path
        self.redirect_chain: list[str] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if (
            parsed.scheme != "https"
            or parsed.hostname != PAYTM_SECURITY_MASTER_HOST
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.path != self.expected_path
            or parsed.query
        ):
            raise PaytmSecurityMasterCaptureError(
                "Paytm Security Master redirect left the exact HTTPS endpoint"
            )
        if len(self.redirect_chain) >= MAX_REDIRECTS:
            raise PaytmSecurityMasterCaptureError("Too many Paytm Security Master redirects")
        self.redirect_chain.append(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def capture_paytm_security_master(
    file_name: str,
    *,
    timeout: float = 30.0,
) -> PaytmSecurityMasterCapture:
    """Fetch the documented Paytm Security Master filename and retain raw bytes.

    The official Paytm Python SDK configures this route without a JWT token and
    returns response.text rather than JSON. Request headers mirror that SDK.
    HTTPS certificate verification remains enabled. No credentials or JWT are
    read or transmitted by this capture utility.
    """
    file_name = validate_paytm_file_name(file_name)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 5 <= timeout <= 300:
        raise ValueError("Timeout must be between 5 and 300 seconds")

    path = "/data/v1/scrips/" + quote(file_name, safe="._-")
    source_url = PAYTM_SECURITY_MASTER_BASE_URL + quote(file_name, safe="._-")
    redirect_handler = _PaytmRedirectHandler(path)
    request = Request(
        source_url,
        headers={
            "Content-Type": "application/json",
            "openapi-client-src": "sdk",
        },
        method="GET",
    )
    opener = build_opener(
        HTTPSHandler(context=ssl.create_default_context()),
        redirect_handler,
    )
    try:
        response = opener.open(request, timeout=float(timeout))
    except PaytmSecurityMasterCaptureError:
        raise
    except Exception as exc:
        raise PaytmSecurityMasterCaptureError(
            f"Paytm Security Master HTTPS request failed ({type(exc).__name__})"
        ) from exc

    with response:
        status = response.getcode()
        if type(status) is not int or status != 200:
            raise PaytmSecurityMasterCaptureError(
                f"Paytm Security Master HTTP status must be 200 (received {status!r})"
            )
        final_url = response.geturl()
        parsed_final = urlparse(final_url)
        if (
            parsed_final.scheme != "https"
            or parsed_final.hostname != PAYTM_SECURITY_MASTER_HOST
            or parsed_final.port not in (None, 443)
            or parsed_final.username
            or parsed_final.password
            or parsed_final.fragment
            or parsed_final.query
            or parsed_final.path != path
        ):
            raise PaytmSecurityMasterCaptureError("Unexpected Paytm Security Master final URL")

        content_type_values = response.headers.get_all("Content-Type", [])
        if len(content_type_values) != 1:
            raise PaytmSecurityMasterCaptureError(
                "Paytm response must contain exactly one Content-Type header"
            )
        content_type = (content_type_values[0] or "").strip()
        media_type = content_type.split(";", 1)[0].strip().lower()
        if not content_type or media_type in {
            "text/html",
            "application/xhtml+xml",
            "application/json",
            "application/problem+json",
        }:
            raise PaytmSecurityMasterCaptureError(
                "Paytm response Content-Type is not a CSV-compatible text/binary type"
            )

        content_length_values = response.headers.get_all("Content-Length", [])
        if len(content_length_values) > 1:
            raise PaytmSecurityMasterCaptureError(
                "Paytm response contains duplicate Content-Length headers"
            )
        raw_length = content_length_values[0] if content_length_values else None
        content_length_header = None
        if raw_length is not None:
            try:
                content_length_header = int(raw_length)
            except (TypeError, ValueError) as exc:
                raise PaytmSecurityMasterCaptureError(
                    "Invalid Paytm Content-Length header"
                ) from exc
            if not 1 <= content_length_header <= MAX_PAYTM_MASTER_BYTES:
                raise PaytmSecurityMasterCaptureError(
                    "Paytm Content-Length is outside configured bounds"
                )

        chunks = []
        byte_count = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            byte_count += len(chunk)
            if byte_count > MAX_PAYTM_MASTER_BYTES:
                raise PaytmSecurityMasterCaptureError(
                    "Paytm Security Master exceeds configured size limit"
                )
            chunks.append(chunk)
        payload = b"".join(chunks)
        if not payload:
            raise PaytmSecurityMasterCaptureError("Empty Paytm Security Master response")
        if content_length_header is not None and byte_count != content_length_header:
            raise PaytmSecurityMasterCaptureError(
                "Paytm response byte count differs from Content-Length"
            )

    try:
        csv_headers, csv_row_count = inspect_paytm_csv(payload)
    except ValueError as exc:
        raise PaytmSecurityMasterCaptureError(str(exc)) from exc

    receipt = PaytmSecurityMasterReceipt(
        file_name=file_name,
        source_url=source_url,
        retrieved_at=datetime.now(timezone.utc),
        http_status=status,
        content_type=content_type,
        byte_length=len(payload),
        payload_sha256=sha256(payload).hexdigest(),
        final_url=final_url,
        redirect_chain=tuple(redirect_handler.redirect_chain),
        content_length_header=content_length_header,
        csv_headers=csv_headers,
        csv_row_count=csv_row_count,
    )
    return PaytmSecurityMasterCapture(payload=payload, receipt=receipt)


def verify_paytm_security_master_capture(
    payload: bytes,
    receipt: PaytmSecurityMasterReceipt,
) -> str:
    """Verify source URL shape and exact bytes; does not grant independent approval."""
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Original non-empty Paytm Security Master bytes required")
    if not isinstance(receipt, PaytmSecurityMasterReceipt):
        raise ValueError("Typed Paytm Security Master receipt required")
    file_name = validate_paytm_file_name(receipt.file_name)
    expected_url = PAYTM_SECURITY_MASTER_BASE_URL + quote(file_name, safe="._-")
    expected_path = "/data/v1/scrips/" + quote(file_name, safe="._-")
    if receipt.source_url != expected_url:
        raise ValueError("Unexpected Paytm source URL")
    if not isinstance(receipt.final_url, str) or not receipt.final_url.strip():
        raise ValueError("Paytm final URL must be a non-empty string")
    source_final = urlparse(receipt.final_url)
    if (
        source_final.scheme != "https"
        or source_final.hostname != PAYTM_SECURITY_MASTER_HOST
        or source_final.port not in (None, 443)
        or source_final.username
        or source_final.password
        or source_final.path != expected_path
        or source_final.query
        or source_final.fragment
    ):
        raise ValueError("Unexpected Paytm final URL")
    if not isinstance(receipt.redirect_chain, tuple) or len(receipt.redirect_chain) > MAX_REDIRECTS:
        raise ValueError("Invalid Paytm redirect chain")
    if any(
        not isinstance(redirect_url, str) or not redirect_url.strip()
        for redirect_url in receipt.redirect_chain
    ):
        raise ValueError("Invalid Paytm redirect URL in receipt")
    if receipt.redirect_chain and receipt.final_url != receipt.redirect_chain[-1]:
        raise ValueError("Paytm final URL does not match redirect chain")
    if not receipt.redirect_chain and receipt.final_url != receipt.source_url:
        raise ValueError("Paytm URL changed without redirect evidence")
    for redirect_url in receipt.redirect_chain:
        parsed = urlparse(redirect_url)
        if (
            parsed.scheme != "https"
            or parsed.hostname != PAYTM_SECURITY_MASTER_HOST
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
            or parsed.path != expected_path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Untrusted Paytm redirect in receipt")
    if not isinstance(receipt.retrieved_at, datetime) or receipt.retrieved_at.tzinfo is None or receipt.retrieved_at.utcoffset() is None:
        raise ValueError("Aware Paytm retrieval timestamp required")
    if type(receipt.http_status) is not int or receipt.http_status != 200:
        raise ValueError("Paytm HTTP status must be 200")
    if type(receipt.byte_length) is not int or receipt.byte_length != len(payload):
        raise ValueError("Paytm payload length mismatch")
    if receipt.content_length_header is not None and (
        type(receipt.content_length_header) is not int
        or receipt.content_length_header != len(payload)
    ):
        raise ValueError("Paytm Content-Length mismatch")
    if not isinstance(receipt.content_type, str) or not receipt.content_type.strip():
        raise ValueError("Paytm Content-Type is required")
    media_type = receipt.content_type.split(";", 1)[0].strip().lower()
    if media_type in {"text/html", "application/xhtml+xml", "application/json", "application/problem+json"}:
        raise ValueError("Paytm Content-Type is not a CSV-compatible response")
    digest = sha256(payload).hexdigest()
    if not isinstance(receipt.payload_sha256, str) or not compare_digest(receipt.payload_sha256, digest):
        raise ValueError("Paytm payload SHA-256 mismatch")
    if type(receipt.csv_row_count) is not int or receipt.csv_row_count <= 0:
        raise ValueError("Paytm CSV row count must be a positive integer")
    headers, row_count = inspect_paytm_csv(payload)
    if headers != receipt.csv_headers or row_count != receipt.csv_row_count:
        raise ValueError("Paytm CSV structure does not match the receipt")
    return digest


def save_paytm_security_master_capture(
    output_dir: str | Path,
    capture: PaytmSecurityMasterCapture,
) -> tuple[Path, Path]:
    """Write raw bytes and a pending-review sidecar without overwriting.

    Temporary files are unique to this call. Finalization uses atomic hard-link
    creation, which fails if a destination already exists. On a partial
    finalization error, only this call's temporary files are removed; final
    paths are never unlinked because they may belong to another process.
    """
    if not isinstance(capture, PaytmSecurityMasterCapture):
        raise TypeError("Paytm Security Master capture required")
    verify_paytm_security_master_capture(capture.payload, capture.receipt)
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    file_name = validate_paytm_file_name(capture.receipt.file_name)
    payload_path = output_dir / file_name
    receipt_path = output_dir / (file_name + ".receipt.json")
    if payload_path.exists() or receipt_path.exists():
        raise FileExistsError("Refusing to overwrite an existing Paytm capture")

    document = {
        "schema": PAYTM_CAPTURE_SCHEMA,
        "source_kind": "PAYTM_NATIVE_SECURITY_MASTER",
        "approval_status": "PENDING_INDEPENDENT_REVIEW",
        "source_authentication": "TLS_TRANSPORT_OBSERVED_NOT_INDEPENDENTLY_APPROVED",
        "receipt": asdict(capture.receipt),
    }
    document["receipt"]["retrieved_at"] = capture.receipt.retrieved_at.isoformat()
    document["receipt"]["redirect_chain"] = list(capture.receipt.redirect_chain)
    document["receipt"]["csv_headers"] = list(capture.receipt.csv_headers)

    token = uuid4().hex
    payload_tmp = output_dir / f".{file_name}.{token}.payload.part"
    receipt_tmp = output_dir / f".{file_name}.{token}.receipt.part"
    try:
        with payload_tmp.open("xb") as stream:
            stream.write(capture.payload)
            stream.flush()
        with receipt_tmp.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()

        # os.link is atomic and never replaces an existing destination. Both
        # temporary files are in output_dir, so source and destination share
        # the same filesystem. Unsupported hard-link filesystems fail closed.
        os.link(payload_tmp, payload_path)
        os.link(receipt_tmp, receipt_path)
    except Exception:
        # Never remove final paths here: a concurrent process may own them.
        payload_tmp.unlink(missing_ok=True)
        receipt_tmp.unlink(missing_ok=True)
        raise

    payload_tmp.unlink(missing_ok=True)
    receipt_tmp.unlink(missing_ok=True)
    return payload_path, receipt_path


def load_paytm_security_master_capture(
    payload_path: str | Path,
    receipt_path: str | Path,
) -> PaytmSecurityMasterCapture:
    """Reload a saved Paytm capture and verify exact bytes/receipt consistency."""
    payload_path, receipt_path = Path(payload_path), Path(receipt_path)
    try:
        payload = payload_path.read_bytes()
        document = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaytmSecurityMasterCaptureError(
            "Unable to read Paytm payload and receipt sidecar"
        ) from exc
    if not isinstance(document, dict) or document.get("schema") != PAYTM_CAPTURE_SCHEMA:
        raise PaytmSecurityMasterCaptureError("Unsupported Paytm receipt sidecar schema")
    if document.get("source_kind") != "PAYTM_NATIVE_SECURITY_MASTER":
        raise PaytmSecurityMasterCaptureError("Paytm receipt source kind mismatch")
    if document.get("approval_status") != "PENDING_INDEPENDENT_REVIEW":
        raise PaytmSecurityMasterCaptureError("Paytm capture is not pending-review")
    if document.get("source_authentication") != "TLS_TRANSPORT_OBSERVED_NOT_INDEPENDENTLY_APPROVED":
        raise PaytmSecurityMasterCaptureError("Unexpected Paytm source authentication status")
    fields = document.get("receipt")
    if not isinstance(fields, dict):
        raise PaytmSecurityMasterCaptureError("Paytm receipt object is missing")
    fields = dict(fields)
    try:
        fields["retrieved_at"] = datetime.fromisoformat(fields["retrieved_at"])
        fields["redirect_chain"] = tuple(fields.get("redirect_chain", ()))
        fields["csv_headers"] = tuple(fields["csv_headers"])
        receipt = PaytmSecurityMasterReceipt(**fields)
    except (KeyError, TypeError, ValueError) as exc:
        raise PaytmSecurityMasterCaptureError("Invalid Paytm receipt fields") from exc
    if payload_path.name != receipt.file_name:
        raise PaytmSecurityMasterCaptureError("Paytm payload filename does not match receipt")
    try:
        verify_paytm_security_master_capture(payload, receipt)
    except ValueError as exc:
        raise PaytmSecurityMasterCaptureError(str(exc)) from exc
    return PaytmSecurityMasterCapture(payload=payload, receipt=receipt)
