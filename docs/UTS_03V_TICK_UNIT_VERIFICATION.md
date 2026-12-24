# UTS-03V — Tick unit verification

Status: blocked pending controlled actual source bytes and independent exchange evidence.

A public master retrieval attempt from the isolated runtime failed with temporary DNS resolution failure. No response bytes were obtained. This is an environment limitation, not evidence that the broker endpoint is unavailable.

Added offline raw tick profiling. It verifies the receipt before parsing and counts exact positive finite raw tick strings for eligible NSE cash records. It performs no unit conversion and cannot approve a decoder. Synthetic tests cover raw formatting, invalid ticks, tampering and strict approval.

Do not use WebSocket price scaling as proof of instrument-master tick units. Do not commit live master data or credentials to the repository. Actual source acquisition and exchange reconciliation remain incomplete; no production wiring or catalog signing is authorized.
