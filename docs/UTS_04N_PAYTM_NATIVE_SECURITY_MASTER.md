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

An independent cross-check in Paytm's official Java SDK confirms the same behavior:
- `README.MD` documents `pmClient.getSecurityMaster("fileName")` and explicitly describes a CSV-format response.
- `ApiConstants.SECURITY_MASTER_ENDPOINT` is `API_HOST + "/data/v1/scrips/"`.
- `AccountServiceImpl.getSecurityMaster(fileName)` makes a GET and returns the response body as `String` without passing a `SessionManager` or JWT.
- The Java SDK's `ApiUtils.getHttpEntity()` sends the `openapi-client-src` header and `application/octet-stream` content type, without an `x-jwt-token` header.

Primary Java SDK source:
- https://github.com/paytmmoney/javaPMClient/blob/master/README.MD
- https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/constant/ApiConstants.java
- https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/service/impl/AccountServiceImpl.java
- https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/util/ApiUtils.java

Both official SDKs therefore configure the Security Master call without a JWT header. This proves how the published SDKs make the request; it does not guarantee that every account/network has endpoint entitlement or that no server-side access control exists. The authenticated developer portal is still the only authoritative source for the supported filenames and any account-specific access conditions.

## 3. Target RAHUUL_RADAR architecture

1. **Paytm-native master** supplies Paytm's own exchange/segment/symbol/security-ID contract keys for Paytm quotes, WebSocket subscriptions and Paytm order routing.
2. **Paytm live quote / WebSocket / order APIs** remain the broker routes already used by the project.
3. `MarketDataManager` remains the single gateway. Its existing Paytm-first routing is preserved.
4. Yahoo Finance remains a separate historical-data fallback where current routing already specifies it; Yahoo symbols/prices are never used as Paytm order security IDs.
5. Dhan's own master remains scoped to Dhan only. Do not pass Dhan security IDs into Paytm requests.
6. Angel One may be retained as an optional independent reference/audit source in a separate adapter, but it is not the primary provider and is not required for this Paytm path.

## 4. Evidence and ingestion gates before provider code is changed

At the time this plan was first written, the exact Paytm file names and CSV schema had not been captured. A user-side candidate capture and an initial offline profile are now documented in §§9–10. The original CSV and receipt still need independent review before wiring anything to `PaytmMoneyProvider._load_instruments()`. The remaining ingestion gates are:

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
| Paytm official Security Master API | Official SDK capability verified; user-side candidate `security_master.csv` fetch succeeded; authenticated supported filename list and some field semantics remain pending |
| NSE archive ingestion | Not used in this Paytm path |
| Angel One | Optional only; not a replacement |
| Production catalogue approval | Not granted by this research note |
| Live order authorization | Unchanged / false in UTS gates |

This note records a provider-source pivot only. It does not change production code, credentials, tokens, broker connection state, order routing behavior or deployment.


## 7. Implemented capture boundary on this PR branch

Added:
- `strategy/uts/paytm_security_master_capture.py`
- `scripts/uts_capture_paytm_master.py`
- `tests/uts/test_paytm_security_master_capture.py`

The capture CLI requires both `--file-name` and `--out-dir`; there is deliberately no default filename. It mirrors the public Paytm Python SDK's route behavior for this endpoint: HTTPS GET to `/data/v1/scrips/{file_name}`, the SDK's `Content-Type: application/json` and `openapi-client-src: sdk` headers, and no JWT header. The SDK's `security_master` route has an empty token-requirement set and returns response text. The utility does not load or transmit any configured credentials.

The capture utility:
- restricts the file name to one path segment and validates same-host HTTPS redirects;
- verifies HTTP 200, final URL, content type, content length (when supplied), response-size bounds, and CSV UTF-8/structure;
- retains the exact original bytes, retrieval time, SHA-256, response metadata, generic CSV header and data-row count;
- stores a sidecar explicitly marked `PENDING_INDEPENDENT_REVIEW` and `TLS_TRANSPORT_OBSERVED_NOT_INDEPENDENTLY_APPROVED`;
- refuses overwrites and verifies byte/sidecar consistency when reloading.

It intentionally does **not** assign meaning to column names, convert tick units, assume a file contains all segments, approve source provenance, publish an execution catalogue, or change `PaytmMoneyProvider`. The exact supported `file_name` still must be selected from the Paytm developer portal before running the capture command. The portal page redirects to developer login in the current research session; a filename must not be guessed.

Example (replace the placeholder with the exact file name from the Paytm developer portal):

```bash
PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_capture_paytm_master.py \
  --file-name "<EXACT_PAYTM_DOCUMENTED_FILE_NAME>" \
  --out-dir "$PWD/uts-capture/paytm-master"
```

CI uses synthetic response fixtures only; no Paytm endpoint is contacted by GitHub Actions. Live source acquisition and integration into Paytm's production/security-ID resolver remain separate gates.


## 8. Candidate filename discovered from an independent example (not official confirmation)

An independent Paytm integration article dated 13-Jul-2023 uses the exact public URL:

`https://developer.paytmmoney.com/data/v1/scrips/security_master.csv`

It reads the response as CSV. Its code refers to `symbol`, `exchange`, and `security_id`. A second 30-Jun-2023 article uses the same candidate file but references `name` and `security_id` for option records. This disagreement is a reason **not** to lock in a parser from tutorial snippets. The examples make `security_master.csv` a concrete **candidate to test**, not a confirmed current filename or schema. Neither article is Paytm documentation and both may be stale:
- https://tutlogic.com/how-to-fetch-real-time-stock-data-from-paytm-money-in-python/
- https://tutlogic.com/earn-money-with-option-trading-strategy-using-paytmmoney-websocket-python-api/

The official Paytm SDK documentation still refers readers to the authenticated API-documentation page for supported filenames. That page currently redirects to the developer login. A direct request from the current research runtime also failed before HTTP because DNS could not resolve the host; this is an environment/network limitation, not evidence that the Paytm endpoint is down or that the filename is invalid.

For a controlled user-side read-only attempt, the capture CLI can now be run with the candidate explicitly (there is still no hard-coded default):

```bash
PYTHONPATH="$PWD" ./.venv/bin/python scripts/uts_capture_paytm_master.py \
  --file-name "security_master.csv" \
  --out-dir "$PWD/uts-capture/paytm-master" \
  --preview-rows 5
```

Use this only as a candidate when the authenticated Paytm portal does not show a different supported filename. The CLI prints at most five raw sample rows (adjust with `--preview-rows`, maximum 20) without converting values or assigning column meanings. A successful HTTP 200 and CSV response would confirm endpoint availability for that user-side capture, but would **not** by itself authenticate the schema or authorize it for live order routing. Keep the generated CSV and `.receipt.json` sidecar together; the sidecar will remain pending independent review. Upload both files for offline schema verification. Do not upload credentials, access tokens, or API secrets.


## 9. User-side Paytm Security Master capture — first successful response

On 26-Dec-2026, the user ran the capture CLI locally against the candidate filename `security_master.csv`. The terminal output reports:

| Receipt field | Observed value |
|---|---|
| HTTP status | `200` |
| Final URL | `https://developer.paytmmoney.com/data/v1/scrips/security_master.csv` |
| Retrieval timestamp | `2026-12-26T16:42:13.984429+00:00` |
| Byte length | `16387487` |
| SHA-256 | `068a8d5470f6d8fea442139d983672fafeebd7331cf013f786cab0df82c5ef75` |
| CSV data rows | `106899` |
| CSV columns | `14` |

Observed header order from the CLI:
`security_id,symbol,name,series,tick_size,lot_size,instrument_type,segment,exchange,upper_limit,lower_limit,expiry_date,strike_price,freeze_quantity`

The five preview records printed in the terminal are all BSE derivative/index-option examples. They are only the first five rows in the returned file and must **not** be treated as a representative summary of the full universe.

This is a successful user-side HTTPS/API capture observation. The raw CSV and receipt sidecar have not yet been uploaded into the PR review environment, so the bytes, full row-level content, group coverage, duplicate behavior, and schema edge cases have not yet been independently inspected here. The CLI's receipt status remains `PENDING_INDEPENDENT_REVIEW`. The user-provided SHA-256 is recorded to bind the next offline inspection to the exact capture.

**Next gate:** the exchange/segment/instrument profile has since been completed from user-shared terminal output, and a strict offline parser prototype has been added in §11. Upload the exact `security_master.csv` and `security_master.csv.receipt.json` for independent reproduction, then run the parser against those exact bytes and reconcile any edge cases. Only after that, and after confirming Paytm's supported filename/field semantics, consider the isolated provider-mapping change. Do not add the 16 MB live capture to Git. No provider/order implementation is approved by the capture or the user-side profile alone.

## 10. User-side offline profile of the captured CSV — 28-Dec-2026

The user executed a read-only Python profiling pass against the local captured CSV and shared its terminal output in this conversation. The raw CSV and receipt sidecar were **not** uploaded to this GitHub review environment. Accordingly, the following are recorded as user-side observations from that local file, not as an independently reproducible review of the raw bytes here.

Observed coverage:
- Total data rows: **106,899**.
- Exchange counts: NSE **94,692**; BSE **12,207**.
- Segment counts: D **97,948**; E **8,878**; blank **73**.
- Instrument types: OPTSTK **77,245**; OPTIDX **20,004**; ES **8,219**; FUTSTK **669**; ETF **659**; FUTIDX **30**; I **73**.

Observed blank-field pattern:
- Exactly **73** rows have all four of `symbol`, `segment`, `tick_size`, and `lot_size` blank.
- All 73 are labelled `instrument_type = I` and have `exchange = NSE`; sample names include NIFTY, BANKNIFTY and NIFTY index-family names.
- These records must not be rejected by a generic parser merely because tradable-contract fields are blank. They should remain a distinct index-record class until Paytm's field semantics and intended use are confirmed. This observation does not authorize treating those rows as tradable instruments.

Identity / duplicate observations:
- Eight duplicate `security_id` groups were reported. The displayed samples show the same raw ID reused across different `instrument_type` values (for example `ES` equity versus `I` index records), and in one sample across different exchanges. Therefore, `security_id` alone is not a safe global identity key.
- The candidate tuple `(exchange, instrument_type, security_id)` was complete for **all 106,899** rows and had **zero duplicate groups** in this captured snapshot. This is the strongest observed data-level candidate so far, not proof of Paytm's contractual uniqueness semantics across future master versions.
- The narrower tuple `(exchange, segment, security_id)` had 73 incomplete rows because the index records have blank segment. It must not be used as the only identity key for the entire file.
- **1,530** repeated `(exchange, segment, symbol)` groups were reported. Sample NIFTY option rows share a symbol string but have different `expiry_date` values. Therefore, symbol plus exchange/segment is not unique for derivatives.
- An exploratory, wider tuple `(exchange, segment, instrument_type, symbol, name, expiry_date, strike_price, series)` showed zero duplicates, but it includes descriptive fields such as `name`; it is not accepted as the canonical key.

Interpretation and remaining controls:
- Preserve all source identifiers and numeric/date cells as raw strings at ingestion; do not coerce IDs to integers or silently normalize blanks to defaults.
- Keep index-type rows distinct from executable equity/derivative contracts.
- Do not derive option type, tick-size units, lot multipliers, expiry normalization, or execution eligibility from names/column labels alone.
- The full raw row set and receipt still need to be made available for independent reproduction before the capture status can advance beyond pending review.
- Before changing `PaytmMoneyProvider`, confirm Paytm's supported-file and field semantics in the authenticated developer documentation, then implement and test one isolated Paytm parser module against redacted representative rows plus malformed/duplicate fixtures.
- No parser, provider mapping, order path, production catalogue, broker configuration, or deployment was changed by this profiling pass. Live order authorization remains false.

## 11. Offline-first parser boundary — 28-Dec-2026

Added a separate parser module and focused tests:
- `strategy/uts/paytm_security_master.py`
- `tests/uts/test_paytm_security_master.py`

Parser behavior:
- Requires the observed 14-column header set; missing or additional schema columns fail closed.
- Keeps all field values, including `security_id`, `tick_size`, `lot_size`, `expiry_date` and `strike_price`, as strings. It does not convert units or supply defaults.
- Requires `security_id`, `exchange` and `instrument_type` for every row.
- Allows the observed `instrument_type = I` index-reference rows to have blank `symbol`, `segment`, `tick_size` and `lot_size`; these rows are classified as `INDEX_REFERENCE`, not as execution-approved contracts.
- Requires `symbol`, `segment`, `tick_size` and `lot_size` for the other instrument types observed in this capture; exchange values are limited to observed `NSE`/`BSE`, and segment values to `E`/`D` for segment-bound rows. The observed `I` reference rows must retain a blank segment.
- Uses `(exchange, segment, instrument_type, security_id)` as the exact record identity. It also rejects duplicate `(exchange, segment, security_id)` routing tokens whenever `segment` is present, even across instrument types; blank-segment index-reference rows remain separately identified by type and security ID.
- Exposes exact exchange/segment/symbol lookup as a tuple of candidates. Repeated derivative symbols are retained as multiple candidates; optional expiry, strike, series and type filters narrow the result. The parser never chooses the first match silently.
- Exposes exact case-insensitive lookup of observed index-reference rows by their `name` field, with optional exchange scoping. It does not invent aliases for blank `symbol` values.
- Adds `resolve_unique_by_symbol()`: it raises for zero or multiple candidates and returns a row only when the supplied exchange/segment/type/expiry/strike/series filters yield exactly one match. It never chooses the first match or nearest expiry.
- Can bind a parse to a `PaytmSecurityMasterCapture`; the original bytes and receipt are verified before parsing.
- Every parsed catalogue explicitly remains `PENDING_INDEPENDENT_REVIEW`. Parsing raw bytes without a receipt sets source authentication to `SOURCE_NOT_AUTHENTICATED`; a receipt whose bytes/hash/CSV metadata verify is labelled `RECEIPT_INTEGRITY_VERIFIED_NOT_SOURCE_AUTHENTICATED`. The parser does not itself attest to a TLS handshake or independently authenticate Paytm as the source.

Validation boundary:
- The parser test module defines twenty-two focused synthetic scenarios, including all seven observed instrument types, cross-exchange/segment lookup, exact-name index-reference lookup, duplicate routing-token rejection, exchange/segment allowlists, unique symbol resolution, receipt-state assertions, and segment-scoped identity. All twenty-two passed in run `52300254351`: Python **3,389 passed, 1,243 warnings, 358 subtests passed**; Flutter static analysis and tests also passed.
- The capture suite defines nineteen scenarios, including two concurrent no-overwrite race tests. All nineteen passed in run `52301205974`: Python **3,391 passed, 1,243 warnings, 358 subtests passed**; Flutter static analysis and tests also passed.
- The original CSV and receipt were subsequently retrieved from the user's Library and independently checked for byte/hash/receipt integrity and full row-level structure. The exact repository parser has still not been executed against those bytes in the container because the raw GitHub host did not resolve. CI tests use synthetic fixtures; see §15 for the independent data audit.
- Paytm's authenticated Security Master API documentation remains login-gated in this research session. The official SDK confirms the `security_master(file_name)` call and documents a CSV response, but the supported filename/field semantics must still be confirmed in the developer portal. See the official [Python SDK](https://github.com/paytmmoney/pyPMClient) and [Java SDK](https://github.com/paytmmoney/javaPMClient). The API-doc link in the Java README redirects to login in this session.

**No provider integration in this step:** `PaytmMoneyProvider._load_instruments()` still uses the existing Dhan-derived mapping. No quote, WebSocket, authentication, order, production catalogue or deployment behavior was changed. The PR remains Draft; do not treat this parser as production-approved.

## 12. Public Paytm field-semantics cross-check

The public Paytm Money Position API documentation independently describes:
- `exchange` values as NSE/BSE;
- `segment` values `E` (Equity Cash) and `D` (Equity Derivative);
- `security_id` as the scrip identifier for NSE/BSE;
- `tick_size` as the minimum price increment;
- `lot_size` as the number of contracts in a derivative;
- `expiry_date`, `strike_price`, and `opt_type` as derivative contract fields;
- `instrument_type` examples `ES`, `ETF`, `FUTIDX`, `FUTSTK`, `OPTIDX`, and `OPTSTK`.

Reference: [Paytm Money — GET Position API](https://developer.paytmmoney.com/docs/api/position-api).

This is useful supporting documentation for the vocabulary, but it is **not** the Security Master endpoint's authoritative CSV schema/filename list. It does not explain the observed `I` rows with blank segments, does not confirm tick-size numeric scale or expiry timestamp timezone, and does not establish whether `(exchange, instrument_type, security_id)` is a contractual identity across snapshots. Those remain unapproved assumptions. The authenticated [Security Master API documentation](https://developer.paytmmoney.com/docs/api/security-master/) redirects to the developer login in this research session.

## 13. Provider migration acceptance boundary — read-only code audit

The existing Paytm provider has several concrete migration hazards:
- `PaytmMoneyProvider._load_instruments()` calls `DhanProvider._load_instruments(self)`, so the Paytm symbol map is populated from Dhan's instrument master rather than the Paytm CSV.
- `_get_security_id()` accepts numeric strings without catalogue validation, returns a hard-coded `_INDEX_SECURITY_IDS` value for selected index aliases, looks up the Dhan-derived class map, and returns the normalized input symbol when no mapping is found. A missing Paytm ID therefore does not fail closed at this helper boundary.
- The single-symbol live quote and volume paths build preferences as `NSE:{security_id}:INDEX` or `NSE:{security_id}:EQUITY`.
- `pre_cache()` derives a bare list of IDs from the same helper, passes that list to the WebSocket cache's `subscribe()`, and separately creates NSE-only `INDEX/EQUITY` REST preferences. The current `PaytmWebSocket._format_preference()` reconstructs preferences with `exchangeType: NSE` and only `INDEX/EQUITY`; it also rejects BSE-prefixed IDs. The adapter has static NSE index-ID classification and does not accept the segment/instrument type from the Security Master. This call boundary therefore cannot preserve the full catalogue identity tuple.
- The historical path calculates an ID only to classify a small set of index aliases, then sends a payload with hard-coded `exchange: NSE`, `instType: INDEX/ES` and the input trading symbol. It does not use the resolved Security Master record as a fully typed request descriptor.

Code references: [Dhan-derived load and permissive ID resolver](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_provider.py#L342-L367), [single-symbol live quote preferences](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_provider.py#L625-L632), [historical request construction](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_provider.py#L857-L872), [bulk REST and WebSocket pre-cache routing](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_provider.py#L1009-L1032), and [volume preference construction](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_provider.py#L1075-L1088). The separate [Paytm WebSocket preference adapter](https://github.com/rthakkar50/RAHUUL_RADAR/blob/uts-04m-paytm-native-master/market/paytm_websocket.py#L742-L830) is also hard-coded to NSE and INDEX/EQUITY and rejects BSE-prefixed IDs.

Provider migration must not be enabled until these acceptance conditions are met:
1. Independently reproduce the supplied raw CSV/receipt and parse every row with the repository parser.
2. Confirm the Security Master filename and field semantics with Paytm's authenticated developer documentation/support.
3. Confirm instrument-type/segment combinations, tick-size scale, lot-size semantics, expiry timezone/format, and option-right representation.
4. Resolve only exact `exchange + segment + instrument_type + symbol` records; derivatives additionally require exact expiry/strike (and option right once its field mapping is confirmed). Ambiguous, missing, or wrong-segment candidates must stop before REST or WebSocket requests.
5. Pass a typed resolved record (or equivalent immutable descriptor) carrying the exact exchange, segment, instrument type and security ID through quote, history and subscription boundaries; do not collapse the tuple to a bare ID and silently force BSE or derivatives into the current `NSE:EQUITY` preference.
6. Remove numeric-ID passthrough, static index-ID bypasses and raw-symbol fallbacks from executable routing; index-reference `I` rows remain non-executable.
7. Preserve existing tests and add regression coverage for NSE cash, BSE cash, index references, each derivative family, unresolved symbols, duplicate IDs, and cross-segment collisions.

**Current state:** this section is an audit/acceptance contract only. No provider code or order path has been modified.

## 14. Capture file-write race hardening

A read-only code audit found that the original capture saver used a preflight `exists()` check followed by `Path.replace()`. That sequence could overwrite a file created by another process after the check; the exception cleanup could also unlink final paths it did not own.

The saver now:
- creates a unique pair of temporary files for each invocation;
- atomically creates final paths using `os.link()`, which fails if a target already exists;
- removes only its own uniquely named temporary files on error;
- never unlinks final payload/receipt paths from an exception handler;
- fails closed on filesystems that do not support hard links rather than falling back to overwrite-capable replacement.

A race after the payload link but before receipt-link completion can leave a payload-only orphan. This is deliberate fail-safe behavior: it preserves all competing files and never labels a partial capture as complete. The caller receives the original error and must inspect/reconcile the orphan before retrying.

Two regression tests now simulate another process creating the receipt or payload between the preflight check and finalization. Both assert that the competing file is preserved and only this invocation's temporary files are removed.

## 15. Independent full-capture data audit — 28-Dec-2026

The original CSV and sidecar were retrieved from the user's Library (not added to Git). The offline audit read the exact bytes and checked SHA-256, byte length, Content-Length, row count, header order, row shape, required fields, instrument/segment combinations and duplicate identities. The receipt matches all 16,387,487 bytes, 106,899 rows and 14 columns; SHA-256 is `068a8d5470f6d8fea442139d983672fafeebd7331cf013f786cab0df82c5ef75`. Receipt status remains `PENDING_INDEPENDENT_REVIEW`; its source-authentication field remains `TLS_TRANSPORT_OBSERVED_NOT_INDEPENDENTLY_APPROVED`.

| Check | Observed |
|---|---:|
| Unique (exchange, segment, instrument_type, security_id) | 106,899 |
| Unique segment-bound (exchange, segment, security_id) | 106,826 |
| Index references | 73 |
| Repeated (exchange, segment, symbol) groups | 1,530 |
| Invalid positive tick/lot values | 0 |
| Invalid nonblank expiry/strike syntax | 0 |
| Option rows missing strike | 0 |
| Futures rows with nonblank strike | 0 |

All repeated symbol groups are OPTIDX: NSE D 880 and BSE D 650. Each group has distinct expiry timestamps; maximum group size is four. The wider snapshot key (exchange, segment, symbol, instrument_type, expiry_date, strike_price, series) had zero collisions among segment-bound records. This is a snapshot observation, not a Paytm contractual uniqueness guarantee. Index references comprise NSE 35 and BSE 38; one raw security ID occurs across the two exchanges.

Derivative expiry timestamps have two observed time values: 14:00:00 and 00:00:00. Their timezone and contractual meaning remain unconfirmed; retain raw strings and do not silently normalize them. Numeric syntax checks do not establish tick-size scale or lot-size semantics.

The exact parser and capture source files were fetched from PR head `8fdf7322366cd572643d682c2e325793db3b3c5e`; local Git blob hashes matched the GitHub file SHAs (`dfd9c9b9be3085c53fff85e57f835ef64cb8fa03` for the parser and `814595414235c72059d69c13c61edd345d5b213f` for capture). The exact `load_paytm_security_master_capture()` and `parse_paytm_security_master_capture()` functions were then executed together against the original CSV and receipt sidecar. Full-capture parser execution passed: 106,899 records; 106,899 identity-index entries; 103,452 symbol groups; 1,530 repeated symbol groups; 73 index-reference rows. Every repeated symbol group in this snapshot is OPTIDX. All 97,948 derivative rows have expiry values; all 97,249 option rows have strike values; the fully scoped derivative key including exact expiry and strike has zero collisions. A representative option resolves only with exact expiry/strike; missing scope is rejected, and `I` index references are rejected by the contract resolver.

The exact parser path closes the full-snapshot parser-execution gate for this captured file. It does not establish Paytm source authenticity or contractual schema semantics: catalogue approval remains `PENDING_INDEPENDENT_REVIEW`; `RECEIPT_INTEGRITY_VERIFIED_NOT_SOURCE_AUTHENTICATED` is only a byte/receipt integrity result. Supported filename/field semantics, expiry timezone meaning, tick-size scale, lot-size semantics and provider migration remain pending.


## 16. Strict unique-resolution gate — 30-Dec-2026

A read-only code review of the first unique-symbol resolver found that an option symbol could be resolved from a single row without requiring expiry/strike context. That behavior was too weak for derivatives: uniqueness of the symbol in one snapshot is not itself a complete contract identity.

The resolver now fails closed unless:
- `instrument_type` is explicitly supplied for every contract resolution;
- `FUTIDX` and `FUTSTK` resolutions include an exact source `expiry_date`;
- `OPTIDX` and `OPTSTK` resolutions include exact source `expiry_date` and `strike_price`;
- `I` index-reference rows are rejected by the executable-contract resolver;
- the scoped lookup returns exactly one candidate. Zero and multiple matches raise `PaytmSecurityMasterResolutionError`.

The generic `find_by_symbol()` API remains a multi-candidate inspection helper; it intentionally does not select a row. Explicit `ES` equity resolution remains supported when its instrument type, exchange and segment are supplied.

Regression coverage includes missing instrument type, missing option expiry, missing option strike, missing futures expiry, duplicate candidates after all required filters, index-reference rejection and a positive equity-resolution case.

Validation on PR head `afde0706814ff0f02c409954b8b695a0db1c9ec8`:
- GitHub Actions Python suite: **3,396 passed, 358 subtests passed**.
- Flutter suite: **512 tests passed**; static analysis passed.
- Python syntax/import and backend endpoint verification passed.

These tests validate the parser and resolver code; they do not approve the source or execution catalogue. The captured CSV/receipt remains `PENDING_INDEPENDENT_REVIEW`; the authenticated Paytm Security Master filename/field semantics are still an external gate. No `PaytmMoneyProvider` mapping, quote/WebSocket/order path, production configuration or deployment is changed by this resolver fix.


## 17. Malformed receipt metadata rejection — 30-Dec-2026

A follow-up audit found that a corrupted receipt sidecar could contain a non-string `final_url` or a non-string member in `redirect_chain`. Passing those values directly to `urlparse()` could leak a raw `TypeError` instead of a controlled receipt-validation failure.

The capture verifier now rejects a missing/empty/non-string `final_url` before parsing and rejects every missing/empty/non-string redirect entry before walking the chain. The sidecar loader wraps those validation failures as `PaytmSecurityMasterCaptureError`.

Two regression tests cover the direct verifier path and sidecar loading with malformed redirect/final URL values. Local tests against the exact fetched capture source also confirmed that a valid receipt still loads and that both malformed cases fail closed. This is capture metadata hardening only; it does not modify the parser's approval state, Paytm provider integration, or any order/production path.


## 18. Official SDK cross-check — 30-Dec-2026

The official Paytm Money Python and Java SDK source repositories were inspected read-only:

- Python `pyPMClient/pmClient/constants.py` configures `security_master` as `GET /data/v1/scrips/{file_name}` with an empty token-requirement set. Its `ApiService.api_call_helper()` returns `response.text` for this route, and its common request headers are `Content-Type: application/json` plus `openapi-client-src: sdk`.
- Java `ApiConstants.java` defines the same `https://developer.paytmmoney.com/data/v1/scrips/` base endpoint. `AccountServiceImpl.getSecurityMaster(fileName)` performs a GET without a session JWT, and `ApiUtils.getHttpEntity()` sets `Content-Type: application/octet-stream` plus `openapi-client-src: sdk`.
- Both SDK README files direct developers to the Paytm API documentation to obtain supported file names, but the public README does not enumerate those names. The authenticated developer-documentation route was not accessible for independent confirmation in this audit.

The capture utility follows the Python SDK request-header behavior and independently verifies the exact HTTPS host/path, response status, bytes, SHA-256 and CSV structure. The differing Content-Type values in the Python and Java SDK implementations are noted rather than silently normalized. Neither SDK source establishes the field contract of the observed CSV or independently confirms that `security_master.csv` is an officially supported filename for this particular API application. The official Python SDK README's WebSocket sample models each subscription as a structured preference with `actionType`, `modeType`, `scripType`, `exchangeType` and `scripId`, and lists OPTION/FUTURE/ETF in addition to INDEX/EQUITY; this is consistent with preserving a typed identity through the WebSocket boundary rather than collapsing to a bare ID. See the [official Python SDK WebSocket example](https://github.com/paytmmoney/pyPMClient#websocket-usage).

The exact filename and Security Master field semantics therefore remain an external Paytm documentation/support confirmation gate. The 13-Jul-2023 third-party tutorial that uses `security_master.csv` is only corroborating historical example code, not authoritative provider documentation. No authentication, provider mapping, quote/WebSocket/order path, production configuration or deployment was changed by this SDK audit.

References:
- [Official Python SDK route and request/response handling](https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/constants.py)
- [Official Python SDK HTTP behavior](https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/apiService.py)
- [Official Java SDK endpoint constants](https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/constant/ApiConstants.java)
- [Official Java SDK Security Master method](https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/service/impl/AccountServiceImpl.java)
- [Official Java SDK request headers](https://github.com/paytmmoney/javaPMClient/blob/master/src/main/java/com/paytmmoney/equities/pmclient/util/ApiUtils.java)
- [Official API landing page](https://developer.paytmmoney.com/)
- [Third-party historical example (not authoritative)](https://tutlogic.com/how-to-fetch-real-time-stock-data-from-paytm-money-in-python/)


## 19. Duplicate security_id across equity and index-reference namespaces — 30-Dec-2026

A focused raw-catalogue audit expanded the eight repeated `security_id` groups. Every repeated ID in this capture is shared between an `ES` equity contract candidate and an `I` index-reference row; seven pairs are NSE and one pair crosses NSE/BSE:

| `security_id` | Segment-bound ES equity contract candidate | Non-executable index-reference row |
|---:|---|---|
| `13` | NSE / E / ES — `ABB` | NSE / blank segment / I — `NIFTY` |
| `25` | NSE / E / ES — `ADANIENT` | NSE / blank segment / I — `BANKNIFTY` |
| `19` | NSE / E / ES — `STYRENIX` | NSE / blank segment / I — `NIFTY 500` |
| `17` | NSE / E / ES — `GATECHDVR` | NSE / blank segment / I — `NIFTY 100` |
| `445` | NSE / E / ES — `5PAISA` | NSE / blank segment / I — `NIFTY IND DIGITAL` |
| `34` | NSE / E / ES — `ADOR` | NSE / blank segment / I — `NIFTY REALTY` |
| `3` | NSE / E / ES — `GOLDSTAR` | NSE / blank segment / I — `NIFTY SMALLCAP 250` |
| `79` | NSE / E / ES — `ALEMBICLTD` | BSE / blank segment / I — `REALTY` |

This does **not** show duplicate executable contract routing tokens: the parser's full identity `(exchange, segment, instrument_type, security_id)` distinguishes these rows. The `I` records are non-orderable index references, but they may still be valid market-data subscriptions (for example, the NIFTY/BANKNIFTY indices); they must be rejected for contract/order resolution without being confused with an equity quote. It proves that bare `security_id` is not a sufficient classification key even within one exchange: `13` and `25` are both actual NSE equity IDs and NSE index-reference IDs in this same snapshot.

The current legacy `PaytmMoneyProvider.get_last_price()`, `get_volume()` and bulk `pre_cache()` classify IDs `13` and `25` as `INDEX` via static ID membership. `PaytmWebSocket._format_preference()` uses the same static NSE index-ID classification. Therefore, after a Paytm-native resolver returns the catalogue ID for `ABB` (`13`) or `ADANIENT` (`25`), passing only that ID to the current provider/WebSocket helper can construct an `INDEX` preference instead of an `EQUITY` preference. This is a concrete symbol/type misclassification risk, not merely a theoretical collision. The risk reaches the returned price, not only the subscription request: `PaytmMoneyProvider.get_last_price(symbol)` resolves the symbol to a bare `security_id`, then reads both `get_cached_tick_metadata(security_id)` and `get_cached_ltp(security_id)`. If ID `13` currently contains the `NIFTY` index observation, a call for `ABB` can accept that same cached value as a Paytm WebSocket quote for ABB; ID `25` creates the equivalent `ADANIENT`/`BANKNIFTY` risk. `MarketDataManager.get_last_price()` delegates to the Paytm provider, so the wrong observation can be returned under the caller's equity symbol. The same bare-ID cache issue applies to volume.

The WebSocket tick, volume and metadata caches are also keyed by bare `security_id`; `_rest_cache` uses the same key. This means the same ID's `EQUITY` and `INDEX` streams cannot safely coexist in those caches. The eventual provider integration must carry a typed descriptor (exchange, segment, instrument type, security ID) through preference construction and cache identity; an appropriate composite cache key must distinguish at least exchange, segment, scrip type and ID. Index-reference rows may be used for market data with the correct index preference, but must remain blocked from order/contract resolution. Static ID-to-type inference must be removed from the executable path. Required regression cases include `ABB` (13) and `ADANIENT` (25) resolving to NSE `ES`/`EQUITY`, while `NIFTY` (13) and `BANKNIFTY` (25) remain `I` index references and are rejected by the contract resolver.

This section documents a migration blocker only. No Paytm provider, WebSocket, cache or order-path code was changed in this PR.


## 20. Official WebSocket preference contract vs current adapter — 30-Dec-2026

The official Paytm Python SDK README provides two additional direct references:

1. Its Security Master section says supported file names are listed in the [Paytm Security Master API documentation](https://developer.paytmmoney.com/docs/api/security-master/). The README intentionally passes a caller-supplied `file_name`; it does not publish the supported filename list itself. The deep link was not independently accessible in this audit session, so the supported filename is still not contractually confirmed here.
2. Its WebSocket usage example defines structured preferences with `actionType`, `modeType`, `scripType`, `exchangeType` and `scripId`. The example explicitly lists `scripType` values `ETF`, `FUTURE`, `INDEX`, `OPTION`, `EQUITY`, and `exchangeType` values `BSE`, `NSE`. The official SDK `WebSocketClient.subscribe(preferences)` sends this preferences array as JSON.

The current RAHUUL_RADAR adapter is narrower:
- `PaytmLiveBroadcast._format_preference()` accepts only a bare security ID, infers `INDEX` from a static NSE ID list and otherwise emits `EQUITY`; it hard-codes `exchangeType: NSE` and rejects BSE-prefixed IDs.
- `subscribe()` / `unsubscribe()` store bare ID strings in `subscribed_instruments`, so type and exchange are lost before subscription restoration and de-duplication.
- `MarketDataManager._resolve_paytm_security_ids()` also converts each input to a numeric string and de-duplicates by that bare ID before calling `ws_cache.subscribe()`. Thus distinct symbols such as `ABB` and `NIFTY` can collapse to one `13` before the WebSocket adapter sees either symbol or type.
- `_send_subscription()` reconstructs preferences from those bare IDs; it cannot preserve a resolved Security Master record's exchange, segment or instrument type.
- The binary parser currently documents and handles LTP modes 61 (equity-style) and 64 (index) and skips recognized Quote/Full modes. This is compatible with the adapter's current `modeType: LTP`, but it is not evidence of support for additional `scripType` values or a complete F&O subscription contract.

Consequently, the future adapter contract must accept an explicit typed preference descriptor rather than infer from `security_id`. It must preserve the supported Paytm `scripType` and `exchangeType` for each subscription, maintain subscription identity across reconnects, and use a composite cache key that distinguishes at least exchange, scrip type and security ID (plus segment where the verified contract requires it). Add isolated tests for NSE/BSE × EQUITY/INDEX/ETF/FUTURE/OPTION preference serialization, unsupported/unknown combinations failing closed, subscription deduplication that does not collapse different types sharing the same ID, reconnect restoration of typed preferences, and tick-cache separation for `ABB`/`NIFTY` sharing ID 13 and `ADANIENT`/`BANKNIFTY` sharing ID 25. Do not enable unverified F&O/ETF subscriptions merely because the generic SDK example lists the type; confirm the Security Master field mapping and live-data eligibility with Paytm first.

The official Paytm Open API landing page says integration queries can be sent to `openapi.care@paytmmoney.com`; that is the current vendor-confirmation route available from the public page. No support request was sent by this audit. No provider, WebSocket, cache, quote/order path or production configuration was changed.

References:
- [Official Python SDK README — Security Master and WebSocket preference example](https://github.com/paytmmoney/pyPMClient/blob/master/README.md)
- [Official Python SDK WebSocket client](https://github.com/paytmmoney/pyPMClient/blob/master/pmClient/WebSocketClient.py)
- [Official Paytm Security Master file-name documentation deep link](https://developer.paytmmoney.com/docs/api/security-master/)
- [Official Paytm Open API landing page and developer support contact](https://developer.paytmmoney.com/)


## 21. Binary tick packet-kind loss at the WebSocket cache boundary — 30-Dec-2026

A read-only audit traced the official binary LTP frame through the current WebSocket decoder and cache:

- `parse_binary_packets()` distinguishes packet byte `61` (equity-style LTP) from `64` (index LTP). It uses that distinction to choose `last_trade_time` versus `last_update_time`, but does not retain the packet kind or a normalized `scrip_type` in the decoded tick dictionary.
- `_on_message()` receives those decoded dictionaries, extracts only `security_id`, and indexes `tick_cache`, `vol_cache` and `tick_metadata_cache` by the bare ID string. The metadata record carries `security_id`, price, source and timestamps, but not exchange, segment or scrip type.
- Thus the decoder observes an equity/index distinction and then discards it before the shared cache. For a duplicate ID such as `13` or `25`, two distinct typed streams cannot be reliably represented in the existing single-key cache. The same ID can be subscribed only once because `subscribed_instruments` is also a bare-ID set.

The future WebSocket adapter must preserve enough identity from both directions: typed outgoing preferences, reconnect state, packet-kind/type normalization, and a composite cache key. It must also confirm with Paytm whether every broadcast packet family provides enough information to map a tick back to the requested exchange/segment when the payload itself contains only `security_id` and packet-kind context. If a packet cannot be uniquely mapped to the active typed subscription registry, drop/quarantine it rather than writing it to a symbol cache. Add synthetic binary-frame regression tests for an equity packet and an index packet sharing ID `13`, and for `ADANIENT`/`BANKNIFTY` sharing ID `25`; verify that both typed observations remain distinct and do not overwrite one another. Do not assume that the binary packet's current byte code fully identifies the `scripType` of every ETF/FUTURE/OPTION stream; validate those mappings with Paytm before enabling them.

This is a code-audit finding and acceptance requirement only. No WebSocket decoder, subscription or cache code was modified.


## 22. Strict receipt row-count typing — 30-Dec-2026

The receipt verifier now requires `csv_row_count` to be an exact positive Python integer before comparing it with the structurally inspected CSV row count. This deliberately rejects booleans (`True == 1` in Python), floats and non-positive values that could otherwise pass a loose equality comparison or represent malformed sidecar metadata.

A regression test builds a valid one-row CSV capture, replaces the sidecar's integer row count with boolean `true`, and confirms that `verify_paytm_security_master_capture()` rejects it. This complements the malformed final-URL/redirect-entry tests in §17. The guard changes receipt metadata validation only; it does not change CSV parsing, source-authentication status, provider routing or order behavior. Full CI on code head `f2a7d2b7eb55b087e121fc1036482d71245a8826` passed: Python **3,405 passed, 1,292 warnings, 358 subtests passed**; Flutter **512 tests passed**, static analysis passed ([run 52709464834](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52709464834)).


## 23. Isolated typed-identity implementation boundary and regression plan — 30-Dec-2026

This section defines the typed-identity boundary and next implementation units. The first isolated scaffold is now committed in `market/paytm_identity.py`, with unit coverage in `tests/test_paytm_identity.py`. It is intentionally not imported or wired by MarketDataManager, PaytmMoneyProvider, PaytmWebSocket, order or production code.

### Canonical identity and explicit wire preference

The canonical local identity is the complete provider record key already implemented by `PaytmSecurityMasterRecord.identity_key`:

`(exchange, segment, instrument_type, security_id)`

Do not use `security_id` as a global primary key. Do not derive exchange, segment, instrument type or order eligibility from the numeric ID, symbol text, a legacy static ID list or WebSocket packet price data.

The runtime integration now has an isolated immutable descriptor at `market/paytm_identity.py`. `PaytmSecurityIdentity` carries the exact four source fields and exposes the composite key; `PaytmWebSocketPreference` requires an explicit exchange and SDK scrip type, validates the published exchange/scrip/mode/action enums, and serializes only the official wire fields. Local subscription identity retains segment and source instrument type. The module has no broker/network/cache/provider dependency and has not been imported into the legacy path. It deliberately has no `instrument_type -> scripType` mapping and no order-eligibility property. Parser records must be converted through one explicit adapter after vendor confirmation; do not duplicate normalization rules across MarketDataManager, PaytmMoneyProvider and PaytmWebSocket.

A separate outgoing WebSocket preference value should carry explicit `exchangeType`, `scripType`, `scripId` and the local canonical identity. Only the official wire fields are serialized to Paytm; segment and instrument type remain in the local registry/cache key even though the published SDK preference example does not show those fields. The mapping from CSV `instrument_type` to SDK `scripType` must be a reviewed, explicit table based on Paytm's written field contract. Until that contract is received, no automatic mapping such as `ES -> EQUITY`, `OPTIDX -> OPTION` or `FUTSTK -> FUTURE` is authorized for live subscriptions. The API's generic supported preference names alone do not prove the CSV mapping or a given account's market-data entitlement.

### Module-by-module implementation order

1. **Identity descriptor and mapper (scaffold committed; mapping still pending).** The pure value objects now validate the exact identity fields, expose an immutable composite key, validate explicit SDK preference enums and preserve raw security IDs. The `PaytmSecurityMasterRecord` adapter remains pending vendor confirmation and must not mark the record live-executable.
2. **MarketDataManager boundary.** Change the future resolver contract to return typed descriptors rather than numeric strings. De-duplicate by the complete composite key. Keep unresolved and ambiguous symbols out of subscription batches. Do not convert a failed resolution back to the input symbol or a guessed ID.
3. **PaytmMoneyProvider boundary.** Add one typed instrument-resolution path and use it consistently for single LTP, volume, bulk `pre_cache`, historical-data request construction and WebSocket cache lookup. Retire numeric-ID passthrough, static index-ID bypass and raw-symbol fallback from executable provider routing only after caller migration and compatibility tests are complete. Keep the legacy path available behind the existing behavior until the new path is fully validated; do not silently change current routing during the identity-scaffold step.
4. **WebSocket preference and subscription registry.** Accept typed preferences; serialize exact explicit `exchangeType` and `scripType`; store and de-duplicate subscription objects by canonical identity rather than bare ID; restore the same typed objects after reconnect. Do not reconstruct a subscription from an ID string. Legacy string subscription behavior must remain unchanged until all callers are moved and regression tests are green.
5. **Binary tick association and cache.** Normalize the packet family (currently equity-LTP mode 61 versus index-LTP mode 64) into an explicit packet-kind field. Associate a tick with the active typed subscription registry only when the mapping is unique. Because the observed packet payload contains a security ID but not the full exchange/segment/type tuple, quarantine/drop a tick when multiple active descriptors remain possible; never guess. Use a composite cache key based on canonical identity, with packet/scrip type included where the verified provider contract requires it. LTP, volume, metadata, freshness and provenance must all use the same key.
6. **Order boundary remains separate.** Parser `CONTRACT_CANDIDATE` and WebSocket `tradable` values are not execution approvals. `I` index-reference rows may be eligible for index market data but must never resolve as an orderable contract. An independent vendor-confirmed execution eligibility policy must be implemented and tested separately before any order engine may consume catalogue records.

### Mandatory regression matrix before typed path can be enabled

- **Duplicate ID / different packet kind:** `ABB` (NSE/E/ES/13) and `NIFTY` (NSE/blank/I/13) may occupy separate market-data identities. Their subscriptions, LTP, volume, timestamps, metadata and cache entries must not overwrite each other. A request for ABB must never return NIFTY's cached value.
- **Second collision:** `ADANIENT` (NSE/E/ES/25) and `BANKNIFTY` (NSE/blank/I/25) must remain separate in resolution, preferences and cache lookup.
- **Same ID across exchange:** include the observed NSE/BSE shared-ID case; exchange must remain part of the local identity and cache key. If the incoming packet cannot distinguish exchange and the active registry has more than one possible match, quarantine the tick.
- **Subscription lifecycle:** identical typed subscription is idempotent; same ID with different exchange/type/segment is not accidentally de-duplicated; unsubscribe removes only the exact typed key; reconnect restores the exact wire preferences.
- **Preference serialization:** verify approved NSE and BSE preferences and each vendor-confirmed `EQUITY/INDEX/ETF/FUTURE/OPTION` mapping. Unknown, unsupported or not-yet-approved combinations fail closed. Do not infer a scrip type from the ID.
- **Derivative scope:** cover `FUTIDX`, `FUTSTK`, `OPTIDX`, `OPTSTK` with exact expiry and strike/option-right scope as required by the confirmed field contract. Ambiguous, missing or malformed fields stop before REST/WS calls.
- **Data retrieval parity:** single quote, volume, bulk pre-cache, historical request and metadata freshness all use the same typed resolver result. A missing typed cache hit must fall back only to the existing explicitly configured provider path, not to a different instrument sharing a bare ID.
- **Binary decoder:** synthetic equity and index frames with the same numeric ID remain distinct. Unsupported packet kinds, unknown IDs and ambiguous subscription-registry matches do not update LTP, volume or timestamps.
- **Order separation:** index references are rejected by contract/order resolution even if they have valid market-data ticks. No parser status, SDK scrip type or packet `tradable` byte alone grants order eligibility.

### Release gates and compatibility policy

The typed path stays disabled until Paytm confirms, in writing, the supported Security Master filename, column semantics, exchange/segment/type values, CSV-to-WebSocket scrip-type mapping, packet-kind mapping and live-data eligibility for each instrument family. Existing tests and legacy behavior must remain green during the descriptor scaffold. Then migrate one module at a time, starting with the isolated descriptor and its tests, followed by MarketDataManager, provider, and WebSocket/cache. Run full Python/Flutter CI after every module. Use only mock/synthetic packet tests until a separately approved read-only/paper-market-data validation window is available. Live order routing, production config and deployment require a separate explicit acceptance gate and are outside this PR.

**Current disposition (updated 30-Dec-2026):** the isolated typed-identity scaffold is committed but dormant; no live caller uses it. Its dedicated tests and the full repository CI have passed on exact head `b29c152fc8308a473071e0db1111abe5b270a803` (Python 3,416 passed, 1,245 warnings, 358 subtests; Flutter 512 tests and static analysis passed; run [52715497155](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52715497155)). Provider/MarketDataManager/WebSocket integration remains a separate, gated follow-up and must not be mistaken for a vendor-confirmed schema or an authorization to enable Paytm-native live routing.


## 24. Official Python SDK source-level WebSocket and REST preference audit — 30-Dec-2026

A read-only source review of Paytm's official Python SDK was pinned to repository master commit `8f966de0becc55d0feb91fdea4123c6da7d667d7` (2024-07-16; PMClient 1.1.4). This supplements the README-level preference example without treating SDK wire syntax as a Security Master schema contract.

### Published WebSocket contract and behavior

The README's example preference is:

```json
{
  "actionType": "ADD",
  "modeType": "LTP",
  "scripType": "INDEX",
  "exchangeType": "NSE",
  "scripId": "13"
}
```

It documents action values `ADD/REMOVE`, modes `LTP/FULL/QUOTE`, scrip types `ETF/FUTURE/INDEX/OPTION/EQUITY`, and exchanges `BSE/NSE`. The example demonstrates an SDK-formatted INDEX preference for ID `13`; it does not identify the matching Security Master row, publish the CSV-to-scripType mapping, or prove that every type/exchange combination is enabled for every account. In the user's captured candidate snapshot, ID `13` also appears on both the NSE `ABB` equity row and the NSE `NIFTY` index-reference row, so the example is not a reason to classify every bare `13` as INDEX.

The pinned `pmClient/WebSocketClient.py` implementation establishes these additional facts:

- `subscribe(preferences)` sends `json.dumps(preferences)` when the socket is connected. It does not normalize a Security Master record, infer a scrip type, or maintain a typed subscription registry.
- `on_open()` invokes the caller-supplied open listener. The SDK reconnect path reconnects the socket; it does not retain and replay a prior preferences collection. The README's sample registers `subscribe(customerPreferences)` inside `on_open`. RAHUUL_RADAR must therefore own its typed desired-subscription registry and restore those exact preferences on every open/reconnect.
- `parse_binary()` dispatches packet bytes `61/62/63` to equity-style LTP/QUOTE/FULL parsers and `64/65/66` to index LTP/QUOTE/FULL parsers. The parser methods place a numeric `security_id` in the returned dictionary but do not retain the original packet-kind byte as a separate field. An adapter that needs packet-kind association must preserve it before this information is discarded.
- The SDK's current parser exposes `security_id` as an unpacked integer. The local Security Master identity must continue preserving the source ID as a string; any wire/decoder integer normalization belongs at a carefully tested adapter boundary, not in the canonical catalogue key.

### REST live-market-data preferences are a different wire shape

The same Python SDK's `get_live_market_data(mode_type, preferences)` documents a list of strings in `exchange:scrip_id:scrip_type` form and comma-joins them into the REST query parameter. This is distinct from the WebSocket JSON preference objects above. Do not reuse the WebSocket serializer for the REST API or assume the two interfaces have identical request semantics. The REST route in the pinned SDK is `/data/v1/price/live?mode={mode_type}&pref={preferences}`; its route configuration lists access-token and read-access-token requirements, while the Security Master route is separately configured with an empty required-token set in that SDK revision. Neither fact replaces verification of current developer-app entitlement or the authenticated developer documentation.

### Security Master mapping gap remains open

The SDK's `security_master(file_name)` method requires a non-empty caller-supplied filename and calls the `/data/v1/scrips/{file_name}` route. The README links to the separate Security Master API documentation for supported filenames. The reviewed SDK code does not provide an authoritative mapping from CSV `instrument_type` values (for example `ES`, `OPTIDX`, `FUTSTK`, or `I`) to WebSocket `scripType` values. It also does not define expiry, strike, lot/tick units, or live-data eligibility for the captured candidate CSV. Those remain written-vendor-confirmation gates.

Pinned official source references:
- [Python SDK README — Security Master and WebSocket example](https://github.com/paytmmoney/pyPMClient/blob/8f966de0becc55d0feb91fdea4123c6da7d667d7/README.md)
- [Python WebSocket client — subscribe, reconnect and binary parser](https://github.com/paytmmoney/pyPMClient/blob/8f966de0becc55d0feb91fdea4123c6da7d667d7/pmClient/WebSocketClient.py)
- [Python SDK API routes](https://github.com/paytmmoney/pyPMClient/blob/8f966de0becc55d0feb91fdea4123c6da7d667d7/pmClient/constants.py)
- [Python PMClient — Security Master and REST live-data preference construction](https://github.com/paytmmoney/pyPMClient/blob/8f966de0becc55d0feb91fdea4123c6da7d667d7/pmClient/pmClient.py)

This section is a source-level documentation update only. It does not change runtime code, enable additional subscription modes, authorize a mapping, or approve production/live-order routing.


## 25. MarketDataManager typed-identity migration boundary — 30-Dec-2026

A read-only source audit at PR head `3a0b1c8e4a0ae0de90db7017e561fba0ce34b62f` traced the current symbol-to-WebSocket subscription boundary through `MarketDataManager`, `PaytmMoneyProvider` and `PaytmWebSocket`. It confirms that the dormant typed-identity scaffold is not yet used by any live caller.

### Current MarketDataManager behavior

- `MarketDataManager._resolve_paytm_security_ids(symbols)` calls `PaytmMoneyProvider._get_security_id(symbol)`, converts the result to a string, keeps only digit-only values, then de-duplicates with a set keyed only by the numeric `security_id`.
- If the provider does not expose `_get_security_id`, the manager tries the original input string. Non-numeric symbols are then skipped. No exchange, segment, source instrument type or catalogue row survives this method.
- `subscribe(symbols)` and `unsubscribe(symbols)` filter the non-BSE symbol list, call that resolver and pass only `List[str]` IDs into `paytm.ws_cache.subscribe/unsubscribe`. Subscription and removal therefore cannot distinguish two symbols that share an ID but belong to different market-data identities.
- The current `get_last_price` cache shortcut also speaks the WebSocket cache's bare-string API. The provider's later Paytm quote path resolves the symbol to an ID and reads metadata/LTP from that same bare-ID cache.

### Existing provider and WebSocket boundary

- `PaytmMoneyProvider._get_security_id` returns numeric input unchanged, checks a fixed NSE index-ID map before catalogue lookup, loads its shared symbol map via `DhanProvider._load_instruments(self)`, and finally returns the cleaned input symbol when no mapping is found. That fallback is not a verified Paytm catalogue identity.
- `PaytmWebSocket.subscribed_instruments` is a set of strings. Its `_format_preference` classifies IDs `13/25/27/442` as NSE INDEX and every other accepted bare ID as NSE EQUITY. `_send_subscription` de-duplicates again by `scripId`.
- The WebSocket restores those bare IDs from `subscribed_instruments` in `_on_open`. Reconnect therefore preserves the current ID-only registry, not the original exchange/segment/instrument-type preference.
- `parse_binary_packets` reads the binary packet kind into `p_mode` and chooses `last_trade_time` for byte 61 or `last_update_time` for byte 64, but the normalized tick dictionary does not retain the packet-kind byte or a normalized instrument type. `_on_message` then writes LTP, volume and metadata caches using only the string `security_id`.

These paths reproduce the documented collision: in the captured candidate CSV, equity `ABB` and index-reference `NIFTY` both use ID `13`; `ADANIENT` and `BANKNIFTY` both use ID `25`. The manager's first ID-only de-duplication can collapse both requested market-data identities before the WebSocket sees them. If one ID remains subscribed/classified as INDEX, the current provider/cache path cannot prove that the cached observation belongs to the requested ES equity row.

### Test-coverage observations

- `tests/test_paytm_websocket.py::test_subscription_management` and `test_auto_subscription_restoration_on_open` exercise the existing string-ID registry and restoration behavior. They are compatibility tests for the current contract, not tests of a typed descriptor registry.
- `tests/test_step134_market_data_precache_routing.py::test_10_unrelated_intervals_retain_websocket_subscription` verifies that streaming pre-cache requests continue to call `MarketDataManager.subscribe`; it mocks that subscription boundary and does not exercise duplicate-ID identity resolution.
- `tests/test_step146_market_data_manager_gateway.py` verifies the intraday service uses the shared `MarketDataManager` for historical Yahoo pre-cache. It does not exercise Paytm Security Master identities or Paytm WebSocket collision handling.
- The parser and identity suites separately test the captured row keys and the dormant value objects. There is not yet an end-to-end manager/provider/WebSocket test proving that `ABB/NIFTY` or `ADANIENT/BANKNIFTY` survive the full subscription and cache path as distinct identities.

### Next stage: typed adapter integration (candidate resolver scaffold implemented)

1. **Implemented in commit `a327df5982f382a227c31e7a49fa656e7618bd10`:** add a separate dormant typed candidate resolver that accepts only a parsed `PaytmSecurityMasterCatalogue` and returns `PaytmSecurityIdentity`. Contract rows use exact symbol/exchange/segment/type plus derivative expiry/strike constraints; index references use exact index-name lookup. It has no raw-symbol, numeric-ID or Dhan-derived fallback. This descriptor-only resolver does not assert catalogue approval or WebSocket mapping.
2. Preserve the current public string-based methods and behavior until a typed WebSocket/cache adapter exists. Do not partially switch the manager to typed values while the downstream adapter still expects strings.
3. In the future typed path, de-duplicate by the full identity key `(exchange, segment, instrument_type, security_id)`, not `security_id`.
4. Carry the exact descriptor through subscribe, unsubscribe, reconnect restoration, LTP/volume/metadata lookup and all cache accessors. Do not call a bare-ID cache accessor from the typed path.
5. Add manager-level regression tests where both `ABB` and `NIFTY` resolve to distinct identities with ID `13`, and both `ADANIENT` and `BANKNIFTY` remain distinct with ID `25`. Cover same-ID cross-exchange descriptors, idempotent subscribe, exact unsubscribe and unresolved/ambiguous fail-closed behavior.
6. Keep packet-kind association at the WebSocket boundary. If multiple active descriptors remain possible for an incoming packet, quarantine it rather than choosing a symbol from the bare ID.

No MarketDataManager, provider, WebSocket, cache, order or production code was changed during this audit. The current string-ID behavior remains intact for compatibility until a separate typed adapter and its full regression suite are implemented and accepted.


## 26. Dormant MarketDataManager candidate resolver implementation — 30-Dec-2026

The first typed-identity boundary was added in commit `a327df5982f382a227c31e7a49fa656e7618bd10` to `market/market_data_manager.py`, with dedicated tests in `tests/test_paytm_market_data_manager_identity.py`.

### Resolver contract

- `MarketDataManager._resolve_paytm_candidate_identity(...)` is an additive static helper. It requires an actual `PaytmSecurityMasterCatalogue`; arbitrary lists or raw provider results are rejected.
- Contract candidates require exact `exchange`, `segment`, `instrument_type`, and `symbol`. The existing catalogue's unique resolver enforces exact derivative expiry and option strike requirements and raises when the result is missing or ambiguous.
- Index-reference candidates (`instrument_type="I"`) use `find_index_by_name` with the requested exchange, require a blank segment, reject symbol-based fallback, and fail when the exact index-name result is missing or ambiguous.
- The selected record is converted to `PaytmSecurityIdentity(exchange, segment, instrument_type, security_id)`. The raw Security Master `security_id` remains a string. No WebSocket `scripType` is inferred or produced.
- The method is explicitly a candidate descriptor helper. A parsed catalogue with `PENDING_INDEPENDENT_REVIEW` and `SOURCE_NOT_AUTHENTICATED` can be used by offline tests, but that result is not approval to use the candidate as production market data.

### Regression coverage and compatibility boundary

Seven new tests cover:
1. `ABB` equity and `NIFTY` index reference both having ID `13` while producing distinct identity keys.
2. `ADANIENT` and `BANKNIFTY` both having ID `25` while producing distinct identity keys.
3. Missing and ambiguous contract results failing closed.
4. Index resolution requiring a blank segment and exact `index_name`.
5. Contract resolution requiring a symbol and segment.
6. Rejection of a non-catalogue input object.
7. Candidate resolution preserving explicit pending/unverified source-approval state.

The legacy public string-ID methods and bare-ID cache behavior remain unchanged. An additive dormant typed WebSocket subscription API was subsequently added (see §27); no existing call site invokes the resolver or typed API, and no identity is sent through MarketDataManager, provider quote/cache or order paths.

The exact-head repository CI for commit `a327df5982f382a227c31e7a49fa656e7618bd10` passed in [run 52721245068](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52721245068): Python **3,425 passed, 1,243 warnings, 358 subtests passed**; Flutter **512 tests passed** and static analysis passed.

**Next gated work:** the dormant typed subscription/reconnect registry is implemented in §27, but typed packet-kind routing, identity-keyed LTP/volume/metadata caches and typed cache accessors are not. The next safe stage must keep MarketDataManager from converting typed descriptors back to bare IDs, add packet-kind matching and ambiguity quarantine, and cover ABB/NIFTY plus ADANIENT/BANKNIFTY through the typed cache path. This work still requires Paytm's written Security Master schema and instrument-to-WebSocket mapping confirmation before any live caller is enabled.

## 27. Dormant typed WebSocket subscription, packet and LTP-cache scaffold — 30-Dec-2026

The isolated typed subscription boundary was added in commit `266d58af18a60e3af09456ca2a3f92d86de86677` to `market/paytm_websocket.py`, with four regression tests in `tests/test_paytm_websocket.py`. Commit `c01e65ac3587caa5b08e37cf341ccdc94110ebea` removed an additive diagnostics key after the first CI attempt exposed a strict legacy response-schema test. The typed subscription registry remained unchanged by that compatibility fix.

### Typed subscription and reconnect behavior

- `PaytmLiveBroadcast.typed_subscribed_preferences` is a separate registry keyed by the complete `PaytmWebSocketPreference.preference_key`, including exchange, segment, Security Master instrument type, raw security ID, explicit WebSocket scrip type and mode.
- `subscribe_preferences(...)` accepts only explicit `PaytmWebSocketPreference` values. It does not accept numeric IDs or raw symbols, perform Security Master lookup, infer an exchange, or translate a Security Master `instrument_type` into a WebSocket `scripType`.
- `unsubscribe_preferences(...)` removes only the exact typed preference keys supplied. Two descriptors with the same numeric ID but distinct identity keys are retained separately.
- `_send_typed_subscription(...)` serializes the preference through its explicit `to_payload()` contract. Its deduplication key is the full local preference identity, not `scripId` alone.
- `_on_open()` restores the typed preference registry separately from the legacy string-ID registry. Typed desired subscriptions survive disconnect/reconnect; typed market observations are cleared on disconnect/error/close to avoid serving stale data.
- The existing `subscribed_instruments: set[str]`, legacy `subscribe(List[str])` / `unsubscribe(List[str])` APIs and bare-ID caches remain intact. No current MarketDataManager/provider caller uses the typed subscription API.

### Typed binary packet association and cache

Follow-up commits `3623c1ffc6cbcb1449257802aae47c19f5b55e38`, `4f8a195320dd23b2e3e4bd3ac4fc5013a74c9d55` and `a0fb89d4141f4bdd05d375f6fe83563e93e5870d` add a deliberately narrow typed packet/cache boundary:

- The binary parser preserves internal packet-kind and mode markers for Equity/Index LTP (61/64), Equity Quote/Full (62/63), and Index Quote/Full (65/66). Quote/Full observations are marked typed-only so they cannot overwrite legacy bare-ID caches.
- `_on_message` marks packet-kind evidence as verified only when it has decoded a non-JSON binary frame. The typed resolver requires that internal verified-source flag; a JSON/text payload cannot gain trust by supplying a forged `_paytm_packet_kind` field.
- A typed tick is routed only when exactly one active preference matches its raw `security_id`, verified packet kind, and verified mode (`LTP`, `QUOTE`, or `FULL`). Missing evidence, an unsupported kind/mode, a preference-mode mismatch, or multiple matching preferences causes quarantine; the typed cache is not assigned by choosing an arbitrary exchange or symbol.
- Typed LTP, volume and metadata structures are separate from the legacy ID-only structures and are keyed by the complete `PreferenceKey`. Typed LTP ordering/deduplication is evaluated independently per preference key. New accessors are `get_cached_ltp_for_preference`, `get_cached_vol_for_preference` and `get_cached_tick_metadata_for_preference`.
- The typed cache is cleared together with legacy observations on disconnect, reconnect teardown, error, close and explicit cache clearing. The typed desired-subscription registry is retained for reconnect.

**Current typed volume boundary:** Equity Quote/Full packets (62/63) decode the SDK-defined unsigned 32-bit `volume` field and write it only to the exact matching typed preference cache. Index Quote/Full packets (65/66) contain no volume field in the pinned SDK layouts, so no index volume is synthesized or cached. LTP modes (61/64) continue to use the existing typed LTP path.

### Regression coverage and exact-head validation

Nine new WebSocket tests cover:
1. Typed ABB-equity and NIFTY-index preferences with the same ID `13` remain separate; exact duplicate preferences are deduplicated.
2. Typed unsubscribe removes only the exact preference.
3. Reconnect replays typed preferences independently of legacy string IDs.
4. Non-typed subscription inputs are rejected.
5. Binary LTP packet kinds 61/64 remain distinguishable.
6. Same-ID ABB/NIFTY LTP packets populate separate typed LTP and metadata caches.
7. Multiple active same-ID/same-kind preferences (NSE/BSE) are quarantined.
8. JSON/text ticks without verified binary provenance are quarantined, even when they forge `_paytm_packet_kind=EQUITY`.
9. An LTP packet cannot populate a preference requested in QUOTE mode.

The first exact-head CI attempt for commit `266d58a` exposed one backward-compatibility issue: an additive typed count in the existing diagnostics payload broke a strict telemetry schema test (3,428 passed, one failed). Commit `c01e65a` removed only that diagnostics field. The corrected exact-head CI for `c01e65a` passed in [run 52724990754](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52724990754): Python **3,429 passed, 1,243 warnings, 358 subtests passed**; Flutter **512 tests passed**; syntax/import integrity, backend endpoint verification and static analysis passed.

The current typed packet/cache code head `a0fb89d4141f4bdd05d375f6fe83563e93e5870d` passed exact-head CI in [run 52727604621](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52727604621): Python **3,434 passed, 1,243 warnings, 358 subtests passed**; Flutter **512 tests passed**; syntax/import integrity, backend endpoint verification and static analysis passed. Both workflow jobs concluded `success`.

### Deliberate limits — not production-ready

- The typed resolver supports verified packet kind and mode for LTP, Quote and Full frames. Quote/Full packet observations are admitted only when one exact typed preference matches; they remain isolated from legacy caches.
- Typed packet association has no exchange field in the decoded binary tick. If multiple active preferences remain possible after ID + packet kind + mode filtering (for example, NSE and BSE), the observation is quarantined; it never selects an exchange by guess.
- LTP, volume and metadata in the legacy compatibility path remain keyed by bare `security_id`. The new typed cache is a separate API and is not used by the provider's existing quote reads.
- The existing manager still resolves and de-duplicates legacy `List[str]` IDs. No current MarketDataManager/provider/quote/order path is wired to the typed API.
- No Paytm Security Master filename/schema approval or `instrument_type -> scripType` mapping is asserted. Caller-supplied preferences in tests are fixtures only, not vendor authorization.

**Next gated stage:** the dormant MarketDataManager typed pass-through is now implemented and tested in §28. No scanner/provider call site uses it. Further live use remains blocked on written Paytm confirmation of the supported Security Master filename/schema and the instrument-to-WebSocket mapping.

## 28. Dormant MarketDataManager typed Paytm pass-through — 30-Dec-2026

A separate typed MarketDataManager boundary was added in code commit `70a18eec623ec0dd37f86f5cd98e13026ef79861` to `market/market_data_manager.py`, with five focused regression tests in `tests/test_paytm_market_data_manager_identity.py`. Test placement was corrected in `719ca83e40aaced742b24e6727446f250da21ef4` so all five methods are discovered within the existing unittest class.

### Manager APIs

- `subscribe_paytm_preferences(preferences)` validates explicit `PaytmWebSocketPreference` descriptors and passes the descriptor objects through unchanged to `ws_cache.subscribe_preferences(...)`. It does not resolve symbols, convert to string IDs, or apply another de-duplication key.
- `unsubscribe_paytm_preferences(preferences)` sends the exact descriptors through to `ws_cache.unsubscribe_preferences(...)`.
- `get_paytm_ltp_for_preference(preference)`, `get_paytm_volume_for_preference(preference)` and `get_paytm_tick_metadata_for_preference(preference)` call only the corresponding typed cache accessors using the exact preference object.
- If the typed WebSocket method is absent, subscribe/unsubscribe return `False`; typed reads return neutral defaults (`0.0`, `0`, `None`). No method falls back to legacy `subscribe(List[str])`, `get_cached_ltp(security_id)` or symbol-based quote APIs.
- The typed Paytm Manager boundary returns unavailable while `market_provider == "angel"`. Existing generic `subscribe(symbols)`, `unsubscribe(symbols)`, `get_last_price(symbol)`, `get_volume(symbol)` and quote methods were not altered.
- No existing scanner, provider quote or order path calls these new methods. This is a dormant pass-through boundary, not a live routing migration.

### Regression coverage and exact-head CI

Five manager tests verify:
1. ABB equity and NIFTY index descriptors sharing ID `13` pass through unchanged as two distinct objects, and typed unsubscribe targets only the supplied preference.
2. Typed LTP/volume/metadata reads pass the exact original preference descriptor to the respective cache method.
3. A legacy-only WebSocket object does not receive any fallback subscribe/unsubscribe or bare-ID cache calls.
4. The typed Paytm boundary remains unavailable in Angel provider mode.
5. Non-`PaytmWebSocketPreference` values are rejected.

The corrected exact-head CI for code/test head `719ca83e40aaced742b24e6727446f250da21ef4` passed in [run 52729897754](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52729897754): Python **3,439 passed, 1,243 warnings, 358 subtests passed**; Flutter **512 tests passed**; syntax/import integrity, backend endpoint verification and static analysis passed. Both workflow jobs concluded `success`.

**Remaining gates:** no current scanner/provider/order caller is enabled. Equity Quote/Full volume now populates only the typed cache; Index Quote/Full parsing is supported but has no volume field. Written Paytm confirmation of Security Master schema/filename and the exact `instrument_type -> scripType` mapping remains required before any live MarketDataManager subscription can be authorized.

## 29. Integrated Equity and Index Quote/Full binary decoding — 30-Dec-2026

The isolated decoder introduced in ccf76742730265881790ed59845a20706b15c7d5 is now integrated into the binary WebSocket parser and typed-cache boundary by commits fa41170a11d311fa4bfa9eb783b71cc9c1a81121, 61538190d53cb98ff5969fee652914d166ffddd3, and 98f742dd407686ae9199df3fa4eb9d0ee796a8c7. Parser documentation was synchronized in bba8eec5730ea7a22d6091d3d08ef0f3e1ae7056.

### Supported modes and behavior

- Equity Quote, mode 62: 67-byte frame; decodes common quote fields and unsigned 32-bit traded volume.
- Equity Full, mode 63: 175-byte frame; skips the 100-byte depth block and decodes common quote fields and unsigned 32-bit traded volume. Depth levels are not exposed.
- Index Quote, mode 65: 43-byte frame; decodes price, ID, tradable/mode, OHLC, changes and 52-week high/low. The SDK layout has no volume or timestamp field for this packet.
- Index Full, mode 66: 39-byte frame; decodes price, ID, tradable/mode, OHLC, changes and update timestamp. The SDK layout has no volume field.
- The parser stamps verified packet-kind and mode markers only for actual binary frames. JSON/text payloads cannot forge these markers.
- Typed resolution requires exactly one matching active preference by raw security ID, packet kind and mode. Ambiguous NSE/BSE candidates are quarantined.
- Equity Quote/Full volume is written only to the matching typed volume cache. Quote/Full packets do not update legacy bare-ID price, volume or metadata caches. Index Quote/Full packets do not invent or populate volume.
- Existing Equity/Index LTP packet parsing and the legacy List[str] subscription path remain compatible. No provider, scanner or order caller has been enabled.

### Regression coverage and exact-head CI

The integration adds parser/cache tests for mixed LTP + Quote/Full frames, Equity Quote and Full cache population, large unsigned volume, steady-price cumulative-volume refresh, same-ID Equity/Index namespace separation, exact mode matching, ambiguous NSE/BSE quarantine, JSON marker-forgery rejection, Index Quote/Full decoding, timestamp behavior and index volume absence.

Exact-head CI for bba8eec5730ea7a22d6091d3d08ef0f3e1ae7056 passed in [run 52746777192](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52746777192):
- Python: **3,462 passed, 1,243 warnings, 358 subtests passed**.
- Flutter: **512 tests passed**.
- Python syntax/import integrity, backend endpoint verification and Flutter static analysis passed. Both workflow jobs concluded `success`.

### Deliberate boundaries

The decoder and typed cache are still dormant with respect to MarketDataManager/provider/scanner/order call sites. There is no Security Master instrument_type-to-scripType inference. Written Paytm confirmation of the Security Master filename/schema and exact instrument-to-WebSocket preference mapping remains a release gate. Legacy bare-ID cache and provider quote paths have not been migrated.

Pinned SDK source used for packet offsets: https://github.com/paytmmoney/pyPMClient/blob/8f966de0becc55d0feb91fdea4123c6da7d667d7/pmClient/WebSocketClient.py

## 30. Quote/Full truncated-frame regression guard — 30-Dec-2026

Commit `efc516f3e2e075e723d82afa5498e3433cdd3f12` adds two focused tests in `tests/test_paytm_websocket.py` for the existing binary parser length guard:

- A truncated final byte is rejected for each supported Quote/Full frame: Equity Quote (62), Equity Full (63), Index Quote (65), and Index Full (66).
- When a valid Equity LTP packet is followed by a truncated Equity Quote or Index Full packet, the valid first observation is retained and the incomplete trailing packet is discarded.

This is test-only coverage. No production parser, callback dispatch, provider routing, MarketDataManager caller, scanner, or order path was changed.

Exact-head GitHub Actions validation for `efc516f3e2e075e723d82afa5498e3433cdd3f12` passed in [run 52752371462](https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/52752371462):
- Python: **3,464 passed, 1,243 warnings, 358 subtests passed**.
- Flutter: **512 tests passed**.
- Python syntax/import integrity, backend endpoint verification, and Flutter static analysis passed. Both workflow jobs concluded `success`.

**Remaining release gates are unchanged:** confirm the supported Security Master filename/schema and the exact `instrument_type -> scripType` mapping in writing with Paytm. Keep typed call sites dormant until those vendor contracts are confirmed and the callback-consumer boundary is explicitly reviewed.
