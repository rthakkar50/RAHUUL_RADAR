# UTS-04E — Source Receipt and Independent Approval Gate

**Date:** 2026-12-24  
**Branch:** `dev`  
**Status:** IMPLEMENTED; CI VALIDATION PENDING; PRODUCTION BLOCKED.

## 1. Why this stage exists

The two files uploaded for UTS-04D have reproducible byte identities. They do not, by themselves, prove:
- the exact URL used to download each file;
- the HTTP response status or response Content-Type;
- the original retrieval time;
- whether the NSE report edition was "NSE Listed securities" rather than "NSE Listed and BSE Exclusive securities".

The source catalogue distinguishes the two NSE editions even though the filename pattern is the same. The user upload cannot prove which edition was selected. The official NSE reports page is the documented dissemination page:
- https://www.nseindia.com/all-reports
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf
- https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf

Angel's official SmartAPI documentation lists the .angelone.in endpoint in its endpoint table, while the sample body references .angelbroking.com. The actual endpoint used must be recorded in the receipt; it must not be inferred from a local filename:
- https://smartapi.angelone.in/docs/Orders

## 2. Implemented controls

### User upload manifest

`strategy/uts/nse_cm_source_receipt.py` introduces `UserUploadManifest`.

It records:
- exact filename;
- exact byte length;
- SHA-256 of the bytes;
- fixed origin status `UNVERIFIED_USER_UPLOAD`.

It intentionally has no source URL, HTTP status, content type, or source retrieval timestamp. Verification rejects attempts to populate unobserved network fields. A user-upload manifest proves byte identity only; it is not a production source receipt.

### NSE CM MII source receipt

`NSECMSourceReceipt` requires:
- HTTPS NSE archive URL with expected daily MII filename;
- official reports page URL;
- edition exactly `NSE Listed securities`;
- aware retrieval timestamp;
- HTTP status exactly 200;
- non-empty Content-Type;
- exact byte length and SHA-256;
- an independent approval callback returning exactly `True`.

The URL/edition checks are structural. The deployment-controlled callback must independently validate captured response evidence and the edition selected on the official report page.

### Receipt-bound offline acquisition

`acquire_nse_cm_mii_offline` verifies the receipt before parsing the exact same bytes. It returns the source digest and a typed `ExchangeReferenceBatch` carrying the raw payload, parsed rows and receipt.

For the raw-comparison batch, the parser uses `parse_raw_tick_decimal`; this validates a positive Decimal but assigns no unit and performs no conversion.

### Reconciliation binding

`reconcile_angel_nse_cash_batches` is the combined entry point. It re-verifies both source receipts, checks both source timestamps against the 24-hour freshness policy, re-hashes and re-parses both exact raw files, and compares immutable raw rows. It checks symbol, token, lot size and raw tick field equality. It returns `RawInstrumentReconciliationResult` with both hashes and match count; `tick_units_approved=False` and `production_catalog_approved=False` are explicit defaults. It does not build a production contract specification.

For source ID `NSE_CM_MII_NSE_LISTED_RAW`, `reconcile_angel_cash`:
1. requires the attached NSE receipt;
2. validates receipt and independent approval;
3. reparses the exact raw payload;
4. compares the reparsed immutable rows with the supplied reference rows;
5. rejects any changed or substituted records before contract comparison.

This closes the prior gap where a batch's raw payload and its manually supplied parsed records were not intrinsically bound.

## 3. Tick unit remains a hard blocker

The 2,851 matched Angel/NSE rows have identical numeric raw values in Angel `tick_size` and NSE `BidIntrvl`. The NSE MII CSV's separate `TickSz` column is blank in the uploaded file; the parser now preserves both raw columns. The separate NSE `security.txt` master specification's paise statement is not enough to infer the units of the MII CSV `BidIntrvl` field.

No rupee conversion is implemented in this stage. A production decoder must remain a separately reviewed, source-specific component and have tests against an authoritative MII field definition or exchange-approved example.

## 4. Order eligibility remains a hard blocker

The parser preserves `PrtdToTrad`, `SctyStsNrmlMkt`, and `ElgbltyNrmlMkt` as raw values. It does not interpret them or enable order routing. The uploaded common-symbol rows include many values that require field-specific interpretation; EQ series and `DelFlg=N` alone do not establish current order eligibility.

## 5. Tests added/updated

- `tests/uts/test_nse_cm_source_receipt.py`: upload-only manifest, hash tampering, wrong edition, wrong URL, invalid HTTP status, unapproved callback, and successful receipt-bound parsing.
- `tests/uts/test_cash_tick_decoder_and_nse_cm_parser.py`: explicit decoder requirement, raw field preservation, raw trading-status flags and malformed MII rows.
- `tests/uts/test_angel_exchange_reconciliation.py`: NSE receipt required, record rows must reparse exactly from the attached payload, both Angel/NSE receipts are reverified, stale/future Angel receipts are rejected, and the raw match result explicitly does not grant tick-unit or catalog approval.

## 6. CI and deployment status

Prior UTS-04D runs:
- parser/tests: Run 51601993029 — SUCCESS.
- reconciliation report: Run 51602362541 — SUCCESS.

UTS-04E verification:
- Run 51604979517 — SUCCESS for the NSE receipt parser/reconciliation and pre-combined-entry-point implementation.
- Run 51605581346 — in progress for the first combined dual-receipt implementation.
- Run 51605735887 — pre-raw-record refactor run; final result pending at time of this update.
- Run 51605910107 — receipt freshness check run; final result pending.
- New raw-record refactor/test commits trigger a further Enterprise CI run; its ID/result must be checked after GitHub registers it.

Intermediate earlier commits failed collection because an outdated test still imported the removed paise decoder. A later test fixture newline defect was also caught and corrected. These intermediate failures are not treated as final validation. The latest CI run must pass before Stage 04E is marked complete.

No broker authentication, live quote subscription, live order, service restart, production catalogue update, or deployment is authorized by this stage.

**Decision:** The source-evidence gate and receipt-to-payload binding are implemented. The two current uploads remain `UNVERIFIED_USER_UPLOAD`, and production approval remains blocked until real acquisition receipts, report edition, field-unit semantics and order-eligibility interpretation are independently verified.


## UTS-04G follow-up (24-Dec-2026)

The tick-unit blocker recorded at UTS-04E was subsequently cross-checked for the daily NSE CM MII full Security File and Angel NSE cash-equity records. See `docs/UTS_04G_TICK_UNITS_AND_SOURCE_RECEIPTS.md` for the source-specific paise-to-INR decoders, actual 2,851-symbol validation and packet-feed exclusions. Uploaded source provenance and NSE edition proof remain unverified; production catalog approval remains false.
