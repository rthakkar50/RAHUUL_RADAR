# UTS-03T: Controlled Angel source receipt

Offline receipt validation only. No broker master downloaded, no broker login, no production wiring.

The immutable receipt records exact source URL, retrieval timestamp, HTTP status, content type, byte length and SHA-256 digest. Validation checks original bytes and requires an independently controlled approval callback returning exactly True. A digest is not a signature and does not authenticate the source. Content type is recorded, not trusted as proof of payload format. Receipt approval must be independent of caller-supplied metadata and bind to independently trusted evidence. No default approval implementation is provided.

Next gate: controlled acquisition with independently retained evidence, schema profiling and exchange reconciliation. Tick unit remains unresolved. No production use or catalog signing authorized.
