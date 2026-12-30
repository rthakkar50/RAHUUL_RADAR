import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from email.message import Message
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from strategy.uts.paytm_security_master_capture import (
    PAYTM_CAPTURE_SCHEMA,
    PAYTM_SECURITY_MASTER_BASE_URL,
    PaytmSecurityMasterCaptureError,
    PaytmSecurityMasterReceipt,
    _PaytmRedirectHandler,
    capture_paytm_security_master,
    inspect_paytm_csv,
    preview_paytm_csv,
    load_paytm_security_master_capture,
    save_paytm_security_master_capture,
    verify_paytm_security_master_capture,
)


FILE_NAME = "documented_test_master.csv"
SOURCE_URL = PAYTM_SECURITY_MASTER_BASE_URL + FILE_NAME
CSV_BYTES = (
    b"exchange,segment,symbol,security_id\n"
    b"NSE,E,RELIANCE,12345\n"
    b"NSE,E,TCS,12346\n"
)


class FakeResponse:
    def __init__(self, payload, *, status=200, url=SOURCE_URL, headers=None):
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


def fake_response(payload=CSV_BYTES, *, status=200, url=SOURCE_URL, content_type="text/csv"):
    return FakeResponse(
        payload,
        status=status,
        url=url,
        headers={
            "Content-Type": content_type,
            "Content-Length": str(len(payload)),
        },
    )


class PaytmCsvStructureTests(unittest.TestCase):
    def test_inspects_generic_csv_without_assuming_field_semantics(self):
        headers, row_count = inspect_paytm_csv(CSV_BYTES)
        self.assertEqual(headers, ("exchange", "segment", "symbol", "security_id"))
        self.assertEqual(row_count, 2)

    def test_preview_preserves_original_header_names_and_raw_cell_strings(self):
        payload = b"security_id,exchange,symbol\n00123,NSE,RELIANCE\n00456,BSE,SBIN\n"
        preview = preview_paytm_csv(payload, limit=1)
        self.assertEqual(
            preview,
            ({"security_id": "00123", "exchange": "NSE", "symbol": "RELIANCE"},),
        )
        self.assertEqual(preview_paytm_csv(payload, limit=0), ())

    def test_preview_limit_is_bounded(self):
        for value in (-1, 21, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                preview_paytm_csv(CSV_BYTES, limit=value)

    def test_rejects_invalid_csv_shapes(self):
        invalid_payloads = [
            b"",
            b"<html><body>login</body></html>",
            b"one_column\nvalue\n",
            b"a,b\n1\n",
            b"a,A\n1,2\n",
            b"a,b\n",
            b"a,b\n1,2\x00\n",
            b"a,b\n\xff,2\n",
            b'a,b\n"unterminated,2\n',
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                inspect_paytm_csv(payload)


class PaytmSecurityMasterCaptureTests(unittest.TestCase):
    def test_captures_raw_bytes_exact_http_metadata_and_sdk_headers(self):
        response = fake_response()
        opener = FakeOpener(response)
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=opener,
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        self.assertEqual(captured.payload, CSV_BYTES)
        self.assertEqual(captured.receipt.file_name, FILE_NAME)
        self.assertEqual(captured.receipt.source_url, SOURCE_URL)
        self.assertEqual(captured.receipt.final_url, SOURCE_URL)
        self.assertEqual(captured.receipt.http_status, 200)
        self.assertEqual(captured.receipt.content_type, "text/csv")
        self.assertEqual(captured.receipt.byte_length, len(CSV_BYTES))
        self.assertEqual(captured.receipt.content_length_header, len(CSV_BYTES))
        self.assertEqual(captured.receipt.payload_sha256, sha256(CSV_BYTES).hexdigest())
        self.assertEqual(captured.receipt.csv_headers, ("exchange", "segment", "symbol", "security_id"))
        self.assertEqual(captured.receipt.csv_row_count, 2)
        self.assertEqual(captured.receipt.redirect_chain, ())
        self.assertIsNotNone(captured.receipt.retrieved_at.tzinfo)

        self.assertEqual(opener.request.full_url, SOURCE_URL)
        self.assertEqual(opener.request.get_method(), "GET")
        self.assertEqual(opener.request.get_header("Content-type"), "application/json")
        self.assertEqual(opener.request.get_header("Openapi-client-src"), "sdk")
        self.assertIsNone(opener.request.get_header("X-jwt-token"))
        self.assertEqual(opener.timeout, 30.0)

    def test_supported_filename_is_required_and_validated_before_network(self):
        invalid_names = ["", "../master.csv", "/master.csv", "master/file.csv", "master?x=1", "a b.csv", "..", "x" * 129]
        with patch("strategy.uts.paytm_security_master_capture.build_opener") as build:
            for name in invalid_names:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    capture_paytm_security_master(name)
            build.assert_not_called()

    def test_rejects_non_200_status(self):
        response = fake_response(status=206)
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                capture_paytm_security_master(FILE_NAME)

    def test_rejects_html_json_and_empty_content_types(self):
        for content_type in ("text/html", "application/xhtml+xml", "application/json", ""):
            response = fake_response(content_type=content_type)
            with self.subTest(content_type=content_type), patch(
                "strategy.uts.paytm_security_master_capture.build_opener",
                return_value=FakeOpener(response),
            ), self.assertRaises(PaytmSecurityMasterCaptureError):
                capture_paytm_security_master(FILE_NAME)

    def test_rejects_content_length_mismatch(self):
        response = fake_response()
        response.headers.replace_header("Content-Length", str(len(CSV_BYTES) + 1))
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                capture_paytm_security_master(FILE_NAME)

    def test_rejects_duplicate_content_length_headers(self):
        response = fake_response()
        response.headers.add_header("Content-Length", str(len(CSV_BYTES)))
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                capture_paytm_security_master(FILE_NAME)

    def test_rejects_unexpected_final_url(self):
        response = fake_response(url="https://example.com/data/v1/scrips/" + FILE_NAME)
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                capture_paytm_security_master(FILE_NAME)

    def test_redirect_handler_rejects_host_or_path_change(self):
        handler = _PaytmRedirectHandler("/data/v1/scrips/" + FILE_NAME)
        for url in (
            "http://developer.paytmmoney.com/data/v1/scrips/" + FILE_NAME,
            "https://example.com/data/v1/scrips/" + FILE_NAME,
            "https://developer.paytmmoney.com/data/v1/scrips/other.csv",
            SOURCE_URL + "?other=1",
        ):
            with self.subTest(url=url), self.assertRaises(PaytmSecurityMasterCaptureError):
                handler.redirect_request(None, None, 302, "Found", {}, url)

    def test_verifies_exact_bytes_but_does_not_mark_independently_approved(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)
        digest = verify_paytm_security_master_capture(captured.payload, captured.receipt)
        self.assertEqual(digest, sha256(CSV_BYTES).hexdigest())
        self.assertNotIn("approval", captured.receipt.__dataclass_fields__)

        with self.assertRaises(ValueError):
            verify_paytm_security_master_capture(CSV_BYTES + b"x", captured.receipt)

        bad_receipt = PaytmSecurityMasterReceipt(
            **{
                **captured.receipt.__dict__,
                "retrieved_at": datetime(2026, 12, 26),
            }
        )
        with self.assertRaises(ValueError):
            verify_paytm_security_master_capture(CSV_BYTES, bad_receipt)

    def test_receipt_verifier_rejects_boolean_csv_row_count(self):
        payload = (
            b"exchange,segment,symbol,security_id\n"
            b"NSE,E,RELIANCE,12345\n"
        )
        response = fake_response(payload=payload)
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        # bool is a subclass of int, and True == 1. Receipt counters must be
        # exact positive integers, not booleans that compare equal to row counts.
        altered = PaytmSecurityMasterReceipt(
            **{**captured.receipt.__dict__, "csv_row_count": True}
        )
        with self.assertRaisesRegex(ValueError, "CSV row count must be a positive integer"):
            verify_paytm_security_master_capture(payload, altered)

    def test_receipt_verifier_rejects_json_content_type_claim(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)
        altered = PaytmSecurityMasterReceipt(
            **{**captured.receipt.__dict__, "content_type": "application/json"}
        )
        with self.assertRaises(ValueError):
            verify_paytm_security_master_capture(captured.payload, altered)

    def test_redirect_handler_rejects_nonstandard_tls_port(self):
        handler = _PaytmRedirectHandler("/data/v1/scrips/" + FILE_NAME)
        with self.assertRaises(PaytmSecurityMasterCaptureError):
            handler.redirect_request(
                None, None, 302, "Found", {},
                "https://developer.paytmmoney.com:8443/data/v1/scrips/" + FILE_NAME,
            )

    def test_receipt_verifier_rejects_intermediate_redirect_on_nonstandard_tls_port(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)
        altered = PaytmSecurityMasterReceipt(
            **{
                **captured.receipt.__dict__,
                "redirect_chain": (
                    "https://developer.paytmmoney.com:8443/data/v1/scrips/" + FILE_NAME,
                    SOURCE_URL,
                ),
            }
        )
        with self.assertRaises(ValueError):
            verify_paytm_security_master_capture(captured.payload, altered)

    def test_receipt_verifier_rejects_non_string_redirect_entry(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)
        altered = PaytmSecurityMasterReceipt(
            **{
                **captured.receipt.__dict__,
                "redirect_chain": (None, SOURCE_URL),
            }
        )
        with self.assertRaisesRegex(ValueError, "Invalid Paytm redirect URL"):
            verify_paytm_security_master_capture(captured.payload, altered)

    def test_loader_wraps_malformed_final_url_and_redirect_entries(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        with tempfile.TemporaryDirectory() as temp_dir:
            payload_path, receipt_path = save_paytm_security_master_capture(
                temp_dir, captured
            )
            original = json.loads(receipt_path.read_text(encoding="utf-8"))

            malformed_redirect = json.loads(json.dumps(original))
            malformed_redirect["receipt"]["redirect_chain"] = [None, SOURCE_URL]
            receipt_path.write_text(
                json.dumps(malformed_redirect), encoding="utf-8"
            )
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                load_paytm_security_master_capture(payload_path, receipt_path)

            malformed_final = json.loads(json.dumps(original))
            malformed_final["receipt"]["final_url"] = None
            receipt_path.write_text(json.dumps(malformed_final), encoding="utf-8")
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                load_paytm_security_master_capture(payload_path, receipt_path)

    def test_save_and_reload_capture_preserves_pending_review_state(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        with tempfile.TemporaryDirectory() as temp_dir:
            payload_path, receipt_path = save_paytm_security_master_capture(temp_dir, captured)
            self.assertEqual(payload_path.read_bytes(), CSV_BYTES)
            sidecar = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(sidecar["schema"], PAYTM_CAPTURE_SCHEMA)
            self.assertEqual(sidecar["approval_status"], "PENDING_INDEPENDENT_REVIEW")
            self.assertEqual(
                sidecar["source_authentication"],
                "TLS_TRANSPORT_OBSERVED_NOT_INDEPENDENTLY_APPROVED",
            )
            loaded = load_paytm_security_master_capture(payload_path, receipt_path)
            self.assertEqual(loaded.payload, captured.payload)
            self.assertEqual(loaded.receipt, captured.receipt)

            with self.assertRaises(FileExistsError):
                save_paytm_security_master_capture(temp_dir, captured)

            payload_path.write_bytes(CSV_BYTES + b"x")
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                load_paytm_security_master_capture(payload_path, receipt_path)

    def test_atomic_save_never_overwrites_or_deletes_racing_receipt(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        with tempfile.TemporaryDirectory() as temp_dir:
            payload_path = Path(temp_dir) / FILE_NAME
            receipt_path = Path(temp_dir) / (FILE_NAME + ".receipt.json")
            real_link = os.link

            def race_receipt(src, dst):
                if Path(dst) == receipt_path and not receipt_path.exists():
                    receipt_path.write_text("concurrent-owner", encoding="utf-8")
                return real_link(src, dst)

            with patch(
                "strategy.uts.paytm_security_master_capture.os.link",
                side_effect=race_receipt,
            ), self.assertRaises(FileExistsError):
                save_paytm_security_master_capture(temp_dir, captured)

            self.assertEqual(receipt_path.read_text(encoding="utf-8"), "concurrent-owner")
            self.assertEqual(payload_path.read_bytes(), CSV_BYTES)
            self.assertEqual(list(Path(temp_dir).glob(".*.part")), [])

    def test_atomic_save_never_overwrites_or_deletes_racing_payload(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)

        with tempfile.TemporaryDirectory() as temp_dir:
            payload_path = Path(temp_dir) / FILE_NAME
            receipt_path = Path(temp_dir) / (FILE_NAME + ".receipt.json")
            real_link = os.link

            def race_payload(src, dst):
                if Path(dst) == payload_path and not payload_path.exists():
                    payload_path.write_bytes(b"concurrent-owner")
                return real_link(src, dst)

            with patch(
                "strategy.uts.paytm_security_master_capture.os.link",
                side_effect=race_payload,
            ), self.assertRaises(FileExistsError):
                save_paytm_security_master_capture(temp_dir, captured)

            self.assertEqual(payload_path.read_bytes(), b"concurrent-owner")
            self.assertFalse(receipt_path.exists())
            self.assertEqual(list(Path(temp_dir).glob(".*.part")), [])

    def test_load_rejects_sidecar_whose_review_flag_was_changed(self):
        response = fake_response()
        with patch(
            "strategy.uts.paytm_security_master_capture.build_opener",
            return_value=FakeOpener(response),
        ):
            captured = capture_paytm_security_master(FILE_NAME)
        with tempfile.TemporaryDirectory() as temp_dir:
            payload_path, receipt_path = save_paytm_security_master_capture(temp_dir, captured)
            sidecar = json.loads(receipt_path.read_text(encoding="utf-8"))
            sidecar["approval_status"] = "APPROVED"
            receipt_path.write_text(json.dumps(sidecar), encoding="utf-8")
            with self.assertRaises(PaytmSecurityMasterCaptureError):
                load_paytm_security_master_capture(payload_path, receipt_path)


if __name__ == "__main__":
    unittest.main()
