# Backfill16 P1 report (2016-2018)

Screened 521 candidates, kept 514, dropped 7.

- Screened by source: bis-policy: 185 | fedreg: 212 | wb-projects: 124
- Kept by source: bis-policy: 178 | fedreg: 212 | wb-projects: 124
- Dropped by reason: archive_monetary_same_country_3d: 7
- Kept by year (archive before -> added): 2016: 1285 -> +145 | 2017: 2704 -> +168 | 2018: 5146 -> +201
- Kept by region: af: 59 | asia: 163 | eu: 78 | latam: 91 | me: 27 | na: 91 | oc: 5
- Kept by topic: geopolitics: 193 | infrastructure: 117 | markets: 19 | monetary-policy: 185
- Kept in audit thin months: 247; for thin countries: 75
- Links: globe: 514 | indicator: 178 | company: 0 | facility: 0
- licence_hold: 0; confidence review: 21
- Countries covered: 88

## Sources and licences
- bis-policy: BIS terms of permitted use of statistics: commercial use allowed with BIS cited, no extra charge; original publisher (central bank) named per record. Clear.
- fedreg: Federal Register, US public domain (per P4).
- wb-projects: World Bank Projects API, CC BY 4.0 (per P3). Clear.

## Kept by month
2016-01: 12 | 2016-02: 11 | 2016-03: 17 | 2016-04: 8 | 2016-05: 11 | 2016-06: 15 | 2016-07: 10 | 2016-08: 11 | 2016-09: 7 | 2016-10: 13 | 2016-11: 11 | 2016-12: 19 | 2017-01: 9 | 2017-02: 12 | 2017-03: 25 | 2017-04: 15 | 2017-05: 24 | 2017-06: 17 | 2017-07: 11 | 2017-08: 8 | 2017-09: 11 | 2017-10: 10 | 2017-11: 12 | 2017-12: 14 | 2018-01: 16 | 2018-02: 8 | 2018-03: 23 | 2018-04: 9 | 2018-05: 17 | 2018-06: 38 | 2018-07: 8 | 2018-08: 14 | 2018-09: 20 | 2018-10: 14 | 2018-11: 20 | 2018-12: 14

## Azure-ready queue
- v3-batch-0300: 100 events
- v3-batch-0301: 100 events
- v3-batch-0302: 100 events
- v3-batch-0303: 100 events
- v3-batch-0304: 100 events
- v3-batch-0305: 14 events

## Remaining gaps
- BIS covers only 49 areas (no daily policy series for most of Africa, Central Asia and small economies);
  euro-area members are carried by the ECB series; Argentina and Croatia excluded (market rates).
- No company or facility links: BIS and WB records are not corporate; WB project names do not match
  facility names exactly. Corporate thin topics (IPO, M&A, bankruptcy) depend on P2 SEC EDGAR.
- Frontend Historical Explorer has no policy-rate key; indicator links use v3 asset `policy-rate:<area>`.
