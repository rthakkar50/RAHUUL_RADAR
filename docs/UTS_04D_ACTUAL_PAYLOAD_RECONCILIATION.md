# UTS-04D — Actual Dual-Source Payload Reconciliation

**Audit date:** 2026-12-24  
**Repository:** `rthakkar50/RAHUUL_RADAR`  
**Branch:** `dev`  
**Status:** RAW METADATA RECONCILIATION PASS; SOURCE RECEIPT AND TICK-UNIT APPROVAL PENDING.

## 1. Original uploads inspected

The exact uploaded bytes were read directly. Neither raw file is stored in the repository.

| Source file | Original bytes | SHA-256 |
|---|---:|---|
| `OpenAPIScripMaster.json` | 40,395,007 | `84b2e9ea325ba69df549cc0907323664edb3029f19ef5c8d1febad46bdfce1e4` |
| `NSE_CM_security_23122026.csv.gz` | 1,301,025 | `eee557667c5ae90fd0e98eb411f719ebb04e840fd146ad576c29e82beb6542e6` |

NSE gzip decompressed to 11,694,771 bytes. Both files decoded successfully. Angel JSON contained no duplicate object keys.

These hashes prove the identity of the inspected bytes only. The upload did not contain download response headers, HTTP status, retrieval timestamp, exact source URL, or a verifiable NSE report-edition selection.

## 2. Scope counts

| Dataset | Count |
|---|---:|
| Angel JSON records (all segments) | 172,010 |
| Angel `exch_seg=NSE` records | 10,293 |
| Angel NSE `-EQ` records in this cash-equity audit | 2,851 |
| NSE MII CSV rows (all series) | 38,998 |
| NSE `SctySrs=EQ` rows | 4,580 |
| NSE EQ rows with `DelFlg=N` | 4,107 |
| NSE EQ rows with `DelFlg=Y` | 473 |

The Angel NSE `-EQ` rows in this file have blank `instrumenttype` values. The parser accepts that observed form, along with an empty expiry.

## 3. Exact overlap results

All 2,851 Angel `-EQ` symbols were found in the NSE `EQ` series and had an active `DelFlg=N` row.

| Comparison on 2,851 common symbols | Match |
|---|---:|
| Angel token = NSE `FinInstrmId` | 2,851 / 2,851 |
| Angel lot size = NSE `NewBrdLotQty` | 2,851 / 2,851 |
| Angel raw `tick_size` = NSE raw `BidIntrvl` (numeric comparison) | 2,851 / 2,851 |
| Duplicate Angel NSE token / symbol | 0 / 0 |
| Duplicate active NSE EQ token / symbol | 0 / 0 |

NSE has 1,256 additional active EQ symbols not present in the Angel `-EQ` subset. They remain exchange-only references and are not silently added to the broker universe.

Angel's file has no ISIN field, so ISIN-level reconciliation was not possible.

## 4. Tick field — correction and safe interpretation

The uploaded NSE MII CSV contains both `BidIntrvl` and `TickSz` columns. `TickSz` is blank on all 38,998 rows. `BidIntrvl` is populated and its numeric value matches Angel's `tick_size` for all 2,851 overlapping rows.

**This is a raw-field match, not proof of the unit or rupee value.**

The previously referenced NSE Master Data Technical Specification describes the separate `security.txt` master format, whose records are pipe-delimited. Its paise/divisor statement cannot, by itself, be carried over to this separate MII CSV's `BidIntrvl` field. The UTS implementation has therefore been corrected:
- no automatic `÷100` conversion remains;
- the parser requires an explicit source-specific tick decoder;
- raw numeric parsing is available for diagnostic cross-source comparison only;
- the raw `BidIntrvl` string is preserved;
- no decoded value is approved for risk sizing or order-price validation.

Source references:
- NSE MII dissemination circular: https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf
- NSE MII file-format standardization circular: https://nsearchives.nseindia.com/content/circulars/MSD57416.pdf
- Separate NSE Master Data Specification (not a direct MII CSV unit specification): https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_MasterData_Technical_Specifications.pdf

## 5. Trading/eligibility fields — preserve raw values

For the 2,851 Angel/NSE matches, the MII CSV contains these raw value distributions:

| MII field | Raw value | Count |
|---|---:|---:|
| `PrtdToTrad` | `0` | 2,632 |
| `PrtdToTrad` | `1` | 219 |
| `SctyStsNrmlMkt` | `6` | 2,522 |
| `SctyStsNrmlMkt` | `1` | 329 |
| `ElgbltyNrmlMkt` | `1` | 2,846 |
| `ElgbltyNrmlMkt` | `0` | 5 |

The parser preserves these values verbatim. It does not infer that a row is currently orderable from `SctySrs=EQ` or `DelFlg=N`, and it does not use a raw status flag as live order permission. The MII-specific field-value interpretation and current runtime eligibility gate must be verified before use.

## 6. Timestamp observation

The MII file's latest `UpdDt` values align with 23-Dec-2026 when interpreted using the 01-Jan-1980 epoch. This aligns with the date in the uploaded filename. The UTS parser keeps the record update timestamp as audit metadata only. This field is not the file's retrieval timestamp and cannot substitute for a download receipt.

The generic NSE Master Data Specification mentions the 1980 epoch, but the exact timestamp semantics for this MII CSV version remain subject to the MII-specific field specification.

## 7. Code and tests added

- `strategy/uts/cash_tick_decoder.py`: positive finite raw Decimal parser; no unit conversion.
- `strategy/uts/nse_cm_mii_master_parser.py`: bounded gzip/CSV parser; active EQ filtering; exact schema checks; duplicate token/symbol rejection; raw `BidIntrvl`, raw `TickSz`, permitted-to-trade, normal-market status and eligibility fields preserved. The uploaded `TickSz` column is blank throughout; the populated `BidIntrvl` remains raw and unit-unassigned.
- `strategy/uts/nse_cm_source_receipt.py`: user-upload manifest records byte identity without inventing origin; NSE source receipt requires official report page, exact listed-securities edition, HTTPS NSE URL, HTTP 200, response content type, length, hash, timestamp and independent approval.
- `tests/uts/test_cash_tick_decoder_and_nse_cm_parser.py`: raw tick preservation, no implicit units, gzip/schema/duplicate/flag/timestamp validation.
- `tests/uts/test_nse_cm_source_receipt.py`: upload-manifest integrity and source-receipt positive/negative tests.
- `tests/uts/test_angel_exchange_reconciliation.py`: NSE MII batch must carry receipt and parsed records must re-bind to the same raw payload during reconciliation.

The official NSE catalogue distinguishes “NSE Listed securities” from “NSE Listed and BSE Exclusive securities”; the filename alone does not encode the edition. The selected edition must be included in the receipt and independently approved:
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf
- https://www.nseindia.com/all-reports

Angel's official SmartAPI documentation lists the current `.angelone.in` URL in its endpoint table, while the displayed sample uses `.angelbroking.com`. The receipt must record the exact endpoint actually used and cannot be fabricated from the upload:
- https://smartapi.angelone.in/docs/Orders

## 8. Remaining approval gates

1. Angel upload has no verified HTTP response receipt (exact source URL, status, content type, retrieval time and length).
2. NSE upload has no verified source URL/response headers/retrieval time or independently confirmed report edition.
3. MII-specific tick-unit mapping for `BidIntrvl` remains unapproved; raw match is not a rupee tick-size approval.
4. MII trade-permission and market-status fields remain raw/uninterpreted in the UTS parser.
5. No raw file is embedded in Git; no broker login, live quote subscription, order placement, service restart or production deployment was performed.

**Decision:** Exact raw metadata overlap is verified offline. This stage does not authorize production contract catalog publication or live orders.


## UTS-04G follow-up (24-Dec-2026)

The unit question documented above was subsequently resolved for the **daily NSE CM MII full Security File and Angel NSE cash EQ feed only**. See `docs/UTS_04G_TICK_UNITS_AND_SOURCE_RECEIPTS.md`: the source-specific paise-to-INR decoders and offline exact cross-source checks now exist. This does not establish HTTP provenance for these uploaded files and does not approve a production catalogue or live orders.
