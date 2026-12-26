# UTS-04M — NSE archive .in host research note

**Recorded:** 26 December 2026  
**PR:** [#1 — UTS-04M manual NSE row evidence](https://github.com/rthakkar50/RAHUUL_RADAR/pull/1)  
**Scope:** Research evidence only. This note does not approve a source, alter the NSE host allowlist, or authorize production use.

## Question

The manually observed NSE All Reports card for the 24-Dec-2026 CM - MII - Security File (.gz) (NSE Listed securities) report exposes:

https://nsearchives.nseindia.in/content/cm/NSE_CM_security_24122026.csv.gz

The existing receipt validator currently allows nsearchives.nseindia.com and www.nseindia.com, but not nsearchives.nseindia.in. The manual evidence builder deliberately rejects the observed .in host until the trust boundary is independently reviewed.

## First-party NSE website evidence

1. **Current NSE Terms of Use.** The current NSE Terms of Use defines “Website” as https://www.nseindia.in/. The same definition line also displays the legacy text label www.nseindia.com, so the actual link target is the important part to inspect.  
   Source: https://www.nseindia.in/static/nse-terms-of-use  
   Observed page: definition at line 134 in the extracted page.

2. **Current NSE All Reports catalogue.** The live https://www.nseindia.in/all-reports page currently lists CM - MII - Security File (.gz) (NSE Listed securities) in its Equities/Capital Market report list.  
   Source: https://www.nseindia.in/all-reports  
   Observed page: report list begins around line 162; exact MII report is shown at line 219.

3. **Historical NSE report path.** NSE circular NSE/MSD/60315, dated 19-Jan-2024, describes daily dissemination of MII security/contract masters and gives filename pattern NSE_CM_security_ddmmyyyy.csv.gz, display label CM - MII - Security File (.gz), and website path https://www.nseindia.com/all-reports, effective 05-Feb-2024. This establishes the previously documented .com report path at that time; it is not a migration notice.  
   Primary URL: https://nsearchives.nseindia.com/content/circulars/MSD60315.pdf  
   A secondary circular index transcribes the circular: https://noticeblue.com/circulars/ebc7b8e8-86e2-4bb8-8029-8bed3d70a5a5

4. **Later continued .com reference.** NSE circular NSE/MSD/74764, dated 18-Jun-2026, references the .com/all-reports page for the Bhavcopy DAT website distribution. Its subject is Bhavcopy dissemination, not MII Security File host authorization; it should not be overgeneralized.  
   Primary URL: https://nsearchives.nseindia.com/content/circulars/MSD74764.pdf  
   Secondary circular index/transcription: https://noticeblue.com/circulars/00d35403-6be3-4a5a-8355-e1438a223656

5. **NSE archive serving NSE circular material.** An NSE-branded circular dated 19-Jun-2026 is published under nsearchives.nseindia.in. This is a useful direct-origin observation for the archive subdomain, but the document's own existence does not itself establish authorization for every archive path.  
   URL: https://nsearchives.nseindia.in/web/circular/2026-06/API_Circular_June_2026_20260619181659.pdf  
   The URL is discoverable and was previously text-extracted in this review process; direct PDF visual screenshot verification remains outstanding.

## Corroborative infrastructure evidence (third party)

- A urlscan capture of the NSE .in site shows requests to nsearchives.nseindia.in and reports certificate metadata for the base nseindia.in domain. It also lists the legacy .com namespace. This corroborates the connection between the public .in site and the archive subdomain, but urlscan is not an NSE authorization statement and the displayed certificate metadata does not prove the certificate SAN/chain for the exact archive host.  
  Source: https://urlscan.io/result/01a26ad6-20ec-7772-895d-67530ebdad4c/

- A separate urlscan result shows the official reports page/current NSE site using the .in namespace and references nsearchives.nseindia.in.  
  Source: https://urlscan.io/result/01a25be1-0bda-761d-bd8b-2c1409d4ed65/

## User-observed row evidence

The manually supplied NSE report-card DOM included:
- Card class reportsDownload
- Label CM - MII - Security File (.gz) (NSE Listed securities)
- Filename NSE_CM_security_24122026.csv.gz
- data-link equal to the .in archive URL above

This is a useful user-observed source-page capture. It must still be bound to a fresh payload receipt created from the exact URL in the trusted capture environment. The current receipt loader intentionally rejects the .in host, so no accepted receipt for that host is claimed here.

## What remains unverified

1. No official NSE press release/circular explicitly announcing an October-2026 migration of the archive hostname was located in this review.
2. The exact TLS certificate subject/SAN and chain for nsearchives.nseindia.in have not been independently captured and verified here. Certificate metadata for the base nseindia.in domain is not a substitute.
3. No SHA-256 comparison has been completed for the same dated payload downloaded from the .com and .in archive hosts. Network DNS failure prevented the attempted download comparison from this execution environment.
4. No independent reviewer has signed the proposed trust-boundary change.
5. The user-provided row screenshot has not been visually decoded/inspected as part of a trusted reviewer attestation in this process.

## Narrow proposed disposition

If and only if an independent trusted reviewer approves the evidence, the proposed code change is limited to adding nsearchives.nseindia.in to the existing approved NSE archive-host set. Retain every existing hostname and all current receipt constraints (HTTPS, exact report path/filename/date, response status, no unexpected redirects, payload digest/length, receipt freshness and exact DOM URL equality). Do not add broad wildcards, do not replace .com, and do not weaken any other validation.

Until that independent review and exact-host receipt validation are complete:
- source approval remains pending;
- production catalogue approval remains false;
- live-order authorization remains false;
- the PR remains Draft and unmerged.

## Review checklist

- [ ] Reviewer independently verifies the exact nsearchives.nseindia.in TLS certificate, SAN/chain and DNS/control evidence.
- [ ] Reviewer confirms that the NSE-owned .in reports page itself points to the exact archive URL for the target date/report.
- [ ] Reviewer examines a fresh receipt and its payload hash for the exact .in URL.
- [ ] Where both dated hosts are available, reviewer compares the exact .com and .in payload SHA-256 and byte lengths; explain any mismatch.
- [ ] Reviewer inspects the report row HTML and screenshot and records limitations accurately.
- [ ] Reviewer signs the exact source-approval statement with an identity/key already established through the independent trusted-reviewer process.
- [ ] Only after explicit approval, a separate PR change proposes the one-host allowlist addition and reruns the complete CI suite.


## Additional network-observation cross-check (9 Dec 2026 scan)

A second public urlscan result for the official NSE website is useful because its summary records the effective URL and network domains together:

- Submitted URL: `https://nseindia.com/`
- Effective URL: `https://www.nseindia.in/`
- The crawl records **3 requests to `nsearchives.nseindia.in`** and **30 requests to `nsearchives.nseindia.com`**, both listed as domains requested in the crawl.
- The observed base-domain TLS certificate metadata is for `nseindia.in` (DigiCert, validity beginning 15-Oct-2026); the result also lists a separate `www.nseindia.com` certificate.
- The NSE homepage response's Content-Security-Policy explicitly contains `https://nsearchives.nseindia.com` in `script-src`, and permits `*.nseindia.in` across several resource directives.

Source: https://urlscan.io/result/01a25be1-0bda-761d-bd8b-2c1409d4ed65/

**Interpretation limit:** urlscan is an independent third-party crawl, not an NSE attestation. The summary does not expose the exact three `.in` request paths or their response bodies in the accessible extraction, and the base-domain certificate metadata does not prove the SAN/chain for `nsearchives.nseindia.in`. It is corroboration that the official NSE `.in` site and the `.in` archive hostname are both present in the same observed crawl, not proof of the exact 24-Dec-2026 MII payload, byte equivalence, or trust approval. Direct certificate/DNS inspection and an exact fresh receipt are still required.


## NSE Terms of Use — separate automated-access / data-use constraint

The current NSE Terms of Use page states it was updated on **15-Dec-2026**. It defines “Website” through a hyperlink whose target is `https://www.nseindia.in/` (the visible link text is still `www.nseindia.com`). Clause 9 states that users are prohibited from “systematic or automated data collection activities (including scraping, data mining, data extraction and data harvesting)” on or in relation to the Website/Mobile Application.

Primary source: https://www.nseindia.in/static/nse-terms-of-use  
Relevant extracted lines: definition at line 134; restriction at line 162; page updated date at line 231.

**Why this matters:** Establishing that a hostname belongs to the NSE namespace is not the same as establishing permission for recurring automated retrieval or downstream reuse. This host-validation PR does not determine whether RAHUUL_RADAR's planned automated download/collection and use of the MII file is permitted under NSE's applicable terms, data licence, member access terms, or any separate written authorization. That question requires a separate compliance review before enabling recurring automated collection or distributing/reusing the data. Do not infer permission merely because a report card exposes a download link or because a browser can fetch the file.

This note is a compliance caveat, not a change to code or the evidence trust model.
