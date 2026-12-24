"""Offline provenance envelope; not upstream authentication or an HTTP client."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest

ANGEL_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"


@dataclass(frozen=True)
class AngelMasterReceipt:
    source_url: str
    retrieved_at: datetime
    http_status: int
    content_type: str
    byte_length: int
    payload_sha256: str
    final_url: str = ""
    redirect_chain: tuple = ()
    content_length_header: int | None = None
    content_disposition: str = ""


def verify_angel_master_receipt(payload, receipt, *, approve):
    """Check exact bytes and require independent deployment-controlled approval.

    A matching digest proves integrity relative to the receipt, not broker identity.
    Approval must verify independently trusted evidence and must return exactly True.
    """
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Original non-empty payload bytes required")
    if not isinstance(receipt, AngelMasterReceipt):
        raise ValueError("Invalid receipt")
    if receipt.source_url != ANGEL_MASTER_URL:
        raise ValueError("Unexpected source URL")
    from urllib.parse import urlparse
    allowed_hosts = {"margincalculator.angelone.in", "margincalculator.angelbroking.com"}
    final_url = receipt.final_url or receipt.source_url
    parsed_final = urlparse(final_url)
    if (parsed_final.scheme != "https" or parsed_final.hostname not in allowed_hosts
            or parsed_final.path != "/OpenAPI_File/files/OpenAPIScripMaster.json"):
        raise ValueError("Unexpected Angel final URL")
    if not isinstance(receipt.redirect_chain, tuple) or len(receipt.redirect_chain) > 3:
        raise ValueError("Invalid Angel redirect chain")
    if receipt.redirect_chain and receipt.final_url != receipt.redirect_chain[-1]:
        raise ValueError("Angel final URL does not match redirect chain")
    if not receipt.redirect_chain and receipt.final_url and receipt.final_url != receipt.source_url:
        raise ValueError("Unexpected Angel URL change without redirect evidence")
    for redirect_url in receipt.redirect_chain:
        parsed_redirect = urlparse(redirect_url)
        if (parsed_redirect.scheme != "https" or parsed_redirect.hostname not in allowed_hosts
                or parsed_redirect.path != "/OpenAPI_File/files/OpenAPIScripMaster.json"):
            raise ValueError("Untrusted Angel redirect")
    if receipt.content_length_header is not None and (
        type(receipt.content_length_header) is not int
        or receipt.content_length_header != len(payload)
    ):
        raise ValueError("Angel Content-Length header mismatch")
    dt = receipt.retrieved_at
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Aware receipt timestamp required")
    if type(receipt.http_status) is not int or receipt.http_status != 200:
        raise ValueError("Unexpected HTTP status")
    if not isinstance(receipt.content_type, str) or not receipt.content_type.strip():
        raise ValueError("Missing content type")
    if receipt.content_type.split(";", 1)[0].strip().lower() in {"text/html", "application/xhtml+xml"}:
        raise ValueError("Angel source response cannot be HTML")
    if receipt.content_disposition:
        from email.message import Message
        disposition = Message()
        disposition["content-disposition"] = receipt.content_disposition
        disposition_name = disposition.get_filename()
        if disposition_name and disposition_name != "OpenAPIScripMaster.json":
            raise ValueError("Angel Content-Disposition filename mismatch")
    if type(receipt.byte_length) is not int or receipt.byte_length != len(payload):
        raise ValueError("Payload length mismatch")
    digest = sha256(payload).hexdigest()
    if not isinstance(receipt.payload_sha256, str) or not compare_digest(receipt.payload_sha256, digest):
        raise ValueError("Payload digest mismatch")
    if not callable(approve) or approve(receipt, digest) is not True:
        raise ValueError("Independent receipt approval required")
    return digest
