#!/usr/bin/env python3
"""Build a manual NSE row-evidence candidate when Chrome HAR capture is unavailable.

This path binds the captured NSE payload to its receipt, the selected report-row
HTML to the receipt URL, and a screenshot digest. It does NOT bind the browser
download request/response to the row and never approves a source or catalogue.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

from strategy.uts.nse_cm_source_receipt import NSE_REPORTS_PAGE
from strategy.uts.source_acquisition import load_nse_cm_capture

EXPECTED_ROW_LABEL = "CM - MII - Security File (.gz) (NSE Listed securities)"
EXPECTED_EDITION = "NSE Listed securities"
FILENAME_RE = re.compile(r"NSE_CM_security_(\d{2})(\d{2})(\d{4})\.csv\.gz")


class _RowParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.current_row = None
        self.invalid_structure = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            if self.current_row is not None:
                self.invalid_structure = True
            else:
                self.current_row = {"text": [], "hrefs": []}
            return
        if self.current_row is not None and tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.current_row["hrefs"].append(href)

    def handle_endtag(self, tag):
        if tag.lower() == "tr":
            if self.current_row is None:
                self.invalid_structure = True
            else:
                self.rows.append(self.current_row)
                self.current_row = None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() == "tr":
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.current_row is not None and data.strip():
            self.current_row["text"].append(data.strip())



class _CardParser(HTMLParser):
    """Parse exactly one NSE reportsDownload div, never a whole page."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.text = []
        self.root = None
        self.invalid = False
        self.closed = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if not self.stack:
            if self.root is not None or self.closed or tag != "div":
                self.invalid = True
                return
            self.root = dict(attrs)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if not self.stack or self.stack[-1] != tag:
            self.invalid = True
            return
        self.stack.pop()
        if not self.stack:
            self.closed = True

    def handle_startendtag(self, tag, attrs):
        if not self.stack:
            self.invalid = True

    def handle_data(self, data):
        if data.strip():
            if not self.stack:
                self.invalid = True
            else:
                self.text.append(data.strip())

    def selected_card(self):
        if self.invalid or self.stack or not self.closed or self.root is None:
            raise ValueError("DOM snapshot must contain exactly one complete report card")
        if "reportsDownload" not in self.root.get("class", "").split():
            raise ValueError("DOM card is not an NSE reportsDownload card")
        return " ".join(self.text), self.root.get("data-link", "")


def _validate_dom_snapshot(row_html, filename, source_url):
    card = _CardParser()
    card.feed(row_html)
    if card.root is not None:
        row_text, card_url = card.selected_card()
        if EXPECTED_ROW_LABEL not in row_text:
            raise ValueError("DOM card does not contain the exact NSE Listed securities report label")
        if filename not in row_text:
            raise ValueError("DOM card does not contain the exact dated NSE archive filename")
        if card_url != source_url:
            raise ValueError("Selected NSE report-card data-link does not equal the capture receipt URL")
        return
    parser = _RowParser()
    parser.feed(row_html)
    if parser.invalid_structure or parser.current_row is not None or len(parser.rows) != 1:
        raise ValueError("DOM row snapshot must contain exactly one complete table row")
    selected_row = parser.rows[0]
    row_text = " ".join(selected_row["text"])
    if EXPECTED_ROW_LABEL not in row_text:
        raise ValueError("DOM row snapshot does not contain the exact NSE Listed securities report label")
    if filename not in row_text:
        raise ValueError("DOM row snapshot does not contain the exact dated NSE archive filename")
    if source_url not in selected_row["hrefs"]:
        raise ValueError("Selected NSE report-row anchor href does not equal the capture receipt URL")


def _parse_report_date(filename):
    match = FILENAME_RE.fullmatch(filename or "")
    if not match:
        raise ValueError("Unexpected NSE MII dated filename")
    day, month, year = map(int, match.groups())
    try:
        return datetime(year, month, day, tzinfo=timezone.utc).date().isoformat()
    except ValueError as exc:
        raise ValueError("NSE MII filename contains an invalid date") from exc


def _screenshot_type(payload):
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Screenshot must be a PNG, JPEG, or WebP image")


def build_manual_nse_row_evidence(
    *, nse_file, nse_receipt, row_html_file, screenshot_file, now_dt,
    max_receipt_age_seconds=86400,
):
    """Create a review candidate without claiming HAR/request-response binding."""
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware current timestamp required")
    if type(max_receipt_age_seconds) is not int or not 1 <= max_receipt_age_seconds <= 604800:
        raise ValueError("max_receipt_age_seconds must be between 1 and 604800")

    capture = load_nse_cm_capture(nse_file, nse_receipt)
    receipt = capture.receipt
    if receipt.report_page_url != NSE_REPORTS_PAGE:
        raise ValueError("NSE receipt has unexpected canonical report-page URL")
    if receipt.report_edition != EXPECTED_EDITION:
        raise ValueError("NSE receipt does not claim the exact NSE-listed-only edition")
    if receipt.http_status != 200:
        raise ValueError("NSE capture receipt HTTP status must be 200")
    source_url = receipt.source_url
    final_url = receipt.final_url or source_url
    if final_url != source_url or receipt.redirect_chain:
        raise ValueError("Manual evidence path requires a direct, non-redirected NSE archive URL")
    source = urlparse(source_url)
    if source.scheme != "https" or source.hostname != "nsearchives.nseindia.com":
        raise ValueError("NSE receipt URL is outside the approved archive host")

    retrieved_at = receipt.retrieved_at.astimezone(timezone.utc)
    now_utc = now_dt.astimezone(timezone.utc)
    age_seconds = (now_utc - retrieved_at).total_seconds()
    if age_seconds < 0:
        raise ValueError("NSE receipt retrieval timestamp is in the future")
    if age_seconds > max_receipt_age_seconds:
        raise ValueError("NSE receipt is older than the manual evidence freshness limit")

    report_date = _parse_report_date(receipt.file_name)
    row_html = Path(row_html_file).read_text(encoding="utf-8")
    _validate_dom_snapshot(row_html, receipt.file_name, source_url)

    row_html_sha = sha256(row_html.encode("utf-8")).hexdigest()
    screenshot_bytes = Path(screenshot_file).read_bytes()
    if not screenshot_bytes:
        raise ValueError("Non-empty screenshot evidence required")
    screenshot_mime = _screenshot_type(screenshot_bytes)
    screenshot_sha = sha256(screenshot_bytes).hexdigest()

    return {
        "schema": "RAHUUL_RADAR_UTS_NSE_MANUAL_ROW_EVIDENCE_V1",
        "evidence_mode": "MANUAL_ROW_SNAPSHOT_NO_HAR",
        "evidence_status": "MANUAL_ROW_CAPTURE_CORROBORATION_READY_FOR_REVIEW",
        "created_at": now_utc.isoformat(),
        "nse_report_page_url": NSE_REPORTS_PAGE,
        "selected_report_label": EXPECTED_ROW_LABEL,
        "selected_report_edition": EXPECTED_EDITION,
        "report_date": report_date,
        "archive_url": source_url,
        "nse_capture_file_name": receipt.file_name,
        "nse_capture_retrieved_at": retrieved_at.isoformat(),
        "nse_capture_http_status": receipt.http_status,
        "nse_capture_sha256": receipt.payload_sha256,
        "nse_receipt_sha256": sha256(Path(nse_receipt).read_bytes()).hexdigest(),
        "nse_capture_byte_length": receipt.byte_length,
        "dom_row_html_sha256": row_html_sha,
        "screenshot_sha256": screenshot_sha,
        "screenshot_mime_type": screenshot_mime,
        "har_available": False,
        "har_sha256": None,
        "row_to_request_binding_verified": False,
        "request_to_response_binding_verified": False,
        "manual_visual_review_required": True,
        "manual_visual_review_confirmed": False,
        "independent_source_approval": False,
        "nse_edition_independently_approved": False,
        "production_catalog_approved": False,
        "live_order_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nse-file", type=Path, required=True)
    parser.add_argument("--nse-receipt", type=Path, required=True)
    parser.add_argument("--row-html", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-receipt-age-seconds", type=int, default=86400)
    args = parser.parse_args(argv)
    try:
        result = build_manual_nse_row_evidence(
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            row_html_file=args.row_html,
            screenshot_file=args.screenshot,
            now_dt=datetime.now(timezone.utc),
            max_receipt_age_seconds=args.max_receipt_age_seconds,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
        print(f"MANUAL_NSE_ROW_EVIDENCE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
