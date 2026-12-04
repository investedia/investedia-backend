# Backfill16 P1 report (2016-2018)

Screened 1826 candidates, kept 1819, dropped 7.

- Screened by source: bis-policy: 185 | fedreg: 212 | sec: 1305 | wb-projects: 124
- Kept by source: bis-policy: 178 | fedreg: 212 | sec: 1305 | wb-projects: 124
- Dropped by reason: archive_monetary_same_country_3d: 7
- Kept by year (archive before -> added): 2016: 1285 -> +604 | 2017: 2704 -> +545 | 2018: 5146 -> +670
- Kept by region: af: 61 | asia: 192 | eu: 132 | latam: 102 | me: 28 | na: 1299 | oc: 5
- Kept by topic: corporate: 1305 | geopolitics: 193 | infrastructure: 117 | markets: 19 | monetary-policy: 185
- Kept in audit thin months: 989; for thin countries: 111
- Links: globe: 1819 | indicator: 178 | company: 642 | facility: 0
- licence_hold: 0; confidence review: 367
- Countries covered: 99

## Sources and licences
- bis-policy: BIS terms of permitted use of statistics: commercial use allowed with BIS cited, no extra charge; original publisher (central bank) named per record. Clear.
- fedreg: Federal Register, US public domain (per P4).
- sec: SEC EDGAR, US government work, public domain (per P2); adapter run by P1 for 2016-2018. Clear.
- wb-projects: World Bank Projects API, CC BY 4.0 (per P3). Clear.

## Kept by month
2016-01: 23 | 2016-02: 222 | 2016-03: 66 | 2016-04: 45 | 2016-05: 38 | 2016-06: 29 | 2016-07: 33 | 2016-08: 31 | 2016-09: 27 | 2016-10: 24 | 2016-11: 31 | 2016-12: 35 | 2017-01: 30 | 2017-02: 137 | 2017-03: 96 | 2017-04: 47 | 2017-05: 43 | 2017-06: 32 | 2017-07: 25 | 2017-08: 23 | 2017-09: 24 | 2017-10: 28 | 2017-11: 32 | 2017-12: 28 | 2018-01: 45 | 2018-02: 190 | 2018-03: 109 | 2018-04: 37 | 2018-05: 39 | 2018-06: 51 | 2018-07: 25 | 2018-08: 26 | 2018-09: 37 | 2018-10: 40 | 2018-11: 40 | 2018-12: 31

## Azure-ready queue
- v3-batch-0300: 100 events
- v3-batch-0301: 100 events
- v3-batch-0302: 100 events
- v3-batch-0303: 100 events
- v3-batch-0304: 100 events
- v3-batch-0305: 100 events
- v3-batch-0306: 100 events
- v3-batch-0307: 100 events
- v3-batch-0308: 100 events
- v3-batch-0309: 100 events
- v3-batch-0310: 100 events
- v3-batch-0311: 100 events
- v3-batch-0312: 100 events
- v3-batch-0313: 100 events
- v3-batch-0314: 100 events
- v3-batch-0315: 100 events
- v3-batch-0316: 100 events
- v3-batch-0317: 100 events
- v3-batch-0318: 19 events

## Remaining gaps
- BIS covers only 49 areas (no daily policy series for most of Africa, Central Asia and small economies);
  euro-area members are carried by the ECB series; Argentina and Croatia excluded (market rates).
- No company or facility links: BIS and WB records are not corporate; WB project names do not match
  facility names exactly. Corporate thin topics (IPO, M&A, bankruptcy) depend on P2 SEC EDGAR.
- Frontend Historical Explorer has no policy-rate key; indicator links use v3 asset `policy-rate:<area>`.
