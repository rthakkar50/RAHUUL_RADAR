# UTS-04N — Paytm-native security master pivot

**Date:** 26-Dec-2026  
**Branch:** `uts-04m-paytm-native-master`  
**Decision:** Paytm Money remains the primary broker and primary broker-specific instrument/security-ID authority for Paytm execution paths. Angel One is not replacing Paytm. NSE public archive acquisition is not part of this path.

## 1. Why this pivot

The current Paytm market-data provider in `market/paytm_provider.py` resolves `symbol -> security_id` by delegating to `DhanProvider._load_instruments(self)`. That downloads Dhan's scrip master and populates the Paytm provider's symbol mapping with Dhan security IDs. This is not a Paytm-origin security master and can create a broker-ID provenance mismatch.

The Paytm order route expects Paytm's own `security_id`. Therefore the Dhan-derived mapping must not be represented as Paytm-native contract identity.

## 2. Verified Paytm-native capability

Paytm Money's official Python SDK repository (`paytmmoney/pyPMClient`) documents:

- `pm.security_master(file_name)` as the method to fetch a security master.
- The response is returned as CSV text (also stated by Paytm's official Java SDK README).
- The official Python SDK route map identifies the endpoint as `GET https://developer.paytmmoney.com/data/v1/scrips/{file_name}`.
- The official SDK's route configuration lists no JWT-token requirement for the `security_master` route; the exact current access/auth behavior should still be confirmed in the connected Paytm developer app before production use.

Primary references:
- Official Paytm Money Python SDK: https://github.com/paytmmoney/pyPMClient
- SDK method: https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/pmClient.py
- SDK route mapping: https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/constants.py
- SDK response handling: https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/apiService.py
- Official Paytm Money Java SDK, which explicitly says the security-master response is CSV: https://github.com/paytmmoney/javaPMClient
- Paytm Money product/API overview: https://www.paytmmoney.com/products

The official SDK points to a separate developer documentation page for the supported `file_name` values. That page redirects to the Paytm developer login in this research session. **No filename is guessed here.** Supported file names must be copied from the developer portal/API documentation for the active app.

## 3. Target RAHUUL_RADAR architecture

1. **Paytm-native master** supplies Paytm's own exchange/segment/symbol/security-ID contract keys for Paytm quotes, WebSocket subscriptions and Paytm order routing.
2. **Paytm live quote / WebSocket / order APIs** remain the broker routes already used by the project.
3. `MarketDataManager` remains the single gateway. Its existing Paytm-first routing is preserved.
4. Yahoo Finance remains a separate historical-data fallback where current routing already specifies it; Yahoo symbols/prices are never used as Paytm order security IDs.
5. Dhan's own master remains scoped to Dhan only. Do not pass Dhan security IDs into Paytm requests.
6. Angel One may be retained as an optional independent reference/audit source in a separate adapter, but it is not the primary provider and is not required for this Paytm path.

## 4. Evidence and ingestion gates before provider code is changed

The exact Paytm file names and CSV schema are not yet independently captured. Before wiring the result to `PaytmMoneyProvider._load_instruments()`, obtain a controlled Paytm-native capture:

- Exact supported `file_name` value(s) from the authenticated Paytm developer docs.
- Exact HTTP status, final URL, Content-Type, Content-Length, retrieval timestamp, raw bytes and SHA-256.
- Original CSV header and a small, redacted sample of representative NSE equity, NSE index and (where needed) NSE derivative rows. Do not include tokens or credentials.
- Confirm exchange, segment, instrument, symbol, security_id, expiry, strike, option type, lot-size and tick-size columns that actually exist in the returned file.
- Confirm numeric units and meaning from Paytm's own docs; do not infer tick units, lot multipliers or expiry interpretation from column names alone.
- Verify symbol and exchange uniqueness, duplicate keys, invalid IDs, blank rows and exact CSV encoding/dialect.
- Bind the normalized mapping to the exact captured bytes/receipt; a hash alone is not source authentication.
- Confirm the supported `file_name` covers each required segment. Do not assume one filename contains all exchanges/instruments.

No endpoint request is made in CI or from this GitHub research task. No API credentials or tokens are placed in the repository.

## 5. Implementation plan — one module at a time

**Step A — Paytm master capture and parser (offline-first):**
- Add a Paytm-specific source adapter using the documented Paytm Security Master endpoint and configured, documented `file_name`.
- Capture raw CSV bytes and receipt before parsing.
- Add a strict parser only after the actual header/schema is known.
- Keep raw Paytm security IDs as strings; preserve exchange/segment as first-class key dimensions.
- Reject duplicate symbol/exchange/segment keys, duplicate security IDs where disallowed, missing identifiers and malformed rows.
- Do not invent lot-size or tick-size defaults.

**Step B — Paytm provider mapping:**
- Replace only the Dhan delegation inside `PaytmMoneyProvider._load_instruments()` with the validated Paytm-native mapping.
- Preserve Paytm API authentication, quote, WebSocket and order methods unchanged.
- Keep DhanProvider untouched.
- Unknown symbols must produce an explicit unresolved/unavailable result and must not be sent as a raw symbol string to a Paytm `security_id` field.
- Remove any silent Dhan fallback from the Paytm security-ID path.

**Step C — validation:**
- Unit tests against redacted real-schema samples plus synthetic negative fixtures.
- Verify exchange/segment-aware symbol resolution, Paytm security_id identity, duplicate rejection and cache freshness.
- Test a Paytm market-data quote lookup for a known symbol using a controlled read-only request once local authorized credentials are available.
- Test order-payload construction without submitting orders.
- Keep live order dispatch disabled throughout.

## 6. Current status and non-goals

| Area | Current state |
|---|---|
| Primary broker | **Paytm Money — retained** |
| Paytm order / market-data route | Existing code preserved |
| Paytm symbol-to-security-ID master | **Currently Dhan-derived — must be replaced** |
| Paytm official Security Master API | Verified to exist in official SDK; exact filename/schema pending |
| NSE archive ingestion | Not used in this Paytm path |
| Angel One | Optional only; not a replacement |
| Production catalogue approval | Not granted by this research note |
| Live order authorization | Unchanged / false in UTS gates |

This note records a provider-source pivot only. It does not change production code, credentials, tokens, broker connection state, order routing behavior or deployment.
