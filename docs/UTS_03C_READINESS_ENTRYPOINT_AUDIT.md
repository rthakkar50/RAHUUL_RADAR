# UTS-03C — Readiness entry-point audit

Audit scope: dev branch, 2026-12-24. Baseline 34c55fe80fafda51f1503f9244ee92ba7e14e038.

## Findings

1. UTSMarketReadinessEngine.evaluate is a legacy raw-input evaluator. It
   accepts caller-defined timeframe requests and optional provider policy. It
   is not a mandatory market-profile boundary.
2. UTSProfiledMarketReadinessEngine.evaluate_profiled applies the market
   registry before invoking the legacy evaluator. Only verified cash
   contracts with a supported provider can proceed to sizing/risk.
3. Before this change the subclass inherited evaluate, allowing an accidental
   raw-input bypass. The subclass now rejects raw evaluate calls without
   touching market data, strategy or risk. Profiled evaluation delegates
   explicitly to the base implementation after policy validation.
4. The base class remains available for legacy compatibility and tests. This is
   not an authorization boundary against direct Python calls. No claim of
   repository-wide mandatory enforcement is made.
5. A targeted source inspection found no direct UTS readiness engine
   references in api/main.py, main.py, master_signal_pipeline.py,
   system_orchestrator_engine.py, signal_orchestrator.py, live_orchestrator.py,
   order_execution_assistant.py, the intraday/swing/scalping scanner services,
   trade workspace service, or strategy lab service. This is not an exhaustive
   runtime or all-file audit. Existing UTS integration tests instantiate the
   legacy engine explicitly.
6. No broker route, UI, production service, or main branch change was made.
   No live order or real broker operation was executed.

## Remaining gate

Before making profile policy mandatory repository-wide, migrate and test all
actual callers (including indirect imports and dependency injection), retain
an explicit compatibility plan for legacy tests, and verify production runtime
wiring. Profile support for derivatives remains analysis-only; a compatible
broker route, authoritative contract mapping and margin integration are
required before risk/order readiness can be enabled.
