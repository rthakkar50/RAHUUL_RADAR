# UTS-03S — Angel schema verification

Scope: public documentation and offline synthetic fixtures only.

## Findings

- Angel SmartAPI instruments documentation identifies the public OpenAPIScripMaster endpoint.
- Angel staff published an NSE cash SBIN-EQ sample with blank instrumenttype, blank expiry, lotsize "1" and tick_size "5.000000".
- Earlier UTS-03R required instrumenttype EQ and would reject that published sample. UTS-03S corrects this to allow explicit blank or EQ only, together with strict NSE, -EQ symbol and blank expiry checks.
- Official WebSocket documentation describes non-currency quote prices in paise, but this does not establish the master tick_size unit.
- Master tick_size unit is not verified. The test decoder dividing by 100 is synthetic and must not be used in production.
- No live master bytes were downloaded or authenticated in this stage. Public HTTPS source is not evidence of an upstream cryptographic signature.
- Do not connect parser output to production execution until an approved source, exact master-unit evidence, and controlled reconciliation are available.

## References

- https://smartapi.angelone.in/docs/Instruments
- https://smartapi.angelone.in/smartapi/forum/topic/3661/new-feature-announcement-enhanced-real-time-market-data-with-our-market-data-api/2

## Next gates

Controlled source receipt, payload digest, schema profiling, authoritative tick-unit evidence and independent reconciliation against exchange metadata. Production wiring remains blocked.
