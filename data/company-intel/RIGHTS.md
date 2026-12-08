# Data rights decisions for the company directory (3 Dec 2026)

Owner instruction: restricted exchange directories may be used for identity verification only where their terms permit it; do not assume attribution alone satisfies ODbL for CVM.

## What counts as publishable evidence
| Source | Licence / terms (read 2–3 Dec 2026) | Counts toward "verified"? | Shown on the site? |
|---|---|---|---|
| GLEIF Golden Copy L1/L2 + ISIN-LEI mapping | CC0 | Yes | Yes (with source) |
| Wikidata structured data | CC0 | Yes | Yes |
| GeoNames cities | CC BY 4.0 | Coordinates only | Credit "GeoNames" |
| Brazil CVM cadastro | ODbL 1.0 + CVM portal terms (cite source; "accessed through the CVM Open Data Portal") | **No** | **No** |
| ASX directory | Site terms: commercial use needs ASX written consent | No | No |
| Borsa Istanbul / KAP | Borsa terms: information purposes only; KAP terms not found | No | No |
| NGX (Nigeria) | Republication without written permission prohibited | No | No |
| BRVM | Reproduction needs written authorisation | No | No |
| NSE Kenya, GSE Ghana | Terms not found / unreadable | No | No |
| PSE, BVB, NZX, DSE (not used) | Personal / non-commercial only | Not used | Not used |

Exchange terms read during this session do not grant commercial use of their content, including for internal verification of a commercial product. So none of them is used as evidence. Their snapshots stay out of the repository.

## Why CVM is held
ODbL 1.0 (opendatacommons.org/licenses/odbl/1-0/):
- §4.4: a **Derivative Database** that is publicly used must be licensed under ODbL.
- §4.6: if it is publicly used, a machine-readable copy (or the alteration file) must be offered free over the internet.
- A directory that extracts and adapts a substantial part of the CVM registry (names, CNPJ, city, sector) is a Derivative Database, so attribution alone is not enough.
- §4.5(a): the Collective Database exception only covers the CVM database **unmodified** alongside our other data.

Options for the owner:
- **(a)** Keep CVM out of published data (current): Brazilian companies appear only where GLEIF and Wikidata verify them.
- **(b)** Publish a separate, unmodified CVM-derived file under ODbL with the §4.3 notice, the CVM portal citation and a public download, kept separate from our own directory.
- **(c)** Get legal advice first.

Not legal advice.

## Added 3 Dec 2026
| Source | Licence | Counts? | Shown? |
|---|---|---|---|
| Japan NTA corporate-number register (houjin-bangou.nta.go.jp) | Public Data License v1.0 (CC BY 4.0 compatible). Cite "出典：国税庁法人番号公表サイト（国税庁）" and state the data was processed | Yes (Tier C) | Yes, with that credit |
| GLEIF Level 2 consolidation (accounting parent) | CC0 | Yes (Tier D, with group-size rule) | Yes |
| Wikidata descriptions (schema:description) | CC0 | n/a | Yes |
| Wikimedia Commons logos | Per-file licence; Commons returned HTTP 429 during the check | n/a | **No, until each file's licence is checked** |
