# UTS-03N — Authenticated instrument snapshot catalog

## Scope

Introduces an offline, read-only catalog adapter for internally signed,
normalized instrument-master snapshots. No broker API, credentials,
production configuration, readiness wiring, or order dispatch is changed.

## Trust model

- HMAC-SHA256 verifies the exact snapshot bytes using a deployment-provided
  key. The key is not stored in the repository.
- The signing service must independently authenticate the upstream broker or
  exchange master, normalize its records, and attest their provenance.
  A valid internal signature alone does not prove broker authenticity.
- The online revocation callback is consulted on every matching lookup with
  key ID, snapshot ID, version and record ID. Missing, failed, or non-True
  status rejects the record. The production registry must also enforce
  anti-rollback, key revocation and current-version policy.
- Snapshot issue time must be timezone-aware, not in the future, and no more
  than 24 hours old. Contract retrieval time is separately checked by the
  resolver against the market-profile policy.
- Duplicate JSON keys, duplicate record IDs, duplicate instrument identities,
  malformed records, invalid signatures, unknown keys and identity mismatches
  fail closed. The digest is the SHA-256 of the exact authenticated bytes.
- Route compatibility remains a separate resolver gate. The adapter does not
  authorize a route, an order, or live trading.

## Verification

Unit tests cover signed fixtures, tampering, wrong keys, stale/future/naive
timestamps, duplicate records and keys, missing identities, symbol/token/product
mismatch, contract metadata rejection, revocation and registry failure. These
are synthetic fixtures, not broker-master acceptance tests.

## Remaining production gates

1. Implement and review a broker/exchange-specific ingestion adapter against
   authoritative documentation and a controlled instrument-master source.
2. Establish protected signing-key custody, rotation, revocation and a
   monotonic current-version registry; do not expose signing keys to callers.
3. Validate broker units for lot size, quantity step, tick size and point value,
   including expiry and product mapping, against known master records.
4. Run controlled end-to-end resolver/readiness tests with current source
   evidence and prove no order-dispatch side effects.
5. Keep live execution disabled until those gates are independently verified.
