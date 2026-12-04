# 2016–2026 historical intelligence backfill: consolidated report (4 Dec 2026)

Status: **evidence packets only. Nothing is published, no paid runs, no Claude article writing.** Verified articles are unchanged at 11,398 (7,592 licence-cleared, 3,806 held).

## Screened and staged
- Screened: 7,839 events from four official sources. Staged: **7,615** in packets 0300–0318, 0400–0423, 0500–0523 and 0600–0610, rule-built placeholders, Azure-ready. 0 duplicate IDs.
- Dropped: 173. All duplicate a published archive article: same entity or country plus event keyword within ±3 days (±7 for annual results).
- Also checked, with no further drops:
  - pending v3 articles and packets (23,852 keys);
  - Azure Codex's 15,000-event queue (0128–0285);
  - Corporate Intelligence.
- The archive match is keyword-based. Some drops are false matches; for example, the 15 Dec 2016 Fed hike matched a gold-price headline. Some duplicates may also remain. Review the drops in each period's `dedup-report.json`.
- 1,394 events are marked `review`: unusual moves, very large financings and subsidiary-named deal agreements. They need editorial confirmation before generation.

| Period | Branch | Packets | Events |
|---|---|---|---|
| 2016–18 | `…-p1` | 0300–0318 | 1,893 |
| 2019–21 | `…-p2` | 0400–0423 | 2,316 |
| 2022–24 | `…-p3` | 0500–0523 | 2,317 |
| 2025–26 | `…-p4` | 0600–0610 | 1,089 |

All four branches are merged into `claude/intelligent-maxwell-olydby`.

## Coverage by year (published archive vs new events)
| Year | Archive | New | Gain | Countries in new | Thin countries reached / thin |
|---|---|---|---|---|---|
| 2016 | 1,285 | 616 | +47.9% | 61 | 29 / 150 |
| 2017 | 2,704 | 569 | +21.0% | 61 | 23 / 134 |
| 2018 | 5,146 | 708 | +13.8% | 66 | 17 / 105 |
| 2019 | 6,644 | 686 | +10.3% | 59 | 12 / 102 |
| 2020 | 6,665 | 762 | +11.4% | 71 | 14 / 101 |
| 2021 | 6,326 | 868 | +13.7% | 75 | 18 / 100 |
| 2022 | 8,597 | 974 | +11.3% | 76 | 18 / 93 |
| 2023 | 9,970 | 766 | +7.7% | 74 | 11 / 83 |
| 2024 | 13,450 | 577 | +4.3% | 57 | 6 / 74 |
| 2025 | 14,828 | 544 | +3.7% | 42 | 4 / 82 |
| 2026 | 29,071 | 545 | +1.9% | 51 | 4 / 67 |

**By region:** na 5,455, asia 762, eu 674, latam 367, af 186, me 125, oc 46.

## By topic
Topics the audit found thin are now covered:
- **Company events:** revenue swings 2,671, losses and turnarounds 980, acquisitions 609, divestitures 308, bankruptcies 462, IPOs 297, deal agreements 31.
- **Policy-rate decisions:** 1,051, across 37 economies.
- **Trade and sanctions:** trade actions 667 (AD/CVD orders and revocations, USTR, presidential and Section 232), sanctions 133, export controls 42, major financial rules 93.
- **World Bank infrastructure and energy approvals:** 242 (transport 82, energy 74, water 70, digital 16), plus 29 $1bn+ financings.

## Sources and licensing
| Source | Events | Licence | Status |
|---|---|---|---|
| SEC EDGAR (XBRL companyfacts, 8-K, 424B4) | 5,358 | US government public data; filings public | Clear. Spot-check: 3 of 3 earnings records match XBRL to the unrounded value. |
| BIS central bank policy rates (WS_CBPOL) | 1,051 | BIS terms: commercial use with citation, no extra charge | Clear. Each central bank named as original publisher. |
| US Federal Register | 935 | US public domain | Clear |
| World Bank Projects API | 271 | CC BY 4.0 per World Bank dataset terms | **Confirm by hand.** The catalogue terms page could not be loaded from here. |

- No new licence holds. All existing holds are unchanged: IMF series, UN Tourism, Bloomberg, WFE.
- Not reachable from here: Eurostat, ECB, OFAC list service, api.eia.gov, FEC, EU election results, ppi.worldbank.org, IFC, ADB.
- Not used, own terms: ElectionGuide (IFES).

## Connections
- **Globe:** 7,615 (country, region, coordinates; company HQ coordinates where known).
- **Company profiles and timelines:** 2,458 (`companies.json` / Wikidata matches by CIK, ticker or exact name; keys `sec:cik:*`, `timeline:company:cik:*`).
- **Indicators:** 1,051 policy-rate links (`policy-rate:<area>`). The frontend Historical Explorer has no policy-rate key yet.
- **Facilities:** 0. No World Bank project name matched a Globe facility exactly, and fuzzy matches were not used.
- **Universal Search and library:** PR #370 article schema, unchanged.

## Fixes made during consolidation
- **World Bank sector tags:** budget-support (development policy) loans were tagged as infrastructure when they had energy or administration sector lines. Fixed: World Bank events fell from 341 to 271, and $1bn+ budget support is classed as "major financing".
- **One reconcile for all periods** (`tools/backfill16_reconcile.py`, `BACKFILL16_PERIOD=P1..P4`), with company linking and corporate dedupe. Candidates come from each source's owner.
- **P2 packet/report mismatch:** 2,345 reconciled vs 2,339 packed. Fixed by rebuilding the packets.

## Remaining gaps
1. **North America dominates (72%):** SEC covers US filers and foreign issuers only. Non-US corporate events need official exchange or regulator feeds that are reusable; none reachable yet.
2. **Thin countries:** only 4–29 of 67–150 thin countries a year are reached. Africa, Middle East, Oceania and Central Asia remain thin. BIS has no policy rates for most of Africa.
3. **No World Bank projects for 2025–2026:** the API index ends on 20 Dec 2024. 41 of the 2024 projects lack amounts.
4. **No reusable official source reached:** elections, non-US sanctions and trade agreements.
5. **No facility links:** they would need a vetted name crosswalk.
6. **Unread acquisitions:** 2,925 SEC Item 2.01 filings were dropped because the target could not be read deterministically.

## Azure-ready queue
- Packets 0300–0318, 0400–0423, 0500–0523 and 0600–0610: 7,615 events.
- Generate after the owner's ledger authorisation. Review-flagged events need editorial confirmation.
- The 484 energy2/markets events still need a range; proposed 0290–0294.
