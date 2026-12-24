# UTS-04I — Offline Receipt Inspection

**Date:** 2026-12-24  
**Branch:** `dev`  
**Status:** OFFLINE STRUCTURAL INSPECTION IMPLEMENTED; ACTUAL CAPTURES AND INDEPENDENT SOURCE APPROVAL PENDING.

## Purpose

Inspect the exact payload and sidecar pairs produced by the UTS-04H capture CLI. This is a structural and freshness check only. It does not authenticate an uploaded sidecar, independently verify the NSE report-row selection, approve a production catalog, or authorize orders.

## Checks

- Sidecar schema, source kind and pending-review status.
- Exact payload filename, byte length and SHA-256 binding.
- Angel pinned source URL, allowed redirects, HTTP status and content metadata.
- NSE canonical report-page URL, required NSE-listed-only edition label, dated archive filename and allowed redirects.
- Both capture timestamps must be timezone-aware, not in the future, and no older than the existing 24-hour metadata freshness policy.

The existing receipt verifiers require an approval callback. The inspection CLI uses an explicitly structural-only callback to exercise all metadata checks. Its output always states that independent source approval, NSE edition verification, production catalog approval and live order authorization are false.

## Command

Run from the repository root after obtaining both capture pairs:

```bash
python scripts/uts_inspect_source_receipts.py \
  --angel-file /secure/uts-capture/OpenAPIScripMaster.json \
  --angel-receipt /secure/uts-capture/OpenAPIScripMaster.json.receipt.json \
  --nse-file /secure/uts-capture/NSE_CM_security_DDMMYYYY.csv.gz \
  --nse-receipt /secure/uts-capture/NSE_CM_security_DDMMYYYY.csv.gz.receipt.json
```

Replace the NSE filename with the exact captured filename. No network request is made by this command. A zero exit code means only structural and freshness checks passed; it is not source approval. A nonzero exit code means the pair must not proceed.

## Tests

`tests/uts/test_source_receipt_inspection.py` covers:
- structurally valid sidecars with all approval flags false;
- stale and future timestamps;
- tampered payload bytes;
- combined NSE/BSE-exclusive edition rejection.

Synthetic fixtures are not official captures and are not production evidence.

## Outstanding gate

The execution environment previously failed DNS resolution for both official binary sources. No new actual HTTP capture is asserted in this stage. The original UTS-04D uploads remain unverified user uploads. Independent source/edition approval and raw Angel/NSE reconciliation remain required before any production catalog workflow.
