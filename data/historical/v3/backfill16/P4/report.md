# P4 backfill16 report (2025-01-01 to 2026-12-04)

Screened: {'bis-policy': 188, 'fedreg': 238, 'sec': 691}. Kept 1071, dropped 46 (see dedup-report.json).

Kept by source: {'fedreg': 228, 'sec': 679, 'bis-policy': 164}
Kept by year: {'2025': 542, '2026': 529}
Kept by region: {'na': 752, 'eu': 89, 'asia': 136, 'latam': 47, 'af': 12, 'oc': 13, 'me': 22}
Kept by topic: {'major-rule': 13, 'divestiture': 59, 'bankruptcy': 54, 'policy-rate-change': 164, 'ipo': 22, 'earnings-turnaround': 82, 'revenue-surge': 264, 'trade': 203, 'earnings-loss': 98, 'acquisition': 53, 'revenue-slump': 45, 'deal-agreement': 2, 'sanctions': 12}
Kept in thin countries (<5 archive articles in period): 759
Links: {'globe': 1071, 'company': 274, 'facility': 0, 'indicator': 164}

## Packets (Azure-ready, rule-built placeholders, awaiting owner approval)
- v3-batch-0600: 100
- v3-batch-0601: 100
- v3-batch-0602: 100
- v3-batch-0603: 100
- v3-batch-0604: 100
- v3-batch-0605: 100
- v3-batch-0606: 100
- v3-batch-0607: 100
- v3-batch-0608: 100
- v3-batch-0609: 100
- v3-batch-0610: 71

## Sources
- Federal Register API (fedreg, P4): US government work, public domain; hold False
- BIS central bank policy rates (bis-policy, P1 adapter; P1's 2025-2026 candidate files used as authoritative): see P1 adapter header / record rights; hold as set per record by P1
- SEC EDGAR (sec, P2 adapter run by P4 for 2025-2026): US government work, public domain; hold False
- World Bank Projects (wb-projects, P3 adapter run by P4): CC BY 4.0; hold False (exhausted: search.worldbank.org/api/v2/projects returns 0 projects with board approval in 2025 or 2026 (latest approval 2024-12-20), so no 2025-2026 records)

## Elections / trade agreements
No official, commercially reusable, reachable open-data source found for global elections or trade agreements.

## Federal Register kept per year (2016-2026)
{2016: 51, 2017: 73, 2018: 88, 2019: 106, 2020: 98, 2021: 104, 2022: 65, 2023: 45, 2024: 68, 2025: 115, 2026: 123}

## Remaining gaps
- foreign elections (no reusable official source)
- World Bank projects 2025-2026 (source has no data)
- Africa and Middle East still thin (fedreg is US-centric)
- company links for Entity List additions: exact-name matches to profiles found 0 hits
