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
    dt = receipt.retrieved_at
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Aware receipt timestamp required")
    if type(receipt.http_status) is not int or receipt.http_status != 200:
        raise ValueError("Unexpected HTTP status")
    if not isinstance(receipt.content_type, str) or not receipt.content_type.strip():
        raise ValueError("Missing content type")
    if type(receipt.byte_length) is not int or receipt.byte_length != len(payload):
        raise ValueError("Payload length mismatch")
    digest = sha256(payload).hexdigest()
    if not isinstance(receipt.payload_sha256, str) or not compare_digest(receipt.payload_sha256, digest):
        raise ValueError("Payload digest mismatch")
    if not callable(approve) or approve(receipt, digest) is not True:
        raise ValueError("Independent receipt approval required")
    return digest
