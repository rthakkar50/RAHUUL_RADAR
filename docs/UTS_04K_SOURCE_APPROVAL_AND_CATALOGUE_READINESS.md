# UTS-04K — Source Approval Gate and Master Catalogue Readiness Audit

**Date:** 2026-12-25  
**Branch:** \`dev\`  
**Status:** ACTUAL CAPTURE INTEGRITY AND RAW RECONCILIATION PASS; INDEPENDENT SOURCE/ROW APPROVAL AND PRODUCTION CATALOGUE BLOCKED.

## 1. Evidence reviewed

The user supplied \`uts-capture-20261225.zip\`. The archive contains the four expected capture files and no additional payloads:

- \`OpenAPIScripMaster.json\`
- \`OpenAPIScripMaster.json.receipt.json\`
- \`NSE_CM_security_24122026.csv.gz\`
- \`NSE_CM_security_24122026.csv.gz.receipt.json\`

Archive SHA-256:

\`\`\`text
966f6931808bdad3f56db819c9911cb5cf3a80afaf7386cb7a4fc092b311954a
\`\`\`

The archive was opened and both sidecars were independently parsed. The original payload bytes were re-hashed and measured against each sidecar.

### 1.1 Angel One capture

| Field | Observed value |
|---|---|
| Source URL | \`https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json\` |
| HTTP status | 200 |
| Content-Type | \`application/json\` |
| Retrieved at | \`2026-12-25T10:55:47.243386+00:00\` |
| Payload bytes | 40,369,641 |
| SHA-256 | \`00958553a4abb37f1748cd39e8415936db3026d15528bfe40530497cdd0d9fd4\` |
| Content-Length | 40,369,641 |
| Redirects | none |
| Sidecar approval | \`PENDING_INDEPENDENT_REVIEW\` |

Angel's current SmartAPI documentation lists this endpoint as the instrument-master endpoint and describes the file as a daily instrument list. This corroborates the configured source endpoint; it does not cryptographically sign the captured response: https://smartapi.angelone.in/docs/ResponseStructure

### 1.2 NSE capture

| Field | Observed value |
|---|---|
| Source URL | \`https://nsearchives.nseindia.com/content/cm/NSE_CM_security_24122026.csv.gz\` |
| Report page | \`https://www.nseindia.in/all-reports\` |
| Receipt edition claim | \`NSE Listed securities\` |
| HTTP status | 200 |
| Content-Type | \`application/x-gzip\` |
| Retrieved at | \`2026-12-25T10:55:47.907817+00:00\` |
| Payload bytes | 1,304,410 |
| SHA-256 | \`ddfee5051dd1f8e62bd4bb7d833b762f82d4f865788931596e4e38578230ad3c\` |
| Content-Length | 1,304,410 |
| Redirects | none |
| Sidecar approval | \`PENDING_INDEPENDENT_REVIEW\` |

Both payloads match their own receipt byte length, Content-Length and SHA-256. Both recorded HTTP statuses are 200. Both retrieval timestamps were within the 24-hour freshness policy at inspection time.

This establishes consistency between the captured bytes and the locally created sidecars. The sidecars are unsigned JSON; the SHA-256 values bind bytes to those sidecars, not to an independent upstream signature.

## 2. Official source and NSE edition evidence

The current NSE All Reports page presents two distinct MII report labels:

- \`CM - MII - Security File (.gz) (NSE Listed securities)\`
- \`CM - MII - Security File (.gz) (NSE Listed and BSE Exclusive securities)\`

Official page: https://www.nseindia.in/all-reports

NSE circular \`NSE/MSD/67344\` (28-Mar-2025) distinguishes NSE-only and combined NSE/BSE security-master dissemination. It says BSE-exclusive symbols carry a \`$\` suffix and the MII field \`PrtdToTrad\` uses value \`2\` for BSE-listed securities that are tradeable on NSE only upon invocation of the alternate trading venue mechanism. In its dissemination table, both report display names point to the All Reports page; the circular does not publish a unique direct archive URL for each page row. Official circular: https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf

The user-provided browser screenshot visually shows the NSE-listed-only row selected for the 24-Dec-2026 report. However, the captured receipt does not contain browser DOM evidence, a HAR entry, a clicked-row identifier, or an independently attested row-to-request binding. The direct archive URL and caller-supplied \`report_edition\` label in the sidecar do not prove which page row initiated the download.

The current payload contains:
- BSE-exclusive \`$\`-suffixed active EQ symbols: **0**
- active EQ rows with \`PrtdToTrad=2\`: **0**

Those content markers are consistent with the NSE-only edition, but absence of these markers is corroboration, not standalone proof of row selection.

**NSE edition decision:** CONTENT-CORROBORATED; INDEPENDENT ROW-TO-REQUEST APPROVAL PENDING.

## 3. Independently re-performed payload reconciliation

The raw payloads from the uploaded ZIP were opened and parsed, not inferred only from the Terminal output.

| Metric | Result |
|---|---:|
| Angel full JSON records | 171,942 |
| Angel NSE cash EQ records | 2,865 |
| NSE CSV records | 39,041 |
| NSE active EQ records | 4,115 |
| Common Angel/NSE symbols | 2,865 |
| Angel symbols absent from NSE | 0 |
| NSE active EQ symbols absent from Angel | 1,250 |
| Token mismatches | 0 |
| Lot-size mismatches | 0 |
| Raw tick mismatches | 0 |
| Duplicate Angel eligible token/symbol rows | 0 |
| Duplicate NSE active EQ token/symbol rows | 0 |

All 2,865 Angel NSE cash EQ records are represented in the NSE active EQ file with exact symbol, token, lot size and numeric raw tick matches.

Angel coverage of the NSE active EQ universe is **69.6233%**. This is a coverage boundary, not a demonstrated data defect: the Angel source may expose a smaller broker-supported subset. Any catalogue built from this capture must explicitly be scoped to Angel-supported NSE cash EQ instruments; it must not claim complete NSE cash-market coverage.

### 3.1 Master status fields (descriptive only)

For the 4,115 NSE active EQ rows:

| Field | Raw value | Rows |
|---|---:|---:|
| \`SctyStsNrmlMkt\` | 6 | 2,536 |
| \`SctyStsNrmlMkt\` | 1 | 1,575 |
| \`SctyStsNrmlMkt\` | 3 | 4 |
| \`PrtdToTrad\` | 0 | 3,305 |
| \`PrtdToTrad\` | 1 | 810 |
| \`ElgbltyNrmlMkt\` | 1 | 2,863 |
| \`ElgbltyNrmlMkt\` | 0 | 1,252 |

Within the 2,865 matched rows, \`PrtdToTrad=1\` and \`ElgbltyNrmlMkt=1\` intersect on 219 records. Normal-market status values 2 or 5 occur on 0 matched rows in this capture. These are static master-file fields, not live market state, broker account permission, product eligibility, or an order authorization decision. The audit must not turn these counts into a live-tradable flag.

## 4. UTS-04K approval gates

| Gate | Result |
|---|---|
| ZIP contains expected four files | PASS |
| Exact payload-to-sidecar byte/hash binding | PASS |
| Captured HTTP status and metadata structure | PASS |
| 24-hour receipt freshness at inspection | PASS |
| Angel source endpoint corroborated by official SmartAPI documentation | PASS |
| NSE-only content markers consistent with claimed edition | PASS |
| Angel–NSE raw identity/lot/tick reconciliation | PASS |
| Full NSE cash EQ universe covered by Angel master | NOT PASS — 1,250 missing |
| Independent Angel source approval | PENDING |
| Independent NSE source approval | PENDING |
| NSE page row-to-download request binding | PENDING |
| Production catalogue approval | BLOCKED |
| Live order authorization | FALSE |

### 4.1 Why source approval remains pending

1. The sidecars are not digitally signed by Angel One or NSE.
2. The sidecar's NSE edition label is a caller-provided string.
3. The circular links both display names to the same All Reports page and does not provide a per-edition archive URL mapping.
4. The screenshot shows the intended NSE-only row, but the exact browser request was not captured with a row-to-request association.
5. The archive filename pattern is the same for both editions.

A separate reviewer should retain the official page evidence, exact selected row, browser Network/HAR request, response URL, payload SHA-256 and capture time, then sign an approval record bound to both source hashes. A caller-editable sidecar field must never itself constitute approval.

## 5. Repeatable audit command

The new diagnostic script:

\`scripts/uts_audit_catalogue_readiness.py\`

Run it from the repository root:

\`\`\`bash
PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_audit_catalogue_readiness.py \\
  --angel-file "$PWD/uts-capture/OpenAPIScripMaster.json" \\
  --angel-receipt "$PWD/uts-capture/OpenAPIScripMaster.json.receipt.json" \\
  --nse-file "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz" \\
  --nse-receipt "$PWD/uts-capture/NSE_CM_security_24122026.csv.gz.receipt.json"
\`\`\`

The script:
- re-runs structural receipt and freshness inspection;
- parses the exact Angel and NSE payload bytes;
- compares symbol, token, lot size and raw tick;
- reports NSE edition content markers and static master-status distributions;
- always leaves independent source approval, NSE row-link verification, production catalogue approval and live-order authorization false.

Exit code 0 means the diagnostic completed. It does not mean the production catalogue is approved.

## 6. Final decision

**UTS-04K: DIAGNOSTIC AUDIT PASS; SOURCE APPROVAL AND PRODUCTION CATALOGUE BLOCKED.**

The captured payloads are internally consistent, fresh at inspection, and fully reconciled for the Angel-supported NSE cash EQ subset. The data supports a 2,865-record candidate subset only. It does not support a complete 4,115-record NSE universe catalogue, independent provenance approval, live eligibility, or order dispatch.

No broker login, order placement, service restart, production publication, or deployment was performed.


## 7. User-machine execution confirmation (25-Dec-2026)

The user ran the committed diagnostic from the isolated Mac worktree at commit
\`45c4ab9\` against the original capture files in \`uts-capture/\`. The command
completed with exit code 0 and independently reproduced the following results:

| Metric | Mac execution |
|---|---:|
| Angel full JSON records | 171,942 |
| Angel NSE cash EQ | 2,865 |
| NSE active EQ | 4,115 |
| Common symbols | 2,865 |
| Angel symbols missing from NSE | 0 |
| NSE active EQ missing from Angel | 1,250 |
| Full NSE active-EQ coverage | 69.6233% |
| Token mismatches | 0 |
| Lot-size mismatches | 0 |
| Raw tick mismatches | 0 |
| Matched rows with PrtdToTrad=1 and ElgbltyNrmlMkt=1 | 219 |
| Matched rows with normal-market status 2 or 5 | 0 |

The local run confirms:
- \`receipt_inspection=STRUCTURAL_AND_FRESHNESS_CHECK_PASSED\`;
- \`raw_reconciliation_pass=true\`;
- NSE-only content markers are consistent with the claimed edition (zero active-EQ \`$\` symbol suffixes and zero \`PrtdToTrad=2\`);
- \`row_to_download_request_binding_verified=false\`;
- independent Angel approval, independent NSE approval and independent NSE-edition approval all remain false;
- production-catalogue approval and live-order authorization remain false.

This is a user-machine execution report and its output was supplied in the conversation. The repository CI validates the diagnostic implementation using synthetic fixtures; it does not have the user's capture payload as a CI test fixture. Do not describe CI as having ingested the user's production source files.

**Final UTS-04K disposition:** Local structural/freshness and raw reconciliation diagnostic PASS. Full-NSE-universe coverage incomplete (1,250 missing from Angel); source/edition approval remains pending; production catalogue and live trading remain blocked.
