# UTS-04L — NSE Normal-Market Eligibility and Angel Coverage Gap Classification

**Date:** 2026-12-25  
**Branch:** \`dev\`  
**Status:** COVERAGE GAP CLASSIFICATION IMPLEMENTED; USER CAPTURE RESULTS CONFIRMED; SOURCE/PRODUCTION APPROVAL REMAIN BLOCKED.

## 1. Purpose

UTS-04K found 1,250 NSE active EQ symbols absent from the Angel NSE cash-EQ subset. This stage classifies that gap using the actual NSE MII master fields rather than assuming every active EQ row should exist in a broker's NSE cash-EQ instrument subset.

The audit is diagnostic only. It does not build a trading catalogue, infer current session status from a static file, or authorize orders.

## 2. Official field semantics cross-check

- NSE's current Pre-open FAQ (updated 26-Oct-2026) documents MII field 19 \`SctyStsNrmlMkt\`: 1 Pre-open, 2 Open, 3 Suspended, 4 Pre-open extended, 5 Stock Open With Market, 6 Price Discovery for securities eligible in pre-open. It documents field 20 \`ElgbltyNrmlMkt\`: 0 Not Eligible in Normal Market, 1 Eligible in Normal Market. Official FAQ: https://nsearchives.nseindia.com/web/mediaattachment/2026-11/FAQs_on_Pre-open_Session_in_Equity_CM_Segment_Hindi_20261111114830.pdf
- NSE's MII/BSE-exclusive circular states that a \`$\` suffix identifies BSE-exclusive securities and that MII field 17 \`PrtdToTrad=2\` represents a BSE-listed instrument tradeable on NSE only upon invocation of the alternate trading venue mechanism. Official circular: https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf
- NSE CM market-feed security-field specification documents the related \`Permitted To Trade\` semantics: 0 listed but not permitted to trade; 1 permitted to trade; 2 BSE-listed with the alternative-venue condition. Treat this as a separate static master/market-feed field, not a broker-account or live order decision: https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Real%20time-CM-L1L2L3-V1.31_0.pdf
- Angel's official SmartAPI instrument documentation says the daily master is a consolidated list across exchanges/segments, generated daily, and shows the NSE cash segment label \`nse_cm\`: https://smartapi.angelone.in/docs/Exceptions

## 3. Actual user-capture re-analysis (25-Dec-2026)

Inputs: original bytes and receipt sidecars in \`uts-capture-20261225.zip\`, not synthetic fixtures.

### 3.1 Overall coverage and normal-market reference coverage

| Metric | Count |
|---|---:|
| Angel full instrument JSON records | 171,942 |
| Angel NSE cash EQ subset | 2,865 |
| NSE active EQ rows | 4,115 |
| Symbol intersection | 2,865 |
| Angel NSE EQ symbols absent from NSE active EQ | 0 |
| NSE active EQ absent from Angel NSE EQ | 1,250 |
| NSE active EQ with \`ElgbltyNrmlMkt=1\` | 2,863 |
| Those normal-market-eligible symbols present in Angel | 2,863 |
| Normal-market-eligible symbols missing from Angel | 0 |
| Normal-market-eligible reference coverage | **100.0000%** |

The previously stated 69.6233% is whole active-EQ universe coverage (2,865 / 4,115). It is not normal-market-eligible reference coverage. The latter is 100% for the \`ElgbltyNrmlMkt=1\` subset in this dated capture. This does not establish full-market instrument coverage for other sessions, market types, or alternate venues.

### 3.2 The 1,250 unmatched NSE active EQ rows

All 1,250 unmatched rows have \`ElgbltyNrmlMkt=0\`:

| Raw field | Value | Missing Angel NSE-EQ records |
|---|---:|---:|
| \`ElgbltyNrmlMkt\` | 0 | 1,250 |
| \`SctyStsNrmlMkt\` | 1 | 1,246 |
| \`SctyStsNrmlMkt\` | 3 | 4 |
| \`PrtdToTrad\` | 0 | 659 |
| \`PrtdToTrad\` | 1 | 591 |

This is important: the gap is not 1,250 missing *normal-market-eligible* NSE securities. It is 1,250 rows which the NSE master marks not eligible in the normal market. The status field is retained independently; the audit does not infer actual pre-open or suspended state now from a capture made on 25-Dec-2026.

### 3.3 Intersection of normal-market eligibility and permitted-to-trade fields

For all 4,115 NSE active EQ records:

| \`ElgbltyNrmlMkt\` | \`PrtdToTrad\` | Records |
|---:|---:|---:|
| 1 | 0 | 2,644 |
| 1 | 1 | 219 |
| 0 | 0 | 661 |
| 0 | 1 | 591 |

The two columns must not be collapsed into a single boolean. In particular, the 219 rows with both \`ElgbltyNrmlMkt=1\` and \`PrtdToTrad=1\` are only a static master-field intersection. They are not a live-tradable universe: current session state, broker account, product/variety restrictions, surveillance/cautionary controls, limits, and order validation still need separate checks. The large \`PrtdToTrad=0\` subset must not be auto-added to an orderable catalogue merely because its other normal-market eligibility field is 1.

### 3.4 Exact-name BSE cross-segment leads

Of the 1,250 NSE symbols missing from Angel's NSE cash-EQ subset:
- 215 have an exact same symbol string in Angel's BSE segment;
- among those 215, 204 have matching lot-size numbers;
- 178 have matching raw tick numbers;
- 170 have both lot-size and raw tick numbers matching;
- 1,035 have no exact symbol-string match in the Angel full master.

These are **cross-exchange leads only**. The Angel daily master payload does not contain ISIN, so a same-name BSE row—even when lot and numeric tick match—does not prove the BSE record is the same security as the NSE row. Do not substitute BSE tokens for NSE tokens or merge cross-exchange rows.

## 4. New implementation

\`scripts/uts_audit_angel_nse_coverage.py\`:
- re-validates the original sidecars, HTTP metadata, payload hashes and 24-hour freshness;
- re-parses Angel NSE cash EQ and NSE active EQ rows;
- checks symbol/token/lot/raw-tick reconciliation;
- calculates both overall active-EQ coverage and Normal-Market-eligible reference coverage;
- reports the \`PrtdToTrad\` x \`ElgbltyNrmlMkt\` matrix instead of flattening these fields;
- classifies NSE symbols missing from Angel by NSE status/eligibility and by exact same-symbol BSE leads;
- optionally exports a no-overwrite CSV containing all missing symbols and relevant raw fields;
- always leaves independent source approval, NSE edition verification, production catalogue approval and live-order authorization false.

Run on the user's isolated UTS worktree:

\`\`\`bash
cd /Users/pr/RAHUUL_RADAR_UTS_04I

PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_audit_angel_nse_coverage.py \\
  --angel-file "$PWD/uts-capture/OpenAPIScripMaster.json" \\
  --angel-receipt "$PWD/uts-capture/OpenAPIScripMaster.json.receipt.json" \\
  --nse-file "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz" \\
  --nse-receipt "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz.receipt.json" \\
  --missing-csv "$PWD/uts-capture/angel-missing-nse-eq-20261225.csv"
\`\`\`

The CSV is written only if the path does not already exist.

## 5. Approval boundaries

| Gate | Decision |
|---|---|
| Raw payload / receipt byte binding | PASS |
| Receipt freshness at audit time | PASS |
| Angel-NSE raw identity/lot/tick reconciliation | PASS |
| Normal-market-eligible reference subset coverage | PASS — 2,863 / 2,863 |
| Full NSE active-EQ universe present in Angel NSE-EQ | Not complete — 1,250 not normal-market eligible |
| BSE cross-segment symbol matches | Leads only — 215, identity unverified |
| Independent Angel source approval | PENDING |
| Independent NSE source approval | PENDING |
| NSE page-row to archive-request binding | PENDING |
| Production catalogue approval | BLOCKED |
| Live order authorization | FALSE |

No source approval is inferred from a checksum, a caller-supplied edition label, a screenshot, or a field-level match. No service restart, deployment, broker login, or order was performed.

## 6. CI verification

Latest dev commit containing the UTS-04L implementation and test-isolation fixes:
54504e8b3bb8f271a5b423b3f07c418bc6674fd0.

GitHub Actions run 51788283568: SUCCESS.
- Python syntax/import integrity: PASS.
- Backend endpoint verification: PASS.
- Python test suite: 3,336 passed, 329 subtests passed.
- Flutter static analysis: PASS.
- Flutter tests: PASS.

The CI suite validates parser/audit behavior with synthetic fixtures. It does not download or ingest the user's original capture files; those actual capture results are separately evidenced by the user's Mac execution and the uploaded ZIP audit.

## 7. Final UTS-04L decision

Coverage-gap classification diagnostic: PASS. The 1,250 unmatched rows all carry the NSE static field ElgbltyNrmlMkt=0 in this dated master, while all 2,863 rows carrying ElgbltyNrmlMkt=1 are present in the Angel NSE-EQ subset. The overall 4,115 active-EQ universe is therefore not represented by the Angel NSE-EQ segment, but the missing subset is not marked normal-market-eligible in this source snapshot.

This does not approve a production catalogue. The PrtdToTrad field remains independent; current/live session status, broker account entitlements, surveillance flags, quantity/price limits and order checks must be evaluated separately. Angel/NSE source provenance and the exact NSE report-row-to-request binding remain pending independent approval. No live order is authorized.