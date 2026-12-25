#!/usr/bin/env python3
"""Bind an NSE report-row DOM snapshot and Chrome HAR response to captured bytes.

This creates evidence for independent review only. It never approves a source,
an edition, a production catalogue, or live orders.
"""
import argparse
import base64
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
ALLOWED_MIME_TYPES = {
    "application/gzip", "application/x-gzip", "application/octet-stream",
}


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


def _aware_datetime(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} timestamp required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid {label} timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _header(headers, wanted):
    for entry in headers or []:
        if str(entry.get("name", "")).strip().lower() == wanted.lower():
            return str(entry.get("value", "")).strip()
    return ""


def _parse_report_date(filename):
    match = FILENAME_RE.fullmatch(filename or "")
    if not match:
        raise ValueError("Unexpected NSE MII dated filename")
    day, month, year = map(int, match.groups())
    try:
        return datetime(year, month, day, tzinfo=timezone.utc).date().isoformat()
    except ValueError as exc:
        raise ValueError("NSE MII filename contains an invalid date") from exc


def build_nse_row_evidence(
    *, nse_file, nse_receipt, har_file, row_html_file, screenshot_file,
    now_dt, max_request_age_seconds=3600,
):
    """Validate row href + HAR response body against the exact NSE capture."""
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware current timestamp required")
    if type(max_request_age_seconds) is not int or not 1 <= max_request_age_seconds <= 86400:
        raise ValueError("max_request_age_seconds must be between 1 and 86400")

    capture = load_nse_cm_capture(nse_file, nse_receipt)
    receipt = capture.receipt
    if receipt.report_page_url != NSE_REPORTS_PAGE:
        raise ValueError("NSE receipt has unexpected canonical report-page URL")
    if receipt.report_edition != EXPECTED_EDITION:
        raise ValueError("NSE receipt does not claim the exact NSE-listed-only edition")
    source_url = receipt.source_url
    final_url = receipt.final_url or source_url
    if final_url != source_url:
        raise ValueError("Row-evidence validator currently requires a direct, non-redirected archive URL")

    report_date = _parse_report_date(receipt.file_name)
    row_html = Path(row_html_file).read_text(encoding="utf-8")
    anchors = _AnchorParser()
    anchors.feed(row_html)
    text_parser = _TextParser()
    text_parser.feed(row_html)
    row_text = " ".join(text_parser.parts)

    if EXPECTED_ROW_LABEL not in row_text:
        raise ValueError("DOM row snapshot does not contain the exact NSE Listed securities report label")
    if receipt.file_name not in row_text:
        raise ValueError("DOM row snapshot does not contain the exact dated NSE archive filename")
    if source_url not in anchors.hrefs:
        raise ValueError("Selected NSE report-row anchor href does not equal the captured archive URL")

    row_html_bytes = row_html.encode("utf-8")
    row_html_sha = sha256(row_html_bytes).hexdigest()
    screenshot_bytes = Path(screenshot_file).read_bytes()
    if not screenshot_bytes:
        raise ValueError("Non-empty screenshot evidence required")
    screenshot_sha = sha256(screenshot_bytes).hexdigest()

    har_bytes = Path(har_file).read_bytes()
    har_sha = sha256(har_bytes).hexdigest()
    try:
        har = json.loads(har_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Chrome HAR is not valid JSON") from exc
    if not isinstance(har, dict) or not isinstance(har.get("log"), dict):
        raise ValueError("HAR log object required")
    entries = har["log"].get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("HAR log entries required")

    now_utc = now_dt.astimezone(timezone.utc)
    retrieved_at = receipt.retrieved_at.astimezone(timezone.utc)
    matches = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        if request.get("method") != "GET" or request.get("url") != source_url:
            continue
        if response.get("status") != 200:
            continue

        started = _aware_datetime(entry.get("startedDateTime"), "HAR request")
        delta = abs((started - retrieved_at).total_seconds())
        if delta > max_request_age_seconds or started > now_utc:
            continue

        referer = _header(request.get("headers"), "referer")
        referrer_url = urlparse(referer)
        canonical_url = urlparse(NSE_REPORTS_PAGE)
        if (referrer_url.scheme != "https" or referrer_url.hostname != canonical_url.hostname
                or referrer_url.path.rstrip("/") != canonical_url.path):
            continue

        response_headers = response.get("headers") or []
        content = response.get("content") or {}
        mime = str(content.get("mimeType") or _header(response_headers, "content-type"))
        media_type = mime.split(";", 1)[0].strip().lower()
        if media_type not in ALLOWED_MIME_TYPES:
            continue

        encoding = str(content.get("encoding") or "").strip().lower()
        body_text = content.get("text")
        if encoding != "base64" or not isinstance(body_text, str) or not body_text:
            continue
        try:
            response_body = base64.b64decode(body_text, validate=True)
        except (ValueError, base64.binascii.Error):
            continue

        response_sha = sha256(response_body).hexdigest()
        if response_sha != receipt.payload_sha256 or response_body != capture.payload:
            continue
        if len(response_body) != receipt.byte_length:
            continue

        content_length = _header(response_headers, "content-length")
        if content_length:
            try:
                if int(content_length) != len(response_body):
                    continue
            except ValueError:
                continue
        reported_size = content.get("size")
        if type(reported_size) is int and reported_size >= 0 and reported_size != len(response_body):
            continue

        matches.append({
            "started_at": started.isoformat(),
            "request_url": request["url"],
            "request_method": request["method"],
            "request_referer": referer,
            "http_status": response["status"],
            "content_type": mime,
            "content_length_header": int(content_length) if content_length else None,
            "response_byte_length": len(response_body),
            "response_sha256": response_sha,
        })

    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one HAR request matching row URL and exact captured bytes; found {len(matches)}"
        )

    return {
        "schema": "RAHUUL_RADAR_UTS_NSE_ROW_EVIDENCE_V1",
        "evidence_status": "ROW_LINK_HAR_RESPONSE_AND_CAPTURE_BYTES_BOUND",
        "created_at": now_utc.isoformat(),
        "nse_report_page_url": NSE_REPORTS_PAGE,
        "selected_report_label": EXPECTED_ROW_LABEL,
        "selected_report_edition": EXPECTED_EDITION,
        "report_date": report_date,
        "archive_url": source_url,
        "nse_capture_sha256": receipt.payload_sha256,
        "nse_capture_byte_length": receipt.byte_length,
        "dom_row_html_sha256": row_html_sha,
        "screenshot_sha256": screenshot_sha,
        "har_sha256": har_sha,
        "matched_har_request": matches[0],
        "independent_reviewer_visual_confirmation": False,
        "independent_source_approval": False,
        "nse_edition_independently_approved": False,
        "production_catalog_approved": False,
        "live_order_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nse-file", type=Path, required=True)
    parser.add_argument("--nse-receipt", type=Path, required=True)
    parser.add_argument("--har", type=Path, required=True, help="Chrome 'Save all as HAR with content' export")
    parser.add_argument("--row-html", type=Path, required=True, help="OuterHTML snapshot of the exact NSE report row")
    parser.add_argument("--screenshot", type=Path, required=True, help="Screenshot showing the selected report row/date")
    parser.add_argument("--out", type=Path, required=True, help="New JSON evidence output; existing file is never overwritten")
    parser.add_argument("--max-request-age-seconds", type=int, default=3600)
    args = parser.parse_args(argv)
    try:
        result = build_nse_row_evidence(
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            har_file=args.har,
            row_html_file=args.row_html,
            screenshot_file=args.screenshot,
            now_dt=datetime.now(timezone.utc),
            max_request_age_seconds=args.max_request_age_seconds,
        )
        out = args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
        print(f"NSE_ROW_EVIDENCE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
