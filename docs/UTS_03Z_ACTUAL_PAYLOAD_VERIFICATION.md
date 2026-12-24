# UTS-03Z — Actual Payload Verification

Date: 2026-12-24
Status: BLOCKED.

## Direct acquisition retry

Using Python requests with TLS verification enabled, 12-second timeout, browser-compatible User-Agent and Accept headers, the following public candidate endpoints were attempted:

- Angel: https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json
- NSE: https://nsearchives.nseindia.com/content/cm/NSE_CM_security_24122026.csv.gz

Both failed with requests.exceptions.ConnectionError caused by urllib3 NameResolutionError and errno -3 (temporary DNS resolution failure). No HTTP status, headers, payload bytes, SHA-256 or source records were available. The NSE direct URL remains a candidate until independently verified against the NSE-listed report link. No authentication or broker API was used.

## Reconciliation gate

Do not infer the Angel tick scale, accept unverified exchange aliases, assume the NSE CSV schema, or approve records. Require actual raw bytes, receipt metadata, independently approved source provenance, date/freshness checks, and exact canonical symbol/lot/tick comparisons. Digest alone does not authenticate a source.

## CI investigation

Previous commit: ac6a2f9d3c7b98c9679b12d1740d8baf26d0bd03.
Run: https://github.com/rthakkar50/RAHUUL_RADAR/actions/runs/51594719812
Flutter job passed. Python job failed: 3291 passed, 1 failed, 276 subtests passed.
Failed test: tests/test_step238_bse_yahoo_swing.py::TestSectionDCacheAndRateLimiting::test_d5_single_flight_request_protection.
Assertion expected mocked Ticker not to be called, but log showed Ticker('TECHM.NS') and history calls. Test body invokes get_ohlcv('TCS.BO') with a prepopulated in-flight event. This discrepancy requires isolated reproduction and inspection of shared mocks or concurrent activity; no root cause is established. No unrelated cache code or test was changed in this stage.

## Next steps

1. Obtain authorized raw Angel JSON and NSE-listed CSV gzip, with exact URLs and retrieval timestamps.
2. Verify byte length, SHA-256 and provenance, then inspect actual schema and tick representation.
3. Reproduce the Yahoo test independently and determine whether mock leakage or a real deduplication defect exists before modifying it.

No production deployment, service restart, broker authentication or order placement occurred.
