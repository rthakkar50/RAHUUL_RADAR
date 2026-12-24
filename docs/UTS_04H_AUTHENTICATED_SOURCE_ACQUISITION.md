# UTS-04H — HTTPS Source Acquisition and HTTP Receipt Capture

**Date:** 2026-12-24  
**Branch:** `dev`  
**Status:** HTTPS CAPTURE TOOLING IMPLEMENTED; LIVE BINARY ACQUISITION BLOCKED BY THIS EXECUTION ENVIRONMENT'S DNS; INDEPENDENT APPROVAL AND PRODUCTION CATALOGUE BLOCKED.

## 1. Official source verification

### 1.1 NSE report-page edition selection

The official NSE All Reports page was opened and reviewed on 24-Dec-2026:
- Canonical page observed on 24-Dec-2026: https://www.nseindia.in/all-reports. The historical circulars still cite the legacy `.com` URL; the current live page resolves on the `.in` host. `NSE_REPORTS_PAGE` and the receipt Referer now use the current canonical `.in` URL.
- The page lists two separate entries:
  - `CM - MII - Security File (.gz) (NSE Listed securities)`
  - `CM - MII - Security File (.gz) (NSE Listed and BSE Exclusive securities)`

The report labels are distinct on the official page. The page currently displays the same dated filename under both rows, but with different listed sizes (for the surfaced 17-Dec-2026 page snapshot: 1.24 MB NSE-listed-only, 1.51 MB combined). A same-named dated archive file or a caller-supplied `report_edition` string is not enough to prove which edition was selected; the exact selected row-to-download link must be independently captured/attested. The browser's rendered text confirms that both row labels exist, but it does not expose the underlying direct download href in the extracted page text. Automatic row-to-href binding is therefore still an open evidence gap.

NSE circular NSE/MSD/67344 (28-Mar-2025) explains the two editions and identifies which is intended for NSE-only participants versus the combined NSE/BSE-exclusive universe. NSE circular NSE/MSD/60315 (19-Jan-2024) gives the daily CM MII file naming pattern `NSE_CM_security_ddmmyyyy.csv.gz` and points members to `/all-reports`.

Official source links:
- https://www.nseindia.in/all-reports
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf
- https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf

### 1.2 Angel One daily master endpoint

The current SmartAPI documentation identifies the daily instrument-master endpoint as:
- `https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json`

The documentation says it is generated once a day and contains instruments across exchanges and segments. Its current sample uses `exch_seg: "nse_cm"` (lowercase). The UTS parser now accepts that documented NSE cash segment label as well as the uppercase `"NSE"` value found in the earlier uploaded snapshot; it does not treat NFO/other segments as cash equity. The current endpoint and sample record are visible in the official SmartAPI Instruments documentation:
- https://smartapi.angelone.in/docs/Edis/

This UTS capture only parses the NSE cash EQ subset for the existing reconciliation workflow; it preserves the complete master payload unchanged in the capture output.

## 2. Binary acquisition attempt on 24-Dec-2026

Direct HTTPS requests were attempted from the isolated execution environment for:
- Angel One `margincalculator.angelone.in`;
- NSE `nsearchives.nseindia.com`;
- NSE report page `www.nseindia.com`.

The container returned DNS resolution errors for those hosts. No HTTP status, response headers, response body, or retrieval timestamp was obtained for the source binaries. The web inspection service could read the NSE report-page text and official SmartAPI documentation, but it could not retrieve the dated archive binaries or Angel JSON endpoint.

Consequently, no current network receipt was fabricated and no prior user upload was relabeled as a network download. The 23-Dec-2026 uploaded files remain byte-identified but origin-unverified.

## 3. New acquisition implementation

### 3.1 `strategy/uts/source_acquisition.py`

Adds two user-environment HTTPS capture functions:
- `download_angel_master()`
- `download_nse_cm_mii_master(source_url, report_edition=...)`

Controls:
- Verified TLS via Python's default SSL context.
- HTTPS-only initial and redirect URLs.
- Strict host and file-path allowlists.
- Maximum 3 redirects; every redirect must stay on an allowlisted HTTPS host and the same expected file path.
- HTTP status must be exactly 200.
- Rejects empty responses and HTML responses masquerading as source files.
- Bounded streaming read (128 MiB Angel / 64 MiB NSE compressed payload).
- When a Content-Length header is present, it must equal the exact number of captured bytes.
- Angel payload must parse as a non-empty JSON array and contain valid NSE cash EQ rows; the parser accepts official `nse_cm` and the earlier uppercase `NSE` label.
- NSE payload must be gzip and parse as an active NSE CM MII master with the known schema.
- Captures source URL, final URL, redirect chain, timestamp, HTTP status, Content-Type, Content-Length, Content-Disposition, byte length and SHA-256.

This is evidence capture, not upstream digital signature verification. HTTPS protects the transport to the validated host; the independent approval callback remains required.

### 3.2 Receipt verification strengthened

- `AngelMasterReceipt` records and validates the exact final path, redirect chain, Content-Length (when present), and Content-Disposition filename.
- `NSECMSourceReceipt` validates the exact `/content/cm/NSE_CM_security_YYYYMMDD.csv.gz` path, selected NSE-listed edition, final URL and redirect chain, Content-Length (when present), and Content-Disposition filename.
- Redirect-chain final URL must agree with the final URL in the receipt.
- The existing independent approval callback must still return exactly `True`.

The combined NSE+BSE-exclusive edition is intentionally rejected by the source acquisition method. The current canonical report-page URL has been updated to `.in` in `NSE_REPORTS_PAGE`; the archive download host allowlist remains separate and does not add the `.in` webpage host as an archive origin.

### 3.3 Sidecar reload

`load_angel_capture(payload_path, receipt_path)` and `load_nse_cm_capture(payload_path, receipt_path)` reload the binary payload and typed receipt from the output pair. They verify the sidecar schema, source kind, pending-review state, filename, byte length and SHA-256. The loader does not independently approve the receipt; the existing downstream verifier still requires a separate callback that returns exactly `True`.

### 3.4 CLI

New script:
- `scripts/uts_capture_source_masters.py`

Run from the repository root on a machine that has HTTPS access to the official sources:

```bash
python scripts/uts_capture_source_masters.py \
  --nse-url "https://nsearchives.nseindia.com/content/cm/NSE_CM_security_YYYYMMDD.csv.gz" \
  --nse-edition "NSE Listed securities" \
  --out-dir "/secure/uts-capture"
```

Replace the date placeholder with the exact direct download URL copied from the **NSE Listed securities** row on the official All Reports page. Do not use the combined NSE-listed-and-BSE-exclusive row. Both rows can display the same filename, so do not reconstruct the URL from the filename; preserve the full copied URL, including any query string, exactly. The script deliberately does not guess the report date or synthesize the URL.

The output directory must be empty. The script captures both files before writing and emits:
- original source payload;
- a `.receipt.json` sidecar for each source;
- exact hashes and HTTP metadata printed to stdout.

Each sidecar explicitly has:
- `approval_status: PENDING_INDEPENDENT_REVIEW`.

The script never changes this to approved, never creates a trading catalogue, and never places orders.

## 4. Automated tests added

New file `tests/uts/test_source_acquisition.py` covers:
- Angel payload bytes/hash/status/headers and receipt verification;
- both lowercase `nse_cm` and uppercase `NSE` cash-segment labels, including canonical tick conversion;
- NSE exact path, edition, compressed bytes and receipt verification;
- rejection of combined NSE/BSE edition before network access;
- rejection of HTML responses;
- rejection of Content-Length truncation/mismatch;
- rejection of non-allowlisted redirects;
- rejection of non-gzip NSE payloads and incorrect archive paths;
- receipt-sidecar round-trip, exact payload re-hash, and rejection of altered approval state.

Tests use mocked HTTP responses. They prove the local capture/validation logic; they do not claim the official endpoints were reachable during this stage.

## 5. Approval model and current blocker

| Gate | Status |
|---|---|
| Official NSE page exposes two distinct edition labels | Verified from current official page |
| Current canonical NSE page URL uses `.in` | Verified; constant updated and unit-tested |
| Exact selected edition row is cryptographically/page-link bound to direct archive URL | **Not yet verified**; caller label alone is insufficient |
| Official Angel SmartAPI documentation identifies current Angel URL | Verified |
| Exact binary HTTP capture in this environment | Blocked by DNS resolution |
| User-side capture utility and receipt sidecars | Implemented |
| Independent NSE edition and source receipt approval | Pending |
| Independent Angel source receipt approval | Pending |
| Production contract catalogue | Not approved |
| Live order authorization | False |

A SHA-256 digest proves byte identity relative to the receipt; it does not prove that the selected report row was correct, that the server's payload was authentic beyond the HTTPS endpoint trust, or that trading is currently permitted.

## 6. Safety boundary

No broker login, live quotes, live orders, production catalogue publication, service restart, or deployment occurred.

**Decision:** UTS-04H implements a fail-closed, reproducible HTTPS source-capture mechanism and has verified the two edition labels and current canonical page URL. The NSE-listed-only row is distinct, but the current evidence does not reveal the actual page href-to-row binding; the caller-supplied edition label remains an operator assertion, not an automatically authenticated edition proof. Live binary acquisition still fails in this execution environment because DNS resolution fails. The user's next capture can be processed offline with the exact raw-byte receipt and dual-source reconciliation gates, but the independent source/edition review remains mandatory. Production catalog and live-order approval remain blocked.
