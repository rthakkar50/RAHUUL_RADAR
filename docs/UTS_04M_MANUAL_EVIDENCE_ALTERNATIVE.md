# UTS-04M — Manual NSE Row Evidence Alternative (No HAR)

**Status:** IMPLEMENTED AS A SEPARATE, LOWER-ASSURANCE EVIDENCE ROUTE. REVIEW AND TRUSTED SIGNATURE STILL REQUIRED.

## Why this alternative exists

Chrome did not retain the NSE archive download request in the Network log. A blank or unrelated HAR must not be presented as evidence. This alternative accepts no HAR and does not fabricate a request/response association.

It combines:
- The exact NSE payload bytes and existing receipt sidecar.
- The exact report-row OuterHTML snapshot.
- A screenshot of the selected NSE Listed securities row and report date.
- SHA-256 digests for the capture, its receipt sidecar, row HTML, and screenshot.
- The signed reviewer statement also binds both Angel and NSE receipt-sidecar SHA-256 values.
- A separate trusted reviewer signature that explicitly acknowledges the missing HAR.

## Assurance boundary

The script verifies the receipt-to-payload hash/length, exact NSE-only edition string, dated filename, canonical report page, required report-label and filename text in the selected row/card, and the row anchor URL, or the actual NSE `div.reportsDownload` card's `data-link`. The DOM URL must match the receipt URL byte-for-byte; `.in` and `.com` archive hosts are not treated as interchangeable. It checks the screenshot's PNG, JPEG or WebP magic bytes and binds its bytes by SHA-256. This is a file-signature check only: it does not decode the image or prove that it is complete, genuine or unedited.

It does NOT establish:
- That the screenshot is decodable, complete, genuine or unedited.
- That the selected row initiated the download.
- That the browser response bytes equal the captured payload through an observed HAR response.
- Cryptographic upstream signing by NSE.
- Production catalogue approval or live-order authorization.

The reviewer must visually inspect the screenshot and row HTML, compare the displayed report date/edition and URL against the capture receipt, inspect the exact payload digest, and sign the manual approval statement. The output retains:
- row_to_request_binding_verified = false
- request_to_response_binding_verified = false
- production_catalog_approved = false
- live_order_authorized = false

The original HAR-based UTS-04M builder and verifier remain unchanged and available for higher-assurance evidence.

## Mac evidence preparation

Use the existing files at the paths shown below (they may be in separate capture and asset directories):
- NSE_CM_security_24122026.csv.gz
- NSE_CM_security_24122026.csv.gz.receipt.json
- nse-row.html — OuterHTML of exactly one NSE Listed securities report card (`div.reportsDownload`), or one legacy table row. Copy the full card, not only its download icon. The card's `data-link` must equal the receipt URL exactly.
- nse-row.png — Screenshot showing the selected 24-Dec-2026 row/date.

A Chrome HAR file is not required for this route.

## Build the manual evidence candidate

Run from the repository root:

~~~bash
cd /Users/pr/RAHUUL_RADAR_UTS_04I

PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_build_nse_manual_row_evidence.py \
  --nse-file "$PWD/uts-capture-20261225-review-01/NSE_CM_security_24122026.csv.gz" \
  --nse-receipt "$PWD/uts-capture-20261225-review-01/NSE_CM_security_24122026.csv.gz.receipt.json" \
  --row-html "$PWD/uts-capture-20261225-review-assets-01/nse-row.html" \
  --screenshot "$PWD/uts-capture-20261225-review-assets-01/nse-row.png" \
  --out "$PWD/uts-capture-20261225-review-01/nse-manual-row-evidence.json"
~~~

The script is offline-only. It does not call NSE, Angel, a broker, or a trading route. It refuses to overwrite the output file. A successful build creates a review candidate only; it is not approval.

## Independent manual approval

A separate reviewer must use the exact Angel/NSE captures, their receipts, the HTML and screenshot. After visual review, they create a JSON statement using schema:

- schema: RAHUUL_RADAR_UTS_MANUAL_ROW_SOURCE_APPROVAL_V1
- decision: APPROVE_MANUAL_NSE_ROW_AND_CAPTURE_CORROBORATION
- scope: MANUAL_SOURCE_REVIEW_ONLY_NOT_TRADING_AUTHORIZATION
- limitations_acknowledged: true
- manual_visual_review_confirmed: true
- har_unavailable_acknowledged: true
- row_to_request_binding_claimed: false

The signed statement binds the Angel payload and receipt SHA-256 values, NSE payload and receipt SHA-256 values, manual evidence JSON SHA-256, row HTML SHA-256, screenshot SHA-256, report date, and edition. The reviewer signs the exact JSON bytes using an independently held RSA private key of at least 3072 bits. Private keys must never be committed or uploaded.

Verification is performed by scripts/uts_verify_manual_row_source_approval.py. The reviewer must already exist in config/uts/trusted_source_reviewers.json through the separate out-of-band identity and protected-review process. The registry remains empty until an administrator performs that process.

Even after a valid manual reviewer signature, the verifier reports:
- manual_independent_review_approved = true
- nse_edition_manual_review_approved = true
- har_row_to_request_binding_verified = false
- request_to_response_binding_verified = false
- production_catalog_approved = false
- live_order_authorized = false

This alternative does not silently replace the original stronger HAR evidence method.
