# UTS-03Q — Broker Instrument Master Audit

Date: 2026-12-24
Branch: dev
Mode: Read-only broker source inspection; no production integration.

## Angel One

Inspected market/angel_provider.py (dev), especially lines 440–590.

- load_instruments() supports externally supplied raw_data and a public HTTPS download.
- The download checks HTTP 200 and parses JSON; the existing implementation does not retain exact response bytes or a cryptographic receipt for UTS.
- _parse_scrip_records() normalizes token, symbol, exchange, expiry and instrument type and indexes records.
- Missing lotsize and tick_size default to "1" and "5.000000" respectively; this is unsuitable for trusted execution metadata.
- Existing parser clears indexes before rebuilding and overwrites duplicate keys.
- NSE equity indexing accepts records without expiry; UTS must independently require an explicit equity classification and approved symbol convention.
- Tick-size unit conversion and quantity semantics remain unverified for UTS. Do not infer them from defaults.
- Existing public download uses TLS but no upstream signature is verified by the inspected code. Deployment must establish approved source provenance and internal signing governance.
- No UTS adapter should call the legacy parser as an authority. Preserve original bytes and reject malformed or duplicate records before publication.

## Paytm

Inspected market/paytm_provider.py and broker/paytm/paytm_broker.py.

- PaytmMoneyProvider._load_instruments() delegates mapping population to DhanProvider._load_instruments().
- _get_security_id() performs symbol/security ID resolution; it is not an authenticated Paytm contract master.
- Broker order routing uses the data provider's numeric security ID mapping.
- No verified Paytm-origin tick size, quantity step, lot size or expiry evidence was established by this audit.
- Do not publish Dhan-derived mappings as Paytm-authenticated UTS contracts.

## Required production gates

1. Approve broker-specific source and obtain controlled original payload bytes with receipt timestamp.
2. Verify exact source schema and field units against documented evidence and controlled samples.
3. Implement strict parser and duplicate rejection; no default execution metadata.
4. Bind each normalized contract to source bytes and source version.
5. Validate ingestion, signed snapshot, resolver and revocation end-to-end using synthetic fixtures.
6. Keep UTS execution disconnected until separate deployment approval and successful verification.

## Scope

No network requests to broker APIs, credentials, service restart, production deployment or orders. No claim of live broker provenance. Existing broker code was not modified.
