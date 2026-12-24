# UTS-03W — Actual source verification

Status: public documentation reviewed; actual payload and exchange daily file not acquired. Production remains blocked.

## New evidence

Angel SmartAPI documentation (https://smartapi.angelone.in/docs/Edis/) publishes the master URL https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json and shows a cash example with exch_seg "nse_cm". The current receipt implementation pins https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json and the parser accepts only "NSE". These are material discrepancies. Do not silently change the pinned source or accept the alias without controlled actual payload evidence and an independently approved source policy.

NSE circular NSE/CMTR/67133 (https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf) specifies monthly price-linked tick sizes and identifies the daily security file as the authoritative operational reference. A third-party November 2026 article (https://indfolio.com/blog/angel-one-smartapi-algo-trading) reports dividing master tick by 100, but this is not official unit confirmation. Historical broker forum samples are not current source evidence.

## Required before proceeding

Acquire exact original bytes from an explicitly approved source URL and retain the receipt separately from the repository. Profile actual segment labels and raw ticks. Obtain independently approved NSE daily security-file bytes for the applicable trade date. Reconcile eligible broker symbols and tick sizes with exchange data. Do not accept a unit decoder, alias, source migration or production wiring solely from web snippets.

No actual payload was downloaded, no production files changed, and no trading action was taken.
