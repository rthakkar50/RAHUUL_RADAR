# UTS-03K — Contract provenance and trust-boundary audit

Audit date: 2026-12-24
Branch: dev
Scope: `strategy/uts/market_profiles.py`, `strategy/uts/market_readiness.py`,
`strategy/uts/market_data_adapter.py`, and UTS contract/readiness tests.

## Finding 1 — Contract metadata is structurally validated, not authenticated

`InstrumentContractSpec` is a frozen dataclass, but any Python caller can
construct it. Its `source`, `retrieved_at`, instrument token, lot size,
quantity step, point value, tick size, product, and symbol are caller-supplied
fields. `validate_contract_spec()` checks field types, allowed source labels,
market/segment/type consistency, expiry, numerical ranges, and a 24-hour
freshness window. It does not fetch or compare the record against an actual
broker/exchange instrument master, verify a source signature, or validate a
record identifier/hash against a trusted catalog.

Therefore `RISK_GATE_ELIGIBLE` currently means "the supplied contract object
passes structural and policy checks"; it is not cryptographic or
source-authenticated proof that the instrument values came from the broker or
exchange master.

## Finding 2 — Timestamp overrides are trusted configuration, not evidence

`timestamp_contract_overrides` accepts a mapping of timeframe names to
`open`/`close` strings. The adapter rejects conflicts with provider
provenance when the provider publishes a timestamp type. If provenance omits
that field, the configured request value supplies the semantics. The mapping
itself has no signed/config-source identity or verification record.

Treat these overrides as trusted operator configuration only. They must not
be exposed as end-user/API-controlled input or represented as independently
authenticated provider evidence.

## Finding 3 — Current integration tests use controlled fixtures

UTS end-to-end tests construct `InstrumentContractSpec` objects and controlled
provider provenance in test code. They verify readiness policy, data
validation, strategy, sizing, risk-gate behavior, and the no-order-dispatch
boundary. They do not exercise a production broker/exchange master ingestion
and authentication path.

## Required gate before live readiness or order dispatch

1. Implement a trusted broker/exchange instrument-master ingestion/resolution
   service. Resolve by canonical exchange segment, instrument token, symbol,
   instrument type, expiry, and product; do not accept caller-supplied
   authoritative values as source proof.
2. Return an internal immutable contract object that includes a trusted
   master-record identity/version, ingestion timestamp, source identity, and
   integrity evidence. Only the trusted resolver should be able to produce
   this object for readiness.
3. Compare the selected broker route and order adapter against the resolved
   contract, including segment, token, product, lot/quantity step, tick size,
   point value, expiry, and trading status.
4. Move timestamp contracts into trusted provider configuration or a
   separately governed registry with provider, interval, semantics, source,
   verification reference, and version. Do not accept raw public API input as
   verification.
5. Add tests for forged labels, fabricated records, stale/revoked master
   versions, token/symbol mismatch, provider mismatch, and timestamp-contract
   provenance mismatch.
6. Keep order dispatch disabled until the trusted resolution path is wired,
   reviewed, and verified end to end. A passing risk gate alone must not imply
   execution eligibility.

## Current conclusion

The structural validation hardening is useful and fail-closed for malformed
values, but authoritative source provenance remains an unresolved integration
requirement. No production service, broker route, UI, or order-dispatch path
was changed during this audit. No live order was sent.
