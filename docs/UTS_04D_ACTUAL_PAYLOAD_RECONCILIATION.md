# UTS-04D — Actual Dual-Source Payload Reconciliation

**Audit date:** 2026-12-24  
**Repository:** `rthakkar50/RAHUUL_RADAR`  
**Branch:** `dev`  
**Status:** DATA RECONCILIATION PASS; SOURCE RECEIPT / PRODUCTION APPROVAL PENDING.

## 1. Original uploads inspected

The original uploaded bytes were read directly. Neither raw data file is copied into the repository; hashes below allow exact-byte identification.

| Source file | Compressed/original bytes | SHA-256 |
|---|---:|---|
| `OpenAPIScripMaster.json` | 40,395,007 | `84b2e9ea325ba69df549cc0907323664edb3029f19ef5c8d1febad46bdfce1e4` |
| `NSE_CM_security_23122026.csv.gz` | 1,301,025 | `eee557667c5ae90fd0e98eb411f719ebb04e840fd146ad576c29e82beb6542e6` |

NSE gzip decompressed to 11,694,771 bytes. Both files decoded successfully. Angel JSON contained no duplicate object keys.

## 2. Scope counts

| Dataset | Count |
|---|---:|
| Angel JSON records (all segments) | 172,010 |
| Angel `exch_seg=NSE` records | 10,293 |
| Angel NSE `-EQ` records accepted by the UTS cash scope | 2,851 |
| NSE MII CSV rows (all series) | 38,998 |
| NSE `SctySrs=EQ` rows | 4,580 |
| NSE EQ rows with `DelFlg=N` | 4,107 |
| NSE EQ rows with `DelFlg=Y` | 473 |

Angel NSE cash rows use a blank `instrumenttype` and `-EQ` symbol suffix in this payload. The existing Angel parser permits that documented/observed form.

## 3. Exact overlap results

All 2,851 Angel `-EQ` symbols were present in the NSE `EQ` series. No Angel `-EQ` symbol was missing from the NSE file.

| Comparison on 2,851 common symbols | Match |
|---|---:|
| Angel token = NSE `FinInstrmId` | 2,851 / 2,851 |
| Angel lot size = NSE `NewBrdLotQty` | 2,851 / 2,851 |
| Angel raw `tick_size` = NSE raw `BidIntrvl` (numeric comparison) | 2,851 / 2,851 |
| Duplicate Angel NSE token / symbol | 0 / 0 |
| Duplicate NSE EQ token / symbol | 0 / 0 |

NSE contains 1,256 additional active EQ symbols not present in the Angel `-EQ` subset. Those rows are retained as exchange-only reference coverage; they are not broker instruments and must not be silently added to the Angel universe.

Angel has no ISIN field in this payload, so ISIN-level reconciliation was not possible.

## 4. Tick-size field and unit decision

The uploaded NSE CSV has a `TickSz` column, but it is blank on all 38,998 rows. Its `BidIntrvl` column is populated and its values match Angel's `tick_size` exactly for all 2,851 overlapping cash symbols.

The UTS cash decoder therefore reads the raw NSE MII `BidIntrvl` value and the matching Angel cash `tick_size` value as NSE CM paise units, then divides by 100 to store rupees. Examples:
- raw `1` → ₹0.01
- raw `5` → ₹0.05
- raw `50` → ₹0.50
- raw `500` → ₹5.00

This is scoped only to NSE cash equities. It must not be reused for NFO, CDS, MCX, or other segments. NSE's Master Data Specification states that cash-market price fields are in paise and must be divided by 100 to express rupees; it also describes Tick Size as a security-master field:
- https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_MasterData_Technical_Specifications.pdf (Version 1.5, 01-Jul-2024, Units and CM Security Master sections)
- https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf (daily MII security-file dissemination)
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf (NSE-listed vs NSE-listed-and-BSE-exclusive report editions)

## 5. NSE record timestamp validation

NSE's Master Data Specification defines time values as seconds from midnight 01-Jan-1980, not Unix epoch seconds. Applying that epoch correctly:
- 29,115 rows have `UpdDt` on 2026-12-23.
- The newest `UpdDt` is 2026-12-23 18:17:41 UTC.
- All 2,851 symbols in the Angel/NSE overlap have an NSE `UpdDt` on 2026-12-23.

This matches the date encoded in the NSE upload filename. The file is the 23-Dec-2026 reference; its retrieval time is not known from the uploaded bytes.

## 6. Code added

- `strategy/uts/cash_tick_decoder.py`: strict paise-to-rupee Decimal decoding for NSE cash ticks only.
- `strategy/uts/nse_cm_mii_master_parser.py`: bounded gzip/CSV parser; active EQ records only; validates required fields, tokens, symbol, board lot, BidIntrvl, record timestamp, duplicate active identities; preserves token, ISIN and NSE timestamp. It does not decide live trading eligibility.
- `tests/uts/test_cash_tick_decoder_and_nse_cm_parser.py`: positive/negative tests for units, gzip, schema, duplicates, deletion filtering and the 1980 epoch.

The parser does not filter by `PrtdToTrad` or market-status flags. Those fields are not used as live order permission. A security-master row alone does not authorize an order.

## 7. Remaining approval gates

The data comparison is a strong exact cross-source match, but a user-uploaded file does not contain HTTP status, response headers, retrieval timestamp or a cryptographically authenticated origin. Therefore:

1. An Angel `AngelMasterReceipt` cannot yet be created honestly from the JSON alone.
2. The NSE `ExchangeReferenceBatch` still needs independently verified source edition, source URL, retrieval timestamp and approval.
3. The existing approval callbacks must remain enforced before the reconciliation result can enter an approved catalogue.
4. No raw upload, broker login, live quote subscription, live order, service restart or production deployment was performed.

**Decision:** Offline parsing and 2,851-symbol metadata reconciliation are validated. Production contract-catalog approval remains blocked on source receipts and independent approval.
