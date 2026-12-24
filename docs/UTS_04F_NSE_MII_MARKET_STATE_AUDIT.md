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

The legacy `0/1` semantics are not promoted to a production order-permission rule by this stage. UTS preserves them as raw and reports routing semantics as unresolved. This avoids confusing an old, differently scoped security-file field definition with a complete modern MII authorization contract.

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
- recognizes `PrtdToTrad=2` as BSE-exclusive requiring alternate venue invocation;
- leaves `PrtdToTrad=0/1` routing semantics unresolved in this stage;
- returns `live_order_authorized=False` for every record.

Tests: `tests/uts/test_nse_cm_market_state.py` covers all state values, separate status/eligibility dimensions, BSE-exclusive value 2, unresolved 0/1 values, and unknown/missing-field rejection.

## 5. Tick size remains unapproved

NSE circular NSE/CMTR/67133 says applicable CM tick size is available in the security files and must be refreshed on the effective date. The circular also gives the price-linked tick-size schedule. The uploaded MII CSV's `TickSz` column is blank, and raw `BidIntrvl` matches Angel's raw `tick_size` for the 2,851 common symbols.

The circular does not, in the cited passages, specify the unit encoding for this MII CSV's `BidIntrvl` field. Accordingly, no paise-to-rupee conversion is approved in UTS:
- https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf

## 6. Remaining live-order requirements

A daily MII snapshot is not an order authorization. Before any broker route could be enabled, UTS would still need:
1. independently verified source receipts and exact report edition;
2. approved MII `BidIntrvl` unit mapping and a source-specific Decimal tick decoder;
3. independently validated current trading permissions, including any venue invocation notice for BSE-exclusive securities;
4. real-time/session status from the broker/exchange route;
5. account/client entitlement and broker-side order validation.

**Decision:** The status/eligibility labels are now explicit in the offline audit layer. No order-routing permission or production catalog approval is granted.
