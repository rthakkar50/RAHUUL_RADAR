# UTS-03U — Angel acquisition and exchange reconciliation

Status: offline implementation and synthetic tests only. No actual Angel master or NSE reference was acquired or authenticated in this stage.

The acquisition wrapper verifies the exact receipt and original bytes before invoking the offline parser. The reconciliation gate requires an independently approved exchange reference, original reference bytes, an aware fresh timestamp, immutable records, unique symbols and full coverage of every eligible broker record. Lot size and decoded tick size must match the exchange reference. Broker token is not compared to exchange identifiers. Extra exchange symbols are permitted.

Both broker receipt approval and exchange reference approval are injected controls. They must independently establish source evidence and bind records to original bytes; digest alone is not source authentication. No production tick decoder, network fetcher, exchange file parser, or production wiring is supplied.

The tests use synthetic bytes and a synthetic direct Decimal decoder. They do not prove Angel's raw tick unit. The controlled actual payload acquisition, source approval, and exchange reconciliation remain open gates. No catalog signing or production use is authorized.
