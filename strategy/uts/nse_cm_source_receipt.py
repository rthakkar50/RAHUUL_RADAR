"""NSE CM MII upload evidence and verified-source receipt gate.

A filename and SHA-256 identify bytes; neither establishes where they came
from. Production-grade use requires an independently approved HTTP receipt.
"""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from urllib.parse import urlparse
import re

NSE_REPORTS_PAGE = "https://www.nseindia.com/all-reports"
NSE_ARCHIVE_HOSTS = frozenset({"nsearchives.nseindia.com", "www.nseindia.com"})


@dataclass(frozen=True)
class UserUploadManifest:
    file_name: str
    byte_length: int
    payload_sha256: str
    origin_status: str = "UNVERIFIED_USER_UPLOAD"
    source_url: str = ""
    source_retrieved_at: datetime | None = None
    http_status: int | None = None
    content_type: str = ""


@dataclass(frozen=True)
class NSECMSourceReceipt:
    source_url: str
    report_page_url: str
    report_edition: str
    file_name: str
    retrieved_at: datetime
    http_status: int
    content_type: str
    byte_length: int
    payload_sha256: str
    final_url: str = ""
    redirect_chain: tuple = ()
    content_length_header: int | None = None
    content_disposition: str = ""


def make_user_upload_manifest(payload, file_name):
    """Record file identity without inventing retrieval or origin metadata."""
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Original non-empty payload bytes required")
    if not isinstance(file_name, str) or not file_name.strip() or "/" in file_name or "\\" in file_name:
        raise ValueError("Simple source filename required")
    return UserUploadManifest(
        file_name=file_name,
        byte_length=len(payload),
        payload_sha256=sha256(payload).hexdigest(),
    )


def verify_user_upload_manifest(payload, manifest):
    if not isinstance(payload, bytes) or not payload or not isinstance(manifest, UserUploadManifest):
        raise ValueError("Payload and upload manifest required")
    digest = sha256(payload).hexdigest()
    if manifest.origin_status != "UNVERIFIED_USER_UPLOAD":
        raise ValueError("Unexpected user-upload evidence status")
    if manifest.source_url or manifest.source_retrieved_at is not None or manifest.http_status is not None:
        raise ValueError("User upload cannot claim unobserved network provenance")
    if manifest.byte_length != len(payload) or not compare_digest(manifest.payload_sha256, digest):
        raise ValueError("Uploaded payload integrity mismatch")
    return digest


def verify_nse_cm_source_receipt(payload, receipt, *, approve):
    """Verify exact NSE MII bytes and require independent source approval.

    The callback must independently verify the captured HTTP/source evidence
    and edition selection. It must return exactly True.
    """
    if not isinstance(payload, bytes) or not payload or not payload.startswith(b"\x1f\x8b"):
        raise ValueError("Original non-empty NSE gzip bytes required")
    if not isinstance(receipt, NSECMSourceReceipt):
        raise ValueError("NSE source receipt required")
    if receipt.report_page_url != NSE_REPORTS_PAGE:
        raise ValueError("Unexpected NSE report page")
    if receipt.report_edition != "NSE Listed securities":
        raise ValueError("NSE Listed securities edition approval required")
    if not re.fullmatch(r"NSE_CM_security_\d{8}\.csv\.gz", receipt.file_name):
        raise ValueError("Unexpected NSE MII filename")
    parsed = urlparse(receipt.source_url)
    expected_path = "/content/cm/" + receipt.file_name
    if parsed.scheme != "https" or parsed.hostname not in NSE_ARCHIVE_HOSTS or parsed.path != expected_path:
        raise ValueError("Unverified NSE archive URL")
    final_url = receipt.final_url or receipt.source_url
    parsed_final = urlparse(final_url)
    if parsed_final.scheme != "https" or parsed_final.hostname not in NSE_ARCHIVE_HOSTS or parsed_final.path != expected_path:
        raise ValueError("Unverified NSE final URL")
    if not isinstance(receipt.redirect_chain, tuple) or len(receipt.redirect_chain) > 3:
        raise ValueError("Invalid NSE redirect chain")
    if receipt.redirect_chain and receipt.final_url != receipt.redirect_chain[-1]:
        raise ValueError("NSE final URL does not match redirect chain")
    if not receipt.redirect_chain and receipt.final_url and receipt.final_url != receipt.source_url:
        raise ValueError("Unexpected NSE URL change without redirect evidence")
    for redirect_url in receipt.redirect_chain:
        parsed_redirect = urlparse(redirect_url)
        if (parsed_redirect.scheme != "https" or parsed_redirect.hostname not in NSE_ARCHIVE_HOSTS
                or parsed_redirect.path != expected_path):
            raise ValueError("Untrusted NSE redirect")
    if receipt.content_length_header is not None and (
        type(receipt.content_length_header) is not int
        or receipt.content_length_header != len(payload)
    ):
        raise ValueError("NSE Content-Length header mismatch")
    if not isinstance(receipt.retrieved_at, datetime) or receipt.retrieved_at.tzinfo is None or receipt.retrieved_at.utcoffset() is None:
        raise ValueError("Aware NSE retrieval timestamp required")
    if type(receipt.http_status) is not int or receipt.http_status != 200:
        raise ValueError("NSE download HTTP status must be 200")
    if not isinstance(receipt.content_type, str) or not receipt.content_type.strip():
        raise ValueError("NSE response Content-Type required")
    if receipt.content_type.split(";", 1)[0].strip().lower() in {"text/html", "application/xhtml+xml"}:
        raise ValueError("NSE source response cannot be HTML")
    if receipt.content_disposition:
        from email.message import Message
        disposition = Message()
        disposition["content-disposition"] = receipt.content_disposition
        disposition_name = disposition.get_filename()
        if disposition_name and disposition_name != receipt.file_name:
            raise ValueError("NSE Content-Disposition filename mismatch")
    if type(receipt.byte_length) is not int or receipt.byte_length != len(payload):
        raise ValueError("NSE payload length mismatch")
    digest = sha256(payload).hexdigest()
    if not isinstance(receipt.payload_sha256, str) or not compare_digest(receipt.payload_sha256, digest):
        raise ValueError("NSE payload digest mismatch")
    if not callable(approve) or approve(receipt, digest) is not True:
        raise ValueError("Independent NSE source approval required")
    return digest


def acquire_nse_cm_mii_offline(payload, receipt, *, approve_receipt):
    """Verify the captured source receipt, then parse those exact bytes as raw values."""
    digest = verify_nse_cm_source_receipt(payload, receipt, approve=approve_receipt)
    from strategy.uts.angel_exchange_reconciliation import ExchangeReferenceBatch
    from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
    from strategy.uts.cash_tick_decoder import decode_nse_mii_bid_interval_paise

    records = parse_nse_cm_mii_master(
        payload, retrieved_at=receipt.retrieved_at,
        decode_tick=decode_nse_mii_bid_interval_paise,
    )
    batch = ExchangeReferenceBatch(
        source_id="NSE_CM_MII_NSE_LISTED_RAW",
        retrieved_at=receipt.retrieved_at,
        raw_payload=payload,
        records=records,
        source_receipt=receipt,
    )
    return digest, batch
