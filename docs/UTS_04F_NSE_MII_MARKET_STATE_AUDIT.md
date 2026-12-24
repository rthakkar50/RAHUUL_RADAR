# UTS-04F — NSE CM MII Market-State Field Audit

**Audit date:** 2026-12-24  
**Branch:** `dev`  
**Status:** SNAPSHOT FIELD INTERPRETATION IMPLEMENTED; LIVE ORDER AUTHORIZATION NOT IMPLEMENTED.

## 1. Official NSE market-state mapping

NSE's official CM Pre-open FAQ (version updated 26-Oct-2026) identifies the two normal-market fields in the MII CSV:

| MII field | CSV ISO tag | Values | Meaning |
|---|---|---|---|
| Field 19 | `SctyStsNrmlMkt` | 1 | Preopen only |
|  |  | 2 | Open |
|  |  | 3 | Suspended |
|  |  | 4 | Preopen extended |
|  |  | 5 | Stock Open With Market |
|  |  | 6 | Price Discovery (securities eligible in pre-open) |
| Field 20 | `ElgbltyNrmlMkt` | 0 | Not Eligible in Normal Market |
|  |  | 1 | Eligible in Normal Market |

Official NSE FAQ (Hindi translation; page notes technical translation caveat; values and ISO tags are visible in the table):
- https://nsearchives.nseindia.com/web/mediaattachment/2026-11/FAQs_on_Pre-open_Session_in_Equity_CM_Segment_Hindi_20261111114830.pdf

The FAQ says it summarizes the related circulars; circulars take precedence if there is a conflict. For this reason UTS treats these fields as snapshot descriptors only and does not authorize live orders from the FAQ mapping.

## 2. MII `PrtdToTrad` field

NSE Circular NSE/MSD/67344 dated 28-Mar-2025 maps:
- `NSE_CM_security_ddmmyyyy.csv.gz` field 17: `PrtdToTrad`;
- value `2`: BSE-listed / BSE-exclusive security;
- it is tradeable on NSE only upon invocation of the alternative trading venue mechanism.

Official circular:
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf

NSE's earlier Capital Market `security.gz` specification identifies the existing `PermittedToTrade` values as `0 = Listed` and `1 = Permitted to trade`. The 2025 circular extends the existing field with value `2` for BSE-listed securities and maps the MII CSV's field 17 to `PrtdToTrad`. UTS therefore labels:
- `0`: listed, not permitted to trade;
- `1`: permitted to trade (still subject to the normal-market status/eligibility flags and live broker/exchange checks);
- `2`: BSE-exclusive; only tradeable after alternative trading venue invocation.

Sources:
- https://nsearchives.nseindia.com/content/circulars/cmtr11581.htm
- https://nsearchives.nseindia.com/content/circulars/MSD67344.pdf

Even `PrtdToTrad=1` does not authorize a live order. The classifier deliberately returns `live_order_authorized=False` for every state.

## 3. Actual uploaded file distribution

Counts below are from the uploaded `NSE_CM_security_23122026.csv.gz` and are not generalized beyond that file.

### Active NSE EQ rows (`DelFlg=N`)

| Field | Raw value | Count |
|---|---:|---:|
| `PrtdToTrad` | `0` | 3,298 |
|  | `1` | 809 |
| `SctyStsNrmlMkt` | `1` | 1,581 |
|  | `3` | 4 |
|  | `6` | 2,522 |
| `ElgbltyNrmlMkt` | `0` | 1,261 |
|  | `1` | 2,846 |

### 2,851 Angel/NSE matched cash symbols

| Raw flags `PrtdToTrad / SctyStsNrmlMkt / ElgbltyNrmlMkt` | Count |
|---|---:|
| `0 / 6 / 1` | 2,303 |
| `0 / 1 / 1` | 324 |
| `1 / 6 / 1` | 219 |
| `0 / 1 / 0` | 5 |

No matched record in this uploaded file has status `2` (Open) or `5` (Stock Open With Market). Most are `6` (Price Discovery) or `1` (Preopen only), so it would be incorrect to label the entire daily file as immediately open for normal-market orders.

## 4. Implementation

Added `strategy/uts/nse_cm_market_state.py`:
- maps status codes 1–6 to descriptive states from NSE's Oct-2026 FAQ;
- maps the field-20 eligibility values 0/1 separately from status;
- maps `PrtdToTrad=0` to listed/not permitted, `1` to permitted-to-trade, and `2` to BSE-exclusive requiring alternate venue invocation;
- returns `live_order_authorized=False` for every record.

Tests: `tests/uts/test_nse_cm_market_state.py` covers all state values, separate status/eligibility dimensions, all three permitted-to-trade values, and unknown/missing-field rejection.

## 5. Tick size remains unapproved

NSE's Capital Market Consolidated Circular dated 28-Apr-2026 (Part C, section 3.3) says applicable tick size is security-specific, reviewed monthly using the previous month's last trading-day close, and loaded from the security files including `NSE_CM_security_ddmmyyyy.csv.gz`. Its price-linked schedule for non-ETF EQ-series shares is:

| Reference security price | Tick size (₹) |
|---|---:|
| Below 250 | 0.01 |
| 250 to 1,000 | 0.05 |
| Above 1,000 to 5,000 | 0.10 |
| Above 5,000 to 10,000 | 0.50 |
| Above 10,000 to 20,000 | 1.00 |
| Above 20,000 | 5.00 |

The uploaded MII CSV's `TickSz` column is blank, and raw `BidIntrvl` matches Angel's raw `tick_size` for the 2,851 common symbols. The current circular does not define the numeric unit encoding of this MII CSV's `BidIntrvl` column in the cited section. Therefore no paise-to-rupee conversion is approved in UTS:
- https://avantiscdnprodstorage.blob.core.windows.net/legalupdatedocs/55296/NSE-issued-a-circular-regarding-the-Capital-Market-Consolidated-Circular-April282026.pdf
- https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf

## 6. Remaining live-order requirements

A daily MII snapshot is not an order authorization. Before any broker route could be enabled, UTS would still need:
1. independently verified source receipts and exact report edition;
2. approved MII `BidIntrvl` unit mapping and a source-specific Decimal tick decoder;
3. independently validated current trading permissions, including any venue invocation notice for BSE-exclusive securities;
4. real-time/session status from the broker/exchange route;
5. account/client entitlement and broker-side order validation.

**Decision:** The status/eligibility labels are now explicit in the offline audit layer. No order-routing permission or production catalog approval is granted.


## UTS-04G follow-up (24-Dec-2026)

The tick-unit question in section 5 was subsequently cross-checked for the daily MII full Security File and Angel NSE cash EQ records. The source-specific decoders are documented in `docs/UTS_04G_TICK_UNITS_AND_SOURCE_RECEIPTS.md`. This later work does not alter the market-state interpretation or grant live order permission; production catalogue approval remains blocked on source receipts and operational checks.
