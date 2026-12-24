# UTS-03L — Legacy entrypoint and contract trust audit

Audit date: 2026-12-24
Branch: dev
Baseline: 7bff365c0da67c6891e490bbea13d0b4896d7a79

## Scope

Read-only inspection of market readiness, market profiles, the legacy
entrypoint guard, and the prior UTS-03C/03K audit reports. This stage
records remaining enforcement gaps; it does not enable execution.

## Finding 1 — Profiled public entrypoint rejects raw calls

UTSProfiledMarketReadinessEngine.evaluate() returns REJECTED. Its
evaluate_profiled() validates market, style, provider, contract shape,
symbol, sizing inputs and protected policy before explicitly calling the
base implementation. This is useful accidental-bypass protection, not
process isolation or an authorization boundary.

## Finding 2 — Legacy base class remains callable

UTSMarketReadinessEngine.evaluate() still accepts raw requests and
caller-defined provider policy. Existing compatibility consumers must be
inventoried before changing its behavior. A direct base-class invocation,
including explicit base-method dispatch, is not prevented by the subclass
override. Do not silently remove the base class until migration and regression
coverage are established.

## Finding 3 — Static guard is defense in depth

tests/uts/test_readiness_entrypoint_guard.py scans production Python files
for common direct imports, aliases, wildcard imports, literal dynamic imports
and literal getattr lookups. It excludes the implementation file and tests.
Computed strings, indirect dependency injection, runtime monkey-patching,
generated code and other dynamic dispatch are outside its proof boundary.
Passing this guard does not authenticate runtime wiring.

## Finding 4 — Contract validation is not source authentication

The frozen InstrumentContractSpec prevents ordinary mutation, but does not
prove provenance. Source labels and retrieval timestamps are caller-provided.
A fabricated record with plausible values can pass structural checks. The
readiness result must not be interpreted as authenticated instrument metadata
or permission to dispatch an order.

## Finding 5 — Timestamp overrides are operator trust inputs

Raw open/close overrides are not independent provider evidence. Restrict
future exposure to governed configuration with provider, interval, semantics,
verification reference, version and revocation handling. Missing or conflicting
semantics must continue to fail closed.

## Required follow-up

1. Inventory direct and indirect readiness callers, dependency injection,
   configuration-driven imports and production runtime construction.
2. Establish a migration plan for the base class and compatibility tests;
   add explicit tests for direct base-method bypass and side-effect-free
   rejection before changing the public API.
3. Design an authenticated contract resolver backed by trusted broker/exchange
   master ingestion. Validate canonical identity, record version, freshness,
   revocation, route compatibility and immutable integrity evidence.
4. Add negative tests for forged labels, fabricated records, stale/revoked
   versions, symbol/token/segment/product mismatch and provider timestamp
   provenance mismatch.
5. Verify end-to-end no-dispatch behavior and keep execution eligibility
   false until all trust and route gates are implemented and reviewed.

## CI and execution boundary

The previously observed GitHub Actions run 51564966092 targets commit
b16d39bb613fe7c66ae2a315d56fb8d3df5a9e3e and was still in progress at
the latest observation. It does not validate this audit commit. No production
service, broker route, order dispatch, UI or runtime code was changed by this
audit. No live order was sent.
