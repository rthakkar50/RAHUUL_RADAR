# UTS-04G — NSE CM MII Tick Units and Source Receipt Audit

**Date:** 2026-12-24  
**Branch:** `dev`  
**Status:** SOURCE-SPECIFIC TICK CONVERSION IMPLEMENTED; FILES RECONCILED; SOURCE RECEIPTS STILL UNVERIFIED; PRODUCTION CATALOG BLOCKED.

## 1. Scope and key distinction

This stage concerns only:
- NSE Capital Market daily full MII Security File: `NSE_CM_security_ddmmyyyy.csv.gz`;
- Angel One instrument-master records with `exch_seg=NSE`, cash-equity symbol suffix `-EQ`, blank/approved cash `instrumenttype`, and empty expiry.

It does **not** define units for:
- NSE F&O / CDS / MCX contracts;
- Angel NFO / CDS / MCX / other segments;
- NSE real-time price-feed packets;
- NSE EOD incremental add/modify/delete packets;
- BSE instruments.

The same-looking tick-size field name does not imply the same unit across these different products.

## 2. Official NSE unit evidence

### 2.1 NSE Master Data Specification

NSE Data & Analytics, *NSE — Masters Data, Master Data Specification*, Version 1.5 dated 01-Jul-2024:
- Section 2.3, page 7: CM prices are denominated in paise; all CM price fields are divided by 100 to obtain INR.
- Section 3.1, pages 8–9: the Capital Market `security.txt` master contains a numeric `Tick Size` field described as “Tick size or Min spread size”.

Official source:
- https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_MasterData_Technical_Specifications.pdf

This is the NSE static full security-master unit specification. It is not a statement that all NSE feeds or all similarly named fields have the same unit.

### 2.2 Link to the daily MII Security File

NSE circular NSE/MSD/60315 dated 19-Jan-2024 identifies the daily CM instrument master as:
- file: `NSE_CM_security_ddmmyyyy.csv.gz`;
- display name: `CM - MII - Security File (.gz)`;
- website: https://www.nseindia.com/all-reports.

NSE circular NSE/MSD/57416 dated 04-Jul-2023 says the compressed MII files are the standardized MII-Member Interface files with ISO tags and references the standardization circulars NSE/MSD/54422, NSE/MSD/55276 and NSE/MSD/56654.

Official sources:
- https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf
- https://nsearchives.nseindia.com/content/circulars/MSD57416.pdf

The MII CSV's ISO field `BidIntrvl` is the populated tick/minimum-spread field in the uploaded CM security master. Its value is compared with the static CM Tick Size field semantics and the current CM tick-size schedule below.

### 2.3 Current CM tick-size schedule

NSE Capital Market Consolidated Circular NSE/CMTR/73927 dated 28-Apr-2026, section 3.3, states the current monthly price-linked schedule for the covered non-ETF equity series:

| Security reference price | Applicable tick size (₹) |
|---|---:|
| Below ₹250 | ₹0.01 |
| ₹250 to ₹1,000 | ₹0.05 |
| Above ₹1,000 to ₹5,000 | ₹0.10 |
| Above ₹5,000 to ₹10,000 | ₹0.50 |
| Above ₹10,000 to ₹20,000 | ₹1.00 |
| Above ₹20,000 | ₹5.00 |

It also says the Exchange reviews a security's tick size monthly using the closing price on the last trading day of the prior month, and says the applicable tick is available in the security files including `NSE_CM_security_ddmmyyyy.csv.gz`.

Official circular:
- https://avantiscdnprodstorage.blob.core.windows.net/legalupdatedocs/55296/NSE-issued-a-circular-regarding-the-Capital-Market-Consolidated-Circular-April282026.pdf

The schedule is a cross-check, not a replacement for the per-security master value. Special series, ETFs, block-trading or other product-specific rules must follow their own applicable provisions.

## 3. Why the decoder is source-specific

NSE Market Feed — CM L1/L2/L3 Specification v1.31 (13-Jun-2025), FAQ 6, distinguishes two packet-feed channels:
- BOD real-time CT master-information packet carries tick size in paise;
- EOD master addition/modification/deletion packet carries tick size in INR.

This FAQ is specifically about those packet types, not the daily downloadable static MII CSV. It is included here to prevent accidental reuse of a static-MII decoder for a different feed format. A generic function named merely `decode_tick` would therefore be unsafe across products. The UTS functions explicitly identify their source and scope:
- `decode_nse_mii_bid_interval_paise`: daily NSE CM MII full Security File `BidIntrvl` to INR;
- `decode_angel_nse_cash_tick_paise`: Angel NSE cash `-EQ` `tick_size` to INR, cross-checked against the MII field;
- `parse_raw_tick_decimal`: positive finite raw-number parser that assigns no unit.

Official sources:
- https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Real%20time-CM-L1L2L3-V1.31_0.pdf (FAQ 6, printed page 50; BOD CT paise vs EOD incremental INR)
- https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf (daily MII product dissemination)
- https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_MasterData_Technical_Specifications.pdf (static master CM units and Tick Size field)

UTS does not reuse the daily MII decoder for incremental EOD packets or BOD market-feed packets.

## 4. Actual uploaded-file evidence

### 4.1 File identity

| Upload | Bytes | SHA-256 |
|---|---:|---|
| `OpenAPIScripMaster.json` | 40,395,007 | `84b2e9ea325ba69df549cc0907323664edb3029f19ef5c8d1febad46bdfce1e4` |
| `NSE_CM_security_23122026.csv.gz` | 1,301,025 | `eee557667c5ae90fd0e98eb411f719ebb04e840fd146ad576c29e82beb6542e6` |

The NSE gzip expands to 11,694,771 bytes. It has `BidIntrvl` and `TickSz` headers; `TickSz` is blank for all 38,998 rows. `BidIntrvl` is populated.

### 4.2 Populated raw tick values

| Raw tick number (paise) | NSE active EQ records | Angel NSE cash `-EQ` records |
|---:|---:|---:|
| 1 | 2,818 | 1,643 |
| 5 | 842 | 772 |
| 10 | 377 | 367 |
| 50 | 39 | 39 |
| 100 | 18 | 18 |
| 500 | 13 | 12 |

The six raw values correspond to the exact current CM schedule after division by 100:
- `1` → ₹0.01
- `5` → ₹0.05
- `10` → ₹0.10
- `50` → ₹0.50
- `100` → ₹1.00
- `500` → ₹5.00

### 4.3 Cross-source reconciliation

The uploaded files contain 2,851 common Angel NSE cash `-EQ` symbols. For all 2,851:
- token equals NSE `FinInstrmId`;
- lot size equals NSE `NewBrdLotQty`;
- numeric Angel `tick_size` equals numeric NSE `BidIntrvl`;
- dividing both raw tick values by 100 yields the same INR Decimal tick.

This exact common-symbol agreement plus the NSE static CM master unit definition and current CM schedule supports the NSE-cash-specific conversion implemented here. It does not establish the provenance of the uploaded bytes or authorise a production contract catalogue.

## 5. Angel source mapping

Angel's official SmartAPI documentation shows an instrument-master JSON example with an NSE cash `-EQ` record and the `tick_size` field. The user's uploaded 2,851 common cash records have exact numeric equality between this Angel field and NSE MII `BidIntrvl`.

Official Angel reference:
- https://smartapi.angelone.in/docs/Orders

The conversion is restricted to NSE cash `-EQ` records. Do not use the Angel cash decoder for NFO, CDS, MCX or any other segment.

## 6. Implementation and tests

Updated:
- `strategy/uts/cash_tick_decoder.py`: explicit NSE MII and Angel NSE cash paise-to-INR Decimal decoders, plus raw-only parser.
- `strategy/uts/nse_cm_source_receipt.py`: receipt-bound NSE acquisition now parses `BidIntrvl` through the source-specific INR decoder.
- `strategy/uts/angel_exchange_reconciliation.py`: dual-source reconciliation re-verifies both receipts and exact raw payloads, reparses both sources, checks raw symbol/token/lot/tick equality, checks the decoded INR ticks, and marks `tick_unit_mapping_crosschecked=True` (not production approval).
- `tests/uts/test_cash_tick_decoder_and_nse_cm_parser.py`: six tick-ladder conversion values and malformed tick tests.
- `tests/uts/test_nse_cm_source_receipt.py`: receipt-bound NSE MII parser expected INR value.
- `tests/uts/test_angel_exchange_reconciliation.py`: dual-source conversion and negative mismatched-tick tests.

The returned result still has `production_catalog_approved=False`. The field `tick_unit_mapping_crosschecked` means the source-specific mapping was checked in offline reconciliation; it is not production approval.

## 7. Source receipt acquisition result

The uploaded files do not contain HTTP status, response headers, exact retrieval timestamp or proof of the selected NSE report edition. The UTS upload manifest records byte length and SHA-256 only, with origin status `UNVERIFIED_USER_UPLOAD`.

A fresh direct HTTPS acquisition attempt on 24-Dec-2026 from the isolated execution environment for both the pinned Angel URL and the dated NSE archive URL again failed at DNS resolution. No HTTP response, status, Content-Type, or retrieval timestamp was received. Accordingly:
- no network receipt was fabricated;
- both uploads remain unverified user uploads;
- the required NSE-listed-only edition has not been independently attested;
- production source approval remains blocked.

## 8. Non-goals and safety

No broker login, live quote subscription, live order, production catalogue publication, service restart or deployment occurred.

## 9. Latest CI ledger

- Run 51608912287 (run 169), covering the initial source-specific decoder and six-value tick tests: **SUCCESS** (Python and Flutter).
- Run 51609776552 (run 177), covering the latest receipt timestamp binding and raw tick mismatch negative test: in progress at the time of this report update. The final result must be confirmed before the stage is marked fully validated.

## 10. Remaining approval

**Decision:** The NSE CM cash tick unit mapping is cross-checked for the static daily MII cash security master and Angel NSE cash-equity source, using the official CM unit specification, current tick schedule, actual raw-field distributions, and exact 2,851-symbol data match. This is limited to offline cash-equity parsing and is not a universal feed-unit rule.

Actual file provenance, HTTP receipts, and the required NSE Listed-only edition remain unverified. Production contract-catalog publication and live-order approval remain blocked.


## UTS-04H follow-up (24-Dec-2026)

The source unit mapping above is unchanged. UTS-04H adds the fail-closed HTTPS capture utility, strict HTTP receipt fields, the selected NSE-listed-only edition gate, sidecar loading and mocked network tests. Live source binaries could not be fetched from the isolated execution environment because DNS resolution failed. See `docs/UTS_04H_AUTHENTICATED_SOURCE_ACQUISITION.md`; no production approval is implied.
