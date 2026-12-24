# UTS-03X — NSE cash reference locator

Official NSE circular NSE/MSD/60315 defines the daily CM security filename as NSE_CM_security_ddmmyyyy.csv.gz and directs users to https://www.nseindia.com/all-reports.

The offline locator requires an explicit calendar trade date and generates the expected filename. It does not check trading holidays, download a file, authenticate bytes, or parse exchange metadata. Example for 2026-12-24: NSE_CM_security_24122026.csv.gz.

No actual file was acquired in this stage. Next controlled acquisition must verify availability, trade-date provenance, exact bytes, independently approved exchange evidence, and the applicable schema before reconciliation. Do not substitute a different file or date without recording the decision. Production remains blocked.
