# UTS-04M — NSE Row-to-Request Evidence and Independent Reviewer Approval

**Date:** 2026-12-25  
**Status:** EVIDENCE VALIDATOR IMPLEMENTED; USER BROWSER EVIDENCE AND TRUSTED REVIEWER APPROVAL PENDING.

## 1. Why this stage exists

NSE's official All Reports page shows two separate MII report rows: `NSE Listed securities` and `NSE Listed and BSE Exclusive securities`. NSE circular NSE/MSD/67344 also presents two separate display names, but points both to the same All Reports page. A receipt's `report_edition` field is operator-supplied metadata; it does not by itself prove which row caused the archive request.

Official references:
- https://www.nseindia.in/all-reports
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf
- https://smartapi.angelone.in/docs/Edis/

## 2. NSE browser evidence builder

New script: `scripts/uts_build_nse_row_evidence.py`.

It requires four local artifacts:
1. Exact NSE payload and its receipt sidecar.
2. Chrome HAR exported using **Save all as HAR with content** after clicking the selected `NSE Listed securities` row.
3. OuterHTML snapshot of the exact report row/link.
4. Screenshot showing the selected row and report date.

The script verifies that:
- The selected row DOM text includes the exact `CM - MII - Security File (.gz) (NSE Listed securities)` label and the dated NSE filename.
- The row's anchor href exactly equals the archive URL in the receipt.
- Exactly one HAR GET request uses that exact URL, has HTTP 200, and a canonical NSE All Reports Referer.
- The HAR contains the full response body as base64 and the decoded response bytes are identical to the original NSE capture (length and SHA-256).
- The HAR timestamp is within the configured one-hour window around the captured response time.
- Screenshot, DOM snapshot and HAR are separately SHA-256 identified in the evidence JSON.

Because the HAR must contain the binary response body, a HAR that omitted content or only contains request metadata is rejected. This is intentional fail-closed behavior.

### Mac workflow

1. Open the official NSE All Reports page, choose the date `24-12-2026`, and keep Network DevTools recording.
2. Click the first row: `CM - MII - Security File (.gz) (NSE Listed securities)`.
3. In Network, right-click the request and export **Save all as HAR with content** to `uts-capture/nse-row.har`.
4. In Elements, inspect the clicked report row and copy its outerHTML to `uts-capture/nse-row.html`. The snapshot must include the exact label, filename and anchor href.
5. Take a screenshot of the selected row/date and save it as `uts-capture/nse-row.png`.
6. Run:

```bash
cd /Users/pr/RAHUUL_RADAR_UTS_04I

PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_build_nse_row_evidence.py \
  --nse-file "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz" \
  --nse-receipt "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz.receipt.json" \
  --har "$PWD/uts-capture/nse-row.har" \
  --row-html "$PWD/uts-capture/nse-row.html" \
  --screenshot "$PWD/uts-capture/nse-row.png" \
  --out "$PWD/uts-capture/nse-row-evidence.json"
```

The command does not overwrite an existing evidence JSON. A successful result is still an evidence candidate, not independent source approval.

## 3. Independent reviewer signature gate

New files:
- `scripts/uts_verify_independent_source_approval.py`
- `config/uts/trusted_source_reviewers.json`

The trusted reviewer registry is intentionally empty in this commit. A repo administrator must add an independent reviewer's RSA public-key SHA-256 fingerprint through a protected, reviewed change, after validating the reviewer's identity out of band. A caller must not add their own key and self-approve.

The independent reviewer must inspect the exact source URLs/receipts, HAR, row DOM snapshot and screenshot, and sign a JSON statement binding all evidence hashes and both source payload hashes. The validator checks:
- trusted reviewer ID and active role in the protected registry;
- SHA-256 fingerprint of the PEM public key equals the pinned registry fingerprint;
- RSA key size is at least 3072 bits;
- detached RSA/SHA-256 signature verifies using OpenSSL;
- signed statement matches the exact Angel SHA, NSE SHA, NSE row-evidence SHA, HAR SHA, DOM SHA, screenshot SHA, report date and NSE-only scope;
- explicit acknowledgement that this is source-provenance approval only, not catalogue/live-order authorization.

Example reviewer statement fields:

```json
{
  "schema": "RAHUUL_RADAR_UTS_SOURCE_APPROVAL_V1",
  "reviewer_id": "independent-reviewer-01",
  "reviewed_at": "2026-12-25T15:00:00+05:30",
  "decision": "APPROVE_SOURCE_PROVENANCE_AND_NSE_EDITION",
  "scope": "SOURCE_PROVENANCE_ONLY_NOT_TRADING_AUTHORIZATION",
  "angel_sha256": "<exact Angel receipt digest>",
  "nse_sha256": "<exact NSE receipt digest>",
  "nse_row_evidence_sha256": "<SHA-256 of nse-row-evidence.json>",
  "har_sha256": "<HAR SHA-256>",
  "dom_row_html_sha256": "<DOM snapshot SHA-256>",
  "screenshot_sha256": "<screenshot SHA-256>",
  "nse_report_date": "2026-12-24",
  "nse_report_edition": "NSE Listed securities",
  "limitations_acknowledged": true
}
```

Reviewer signs the exact JSON bytes using an independently held RSA private key:

```bash
openssl dgst -sha256 -sign reviewer_private.pem -out source-approval.sig source-approval.json
```

Private keys must never be committed or uploaded to ChatGPT. Only the approval JSON, detached signature and public key are needed for offline verification.

## 4. Approval outputs and limitations

Without a trusted registry entry and valid independent signature, the validator returns a blocked result. Even with a valid signature, it sets only `independent_source_approval=true` and `nse_edition_independently_approved=true` for the exact digests in the signed statement.

It always keeps these values false:
- `production_catalog_approved`
- `live_order_authorized`

Reviewer approval does not replace current exchange market-state checks, Angel broker account permissions, cautionary/surveillance restrictions, order limits, or product-specific validation.

## 5. Current decision

UTS-04M tooling is implemented. The user's capture does not yet include a Chrome HAR with the exact binary body, a row DOM snapshot, or a row screenshot bound to that request. The trusted reviewer registry is empty. Therefore row-to-request evidence and independent approval are pending; the tool does not self-approve.

No broker login, live quote subscription, order placement, production publication, service restart or deployment was performed.
## 6. Independent signature verifier

New script: `scripts/uts_verify_independent_source_approval.py`. New trust registry: `config/uts/trusted_source_reviewers.json`.

The trust registry starts empty by design. An administrator must add an independent reviewer's ID, role, active status and SHA-256 fingerprint of the RSA public-key PEM through a protected, reviewed change after checking identity out of band. A user/operator cannot self-enroll a key in an ordinary working tree and thereby gain approval.

The verifier re-checks receipt freshness, reloads the exact capture bytes, re-runs the row/HAR/DOM/screenshot evidence builder, checks every signed evidence hash, enforces the trusted key fingerprint, requires an RSA public key of at least 3072 bits, and verifies the detached SHA-256 signature via OpenSSL.

Example command after an independent reviewer has completed and signed the statement:

```bash
PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_verify_independent_source_approval.py \
  --angel-file "$PWD/uts-capture/OpenAPIScripMaster.json" \
  --angel-receipt "$PWD/uts-capture/OpenAPIScripMaster.json.receipt.json" \
  --nse-file "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz" \
  --nse-receipt "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz.receipt.json" \
  --har "$PWD/uts-capture/nse-row.har" \
  --row-html "$PWD/uts-capture/nse-row.html" \
  --screenshot "$PWD/uts-capture/nse-row.png" \
  --row-evidence "$PWD/uts-capture/nse-row-evidence.json" \
  --approval "$PWD/uts-capture/source-approval.json" \
  --signature "$PWD/uts-capture/source-approval.sig" \
  --reviewer-public-key "/secure/reviewer-public.pem" \
  --trusted-reviewers config/uts/trusted_source_reviewers.json
```

Passing this signature gate approves only the exact Angel/NSE source bytes and the NSE edition evidence covered by the signature. It **always** returns `production_catalog_approved=false` and `live_order_authorized=false`.

## 7. Manual no-HAR alternative

When Chrome does not retain the archive request in Network, do not create or submit an empty HAR. A separate lower-assurance workflow is documented in [UTS_04M_MANUAL_EVIDENCE_ALTERNATIVE.md](UTS_04M_MANUAL_EVIDENCE_ALTERNATIVE.md). It binds the exact capture receipt/payload digest, row HTML digest and screenshot digest, and requires a separately signed trusted human visual review. It explicitly leaves row-to-request and request-to-response binding false. The original HAR-based verifier remains unchanged and is the higher-assurance route.
