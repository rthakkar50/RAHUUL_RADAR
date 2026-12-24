import gzip
import unittest
from datetime import datetime, timezone
from hashlib import sha256

from strategy.uts.cash_tick_decoder import decode_nse_mii_bid_interval_paise
from strategy.uts.nse_cm_source_receipt import (
    NSE_REPORTS_PAGE,
    NSECMSourceReceipt,
    UserUploadManifest,
    acquire_nse_cm_mii_offline,
    make_user_upload_manifest,
    verify_nse_cm_source_receipt,
    verify_user_upload_manifest,
)


def sample_payload():
    csv_bytes = (
        "FinInstrmId,TckrSymb,SctySrs,ISIN,NewBrdLotQty,BidIntrvl,TickSz,UpdDt,DelFlg,"
        "PrtdToTrad,SctyStsNrmlMkt,ElgbltyNrmlMkt\n"
        "2885,RELIANCE,EQ,INE002A01018,1,10,,1482517061,N,0,6,1\n"
    ).encode()
    return gzip.compress(csv_bytes)


def receipt_for(payload):
    name = "NSE_CM_security_23122026.csv.gz"
    return NSECMSourceReceipt(
        source_url=f"https://nsearchives.nseindia.com/content/cm/{name}",
        report_page_url=NSE_REPORTS_PAGE,
        report_edition="NSE Listed securities",
        file_name=name,
        retrieved_at=datetime(2026, 12, 24, 10, tzinfo=timezone.utc),
        http_status=200,
        content_type="application/gzip",
        byte_length=len(payload),
        payload_sha256=sha256(payload).hexdigest(),
    )


class UserUploadManifestTests(unittest.TestCase):
    def test_manifest_only_proves_byte_identity_not_origin(self):
        payload = sample_payload()
        manifest = make_user_upload_manifest(payload, "NSE_CM_security_23122026.csv.gz")
        self.assertEqual(manifest.origin_status, "UNVERIFIED_USER_UPLOAD")
        self.assertEqual(manifest.source_url, "")
        self.assertIsNone(manifest.source_retrieved_at)
        self.assertIsNone(manifest.http_status)
        self.assertEqual(verify_user_upload_manifest(payload, manifest), sha256(payload).hexdigest())

    def test_tampering_and_claimed_network_metadata_rejected(self):
        payload = sample_payload()
        manifest = make_user_upload_manifest(payload, "OpenAPIScripMaster.json")
        with self.assertRaises(ValueError):
            verify_user_upload_manifest(payload + b"x", manifest)
        claimed = UserUploadManifest(
            file_name=manifest.file_name, byte_length=manifest.byte_length,
            payload_sha256=manifest.payload_sha256, source_url="https://example.com/file",
        )
        with self.assertRaises(ValueError):
            verify_user_upload_manifest(payload, claimed)


class NSECMSourceReceiptTests(unittest.TestCase):
    def test_report_page_uses_current_nse_canonical_domain(self):
        self.assertEqual(NSE_REPORTS_PAGE, "https://www.nseindia.in/all-reports")

    def test_receipt_verifies_exact_nse_bytes_and_returns_parsed_batch(self):
        payload = sample_payload()
        receipt = receipt_for(payload)
        digest = verify_nse_cm_source_receipt(payload, receipt, approve=lambda *args: True)
        self.assertEqual(digest, sha256(payload).hexdigest())
        receipt_digest, batch = acquire_nse_cm_mii_offline(
            payload, receipt, approve_receipt=lambda *args: True
        )
        self.assertEqual(receipt_digest, digest)
        self.assertEqual(batch.source_id, "NSE_CM_MII_NSE_LISTED_RAW")
        self.assertEqual(batch.raw_payload, payload)
        self.assertEqual(batch.records[0].symbol, "RELIANCE")
        self.assertEqual(batch.records[0].tick_size, __import__("decimal").Decimal("0.10"))
        self.assertEqual(
            batch.records[0].tick_size,
            decode_nse_mii_bid_interval_paise(batch.records[0].raw_bid_interval),
        )
        self.assertEqual(batch.records[0].raw_bid_interval, "10")
        self.assertEqual(batch.records[0].raw_tick_sz, "")

    def test_wrong_edition_url_filename_status_and_approval_rejected(self):
        payload = sample_payload()
        base = receipt_for(payload)
        mutations = [
            {"report_edition": "NSE Listed and BSE Exclusive securities"},
            {"source_url": "https://example.com/content/cm/NSE_CM_security_23122026.csv.gz"},
            {"file_name": "NSE_FO_contract_23122026.csv.gz"},
            {"http_status": 206},
            {"report_page_url": "https://example.com/all-reports"},
        ]
        for changes in mutations:
            with self.subTest(changes=changes):
                invalid = NSECMSourceReceipt(**{**base.__dict__, **changes})
                with self.assertRaises(ValueError):
                    verify_nse_cm_source_receipt(payload, invalid, approve=lambda *args: True)
        with self.assertRaises(ValueError):
            verify_nse_cm_source_receipt(payload, base, approve=lambda *args: 1)
        with self.assertRaises(ValueError):
            verify_nse_cm_source_receipt(payload + b"x", base, approve=lambda *args: self.fail())

    def test_upload_manifest_is_not_a_network_receipt(self):
        payload = sample_payload()
        upload = make_user_upload_manifest(payload, "NSE_CM_security_23122026.csv.gz")
        with self.assertRaises(ValueError):
            verify_nse_cm_source_receipt(payload, upload, approve=lambda *args: True)


if __name__ == "__main__":
    unittest.main()
