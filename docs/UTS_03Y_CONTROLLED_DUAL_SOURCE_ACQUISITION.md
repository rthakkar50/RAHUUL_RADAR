# UTS-03Y — Controlled Dual-Source Acquisition

Date: 2026-12-24
Status: BLOCKED — actual payload acquisition not completed.

## Acquisition attempts

1. Angel One public instrument master: `https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json`.
   - Direct HTTPS attempt: DNS resolution failure. No HTTP response, payload, receipt, digest or records obtained.
   - Official SmartAPI documentation also lists an alternate angelbroking.com URL and shows sample NSE cash rows using `exch_seg: nse_cm`, blank instrumenttype and raw tick size 5.000000. Documentation is not a payload and does not establish a production decoder.
   - Reference: https://smartapi.angelone.in/docs/Exceptions
2. NSE public CM MII security master: `https://nsearchives.nseindia.com/content/cm/NSE_CM_security_24122026.csv.gz`.
   - Direct HTTPS attempt: DNS resolution failure. No HTTP response, payload, receipt, digest or records obtained.
   - The direct URL is a candidate, not independently verified as the official link for this date. The official report catalogue and circular confirm the filename convention. The catalogue distinguishes NSE-listed from NSE-listed-and-BSE-exclusive editions, which share the filename; the NSE-listed edition is required for this scope.
   - References: https://www.nseindia.com/all-reports and https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf

Both binary/raw URLs were also inaccessible through the research browser. No retries with alternate hosts were treated as authoritative, and no source data was inferred from web search excerpts.

## Safety decision

No production tick decoder was added, no exchange CSV schema was assumed, no broker records were approved, and no reconciliation was executed. The existing parser does not accept the documented `nse_cm` spelling; this remains a compatibility blocker pending explicit mapping and tests. A digest establishes byte identity only, not authenticity. The existing independent approval and raw-payload-to-record binding requirements remain mandatory.

## Resume requirements

- Obtain actual Angel and NSE-listed security-master bytes through an authorized network or user-provided files, with source URLs and retrieval timestamps.
- Validate receipt, provenance, payload size and exact SHA-256 before parsing.
- Inspect actual NSE gzip CSV header and field units; do not substitute an unrelated extranet schema.
- Resolve Angel exchange spelling and tick unit with authoritative evidence; add negative tests.
- Reconcile exact canonical symbol, lot size and tick size only after independent source approval and date/freshness validation.

No production deployment, broker authentication, order placement or service restart was performed.
