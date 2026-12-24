import gzip
import json
import unittest
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from email.message import Message
from hashlib import sha256
from unittest.mock import patch

from strategy.uts.angel_master_receipt import verify_angel_master_receipt
from strategy.uts.nse_cm_source_receipt import verify_nse_cm_source_receipt
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master
from strategy.uts.cash_tick_decoder import decode_angel_nse_cash_tick_paise
from strategy.uts.source_acquisition import (
    ANGEL_ALLOWED_HOSTS,
    NSE_LISTED_EDITION,
    SourceAcquisitionError,
    _AllowlistedRedirectHandler,
    download_angel_master,
    download_nse_cm_mii_master,
    load_angel_capture,
    load_nse_cm_capture,
)


class FakeResponse:
    def __init__(self, payload, *, status=200, url="", headers=None):
        self.payload = payload
        self.offset = 0
        self.status = status
        self.url = url
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.payload) - self.offset
        start = self.offset
        self.offset += size
        return self.payload[start:self.offset]


class FakeOpener:
    def __init__(self, response):
        self.response = response

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        return self.response


def angel_payload():
    return json.dumps([{
        "token": "2885",
        "symbol": "RELIANCE-EQ",
        "name": "RELIANCE",
        "expiry": "",
        "strike": "-1.000000",
        "lotsize": "1",
        "instrumenttype": "",
        "exch_seg": "nse_cm",
        "tick_size": "10.000000",
    }]).encode("utf-8")


def nse_payload():
    text = (
        "FinInstrmId,TckrSymb,SctySrs,ISIN,NewBrdLotQty,BidIntrvl,TickSz,UpdDt,DelFlg,"
        "PrtdToTrad,SctyStsNrmlMkt,ElgbltyNrmlMkt\n"
        "2885,RELIANCE,EQ,INE002A01018,1,10,,1482517061,N,0,6,1\n"
    )
    return gzip.compress(text.encode("utf-8"))


class SourceAcquisitionTests(unittest.TestCase):
    def test_angel_capture_records_actual_http_headers_bytes_and_hash(self):
        payload = angel_payload()
        url = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
        response = FakeResponse(
            payload,
            url=url,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
                "Content-Disposition": 'attachment; filename="OpenAPIScripMaster.json"',
            },
        )
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(response)):
            captured = download_angel_master()
        self.assertEqual(captured.payload, payload)
        self.assertEqual(captured.receipt.http_status, 200)
        self.assertEqual(captured.receipt.byte_length, len(payload))
        self.assertEqual(captured.receipt.content_length_header, len(payload))
        self.assertEqual(captured.receipt.final_url, url)
        self.assertEqual(captured.receipt.redirect_chain, ())
        self.assertEqual(captured.receipt.payload_sha256, sha256(payload).hexdigest())
        self.assertEqual(
            verify_angel_master_receipt(
                payload, captured.receipt,
                approve=lambda receipt, digest: receipt.final_url == url and digest == sha256(payload).hexdigest(),
            ),
            sha256(payload).hexdigest(),
        )

        with tempfile.TemporaryDirectory() as directory:
            payload_path = Path(directory) / "OpenAPIScripMaster.json"
            receipt_path = Path(directory) / "OpenAPIScripMaster.json.receipt.json"
            payload_path.write_bytes(payload)
            receipt_path.write_text(json.dumps({
                "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
                "source_kind": "ANGEL_ONE_DAILY_INSTRUMENT_MASTER",
                "approval_status": "PENDING_INDEPENDENT_REVIEW",
                "receipt": asdict(captured.receipt),
            }, default=lambda value: value.isoformat() if isinstance(value, datetime) else None))
            loaded = load_angel_capture(payload_path, receipt_path)
            self.assertEqual(loaded.payload, payload)
            self.assertEqual(loaded.receipt, captured.receipt)
            payload_path.write_bytes(payload + b" ")
            with self.assertRaises(SourceAcquisitionError):
                load_angel_capture(payload_path, receipt_path)

    def test_official_lowercase_nse_cm_label_parses_to_inr_contract(self):
        payload = angel_payload()
        records = parse_angel_cash_master(
            payload,
            retrieved_at=datetime(2026, 12, 24, tzinfo=timezone.utc),
            decode_tick=decode_angel_nse_cash_tick_paise,
        )
        self.assertEqual(len(records), 1)
        token, contract = records[0]
        self.assertEqual(token, "2885")
        self.assertEqual(contract.symbol, "RELIANCE")
        self.assertEqual(contract.exchange_segment, "NSE")
        self.assertEqual(contract.tick_size, 0.10)

    def test_nse_capture_requires_named_edition_and_binds_archive_file(self):
        payload = nse_payload()
        filename = "NSE_CM_security_23122026.csv.gz"
        url = f"https://nsearchives.nseindia.com/content/cm/{filename}"
        response = FakeResponse(
            payload,
            url=url,
            headers={
                "Content-Type": "application/gzip",
                "Content-Length": str(len(payload)),
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(response)):
            captured = download_nse_cm_mii_master(url, report_edition=NSE_LISTED_EDITION)
        self.assertEqual(captured.payload, payload)
        self.assertEqual(captured.receipt.report_edition, NSE_LISTED_EDITION)
        self.assertEqual(captured.receipt.file_name, filename)
        self.assertEqual(captured.receipt.final_url, url)
        self.assertEqual(captured.receipt.content_length_header, len(payload))
        self.assertEqual(
            verify_nse_cm_source_receipt(
                payload, captured.receipt,
                approve=lambda receipt, digest: (
                    receipt.report_edition == NSE_LISTED_EDITION
                    and receipt.final_url == url
                    and digest == sha256(payload).hexdigest()
                ),
            ),
            sha256(payload).hexdigest(),
        )

        with tempfile.TemporaryDirectory() as directory:
            payload_path = Path(directory) / filename
            receipt_path = Path(directory) / (filename + ".receipt.json")
            payload_path.write_bytes(payload)
            receipt_path.write_text(json.dumps({
                "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
                "source_kind": "NSE_CM_MII_NSE_LISTED_SECURITIES",
                "approval_status": "PENDING_INDEPENDENT_REVIEW",
                "receipt": asdict(captured.receipt),
            }, default=lambda value: value.isoformat() if isinstance(value, datetime) else None))
            loaded = load_nse_cm_capture(payload_path, receipt_path)
            self.assertEqual(loaded.payload, payload)
            self.assertEqual(loaded.receipt, captured.receipt)
            document = json.loads(receipt_path.read_text(encoding="utf-8"))
            document["approval_status"] = "APPROVED"
            receipt_path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(SourceAcquisitionError):
                load_nse_cm_capture(payload_path, receipt_path)

    def test_combined_nse_edition_is_rejected_before_network_request(self):
        with patch("strategy.uts.source_acquisition.build_opener") as build:
            with self.assertRaises(ValueError):
                download_nse_cm_mii_master(
                    "https://nsearchives.nseindia.com/content/cm/NSE_CM_security_23122026.csv.gz",
                    report_edition="NSE Listed and BSE Exclusive securities",
                )
            build.assert_not_called()

    def test_html_and_truncated_content_length_are_rejected(self):
        payload = angel_payload()
        url = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
        html_response = FakeResponse(payload, url=url, headers={
            "Content-Type": "text/html", "Content-Length": str(len(payload)),
        })
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(html_response)):
            with self.assertRaises(SourceAcquisitionError):
                download_angel_master()

        short_length_response = FakeResponse(payload, url=url, headers={
            "Content-Type": "application/json", "Content-Length": str(len(payload) + 1),
        })
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(short_length_response)):
            with self.assertRaises(SourceAcquisitionError):
                download_angel_master()

    def test_redirect_handler_rejects_non_allowlisted_hosts(self):
        handler = _AllowlistedRedirectHandler(ANGEL_ALLOWED_HOSTS)
        with self.assertRaises(SourceAcquisitionError):
            handler.redirect_request(
                None, None, 302, "Found", {}, "https://example.com/OpenAPIScripMaster.json"
            )

    def test_bad_nse_path_and_non_gzip_body_are_rejected(self):
        with self.assertRaises(ValueError):
            download_nse_cm_mii_master(
                "https://nsearchives.nseindia.com/other/NSE_CM_security_23122026.csv.gz",
                report_edition=NSE_LISTED_EDITION,
            )
        filename = "NSE_CM_security_23122026.csv.gz"
        url = f"https://nsearchives.nseindia.com/content/cm/{filename}"
        wrong_final_response = FakeResponse(
            nse_payload(),
            url=f"https://nsearchives.nseindia.com/content/cm/OTHER_{filename}",
            headers={"Content-Type": "application/gzip"},
        )
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(wrong_final_response)):
            with self.assertRaises(SourceAcquisitionError):
                download_nse_cm_mii_master(url, report_edition=NSE_LISTED_EDITION)

        filename = "NSE_CM_security_23122026.csv.gz"
        url = f"https://nsearchives.nseindia.com/content/cm/{filename}"
        response = FakeResponse(
            b"not-gzip",
            url=url,
            headers={"Content-Type": "application/gzip", "Content-Length": "8"},
        )
        with patch("strategy.uts.source_acquisition.build_opener", return_value=FakeOpener(response)):
            with self.assertRaises(SourceAcquisitionError):
                download_nse_cm_mii_master(url, report_edition=NSE_LISTED_EDITION)


if __name__ == "__main__":
    unittest.main()
