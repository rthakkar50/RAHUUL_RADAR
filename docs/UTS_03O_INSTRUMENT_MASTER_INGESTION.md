# UTS-03O — Offline instrument-master ingestion boundary

## Scope

Adds an offline, side-effect-free validation boundary for normalized
instrument-master records. No network client, broker credential, production
configuration, readiness engine, signing service or order dispatch is wired.

## Trust separation

1. The source-specific adapter obtains the original broker/exchange master
   through an approved authenticated transport and retains its source receipt.
2. A deployment-controlled source verifier authenticates the original payload.
3. A separate record authorization function binds each normalized contract to
   the original payload and the approved field/unit mapping. A caller-provided
   source label or a SHA-256 digest alone is not provenance.
4. The ingestion boundary rejects stale/future timestamps, invalid contract
   metadata, duplicate record IDs, identities and exchange tokens.
5. Only verified records may subsequently enter the governed signing service.
   The signed snapshot catalog and resolver independently recheck integrity,
   freshness, revocation and route compatibility.

## Initial allowlist

Only NSE cash equities with explicit source-specific field mapping are
eligible. Derivative, commodity and currency contracts remain rejected until
their lot size, quantity step, tick size, point-value units and expiry semantics
are verified against controlled broker-master evidence. This does not imply
that an authenticated NSE cash record is approved for live execution.

## Tests and production blockers

Tests use synthetic fixtures for authentication failures, record-binding
failures, duplicate identities/tokens, stale/future/naive timestamps, unsupported
markets and malformed metadata. They do not validate a real broker endpoint.

Before production wiring, implement and independently review:

- Paytm/Angel One source-specific authenticated transport and receipt capture.
- Verified field mapping and unit conversion against controlled master records.
- Protected signing-key custody, key rotation and monotonic version registry.
- Integration tests proving authenticated source → ingestion → signed snapshot
  → resolver → readiness, with order dispatch disabled.
- Negative tests for substituted payloads, source receipts, unit mappings,
  stale versions, revoked keys and route mismatches.

The UTS-03N snapshot catalog CI passed on the prior checkpoint. This stage
must not be considered production-ready merely because fixture tests pass.
