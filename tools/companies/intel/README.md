# Global Company Intelligence pipeline (deterministic)

Builds a verified, deduplicated company directory for underserved regions from official and open sources. **No AI calls, no Azure spend.** Same inputs give the same outputs. Owner request of 2 Dec 2026, tracker row in the docs repo.

## Run (about 3 minutes plus downloads)
```bash
CI=/path/to/workdir            # raw/, dl/, work/, out/
# 1 inputs: Investedia sets (raw/companies-wd.json, raw/companies-more.json from PR #291, raw/companies.json, raw/listed-companies/),
#   World Bank CM.MKT.LDOM.NO + country list (raw/wb-*.json), GLEIF Golden Copy lei2 + rr + ISIN map, GeoNames cities1000, CVM cad_cia_aberta.csv (dl/)
python3 tools/companies/intel/audit.py $CI/raw data/company-intel/coverage-before.json
python3 tools/companies/intel/gleif.py level1 $CI/dl/lei2.zip $CI/work/gleif-l1.json --countries <ISO2...>
python3 tools/companies/intel/gleif.py rr   $CI/dl/rr.zip   $CI/work/gleif-l1.json $CI/work/gleif-rr.json
python3 tools/companies/intel/gleif.py isin $CI/dl/isin.zip $CI/work/gleif-l1.json $CI/work/gleif-isin.json
#   Wikidata: bulk LEI map (SPARQL "?item wdt:P1278 ?lei" -> work/wd-lei.tsv -> wd-lei-match.json), CNPJ map (P6204 -> work/wd-cnpj.tsv)
python3 tools/companies/intel/wikidata.py details $CI/work/wd-lei-match.json $CI/work/wd-details.json
python3 tools/companies/intel/exchanges.py asx $CI/dl/asx.csv $CI/dl/exchanges/asx.json
python3 tools/companies/intel/exchanges.py kap $CI/dl/kap.html $CI/dl/exchanges/kap.json
python3 tools/companies/intel/pipeline.py $CI $CI/out
python3 tools/companies/intel/batches.py $CI/out --cap 175
python3 tools/companies/intel/audit.py $CI/raw data/company-intel/coverage-after-milestone1.json --extra $CI/out/milestone-1.json
python3 tools/companies/intel/report.py $CI <inter-var.woff2>
```

## Modules
| File | Role |
|---|---|
| `common.py` | Priority country groups, name/domain normalisation, World Bank country table |
| `audit.py` | Coverage by country/region: companies, listed, HQ coordinates, IDs, logos, descriptions; World Bank listed-company benchmark |
| `gleif.py` | GLEIF Golden Copy L1 (registered office vs headquarters, registry ID, category, validation), L2 parents/children, ISIN issuers (CC0) |
| `wikidata.py` | Country query (fallback) and batched detail enrichment: type, website, HQ coordinates, exchange + ticker, industry, employees, parent (CC0) |
| `exchanges.py` | Official issuer directories → evidence snapshots (ASX CSV, Borsa Istanbul via KAP); existing NGX, NSE, GSE, BRVM lists are read from the frontend |
| `pipeline.py` | Classification, relevance score, geocoding, deduplication, status ladder, evidence and rights per record |
| `batches.py` | Country review batches, balanced milestone, light globe index, per-country profile shards |
| `report.py` | Before/after maps and sample profiles |

## Rules encoded
- **Classes:** only `commercial` enters the directory. Funds, investment companies, pension funds/foundations, government and municipal bodies, central banks, universities and hospitals, non-profits, financing vehicles/SPVs, offshore vehicles, branches and sole proprietors are kept out, each with a reason.
- **Status ladder:**
  - `discovered`
  - `candidate`: commercial, relevance ≥ 4
  - `verified`: GLEIF FULLY_CORROBORATED + an independent second source (Wikidata LEI link, CVM CNPJ, exchange directory) + HQ country agrees; or an official regulator/exchange record when there is no LEI
  - `publication_ready`: verified + city-level HQ coordinates + not already in Investedia + not registered offshore
- **Relevance score:** listing 3, English Wikipedia 2, ISIN issuer 2, ≥2 consolidated subsidiaries 2, employees ≥250 2 (≥50 1), website 1, industry 1, Wikidata 1.
- **Deduplication:** LEI; Wikidata ID; CNPJ; exact normalised name + country; conservative containment ("bradesco" vs "banco bradesco") flagged for review, never merged; official domain; same name across LEIs → highest score kept, others "related".
- **Locations kept separate:** `registered_office` (GLEIF legal address), `hq` (Wikidata P159 or GLEIF HQ address → GeoNames), `listings` (exchange + ticker), `relationships` (GLEIF direct/ultimate parent, child counts, Wikidata parent), and `future` slots for subsidiaries, news, events and projects.
- **Evidence and rights:** every record lists each source with ID, retrieval date and licence. GLEIF and Wikidata are CC0; CVM is ODbL (attribution, share-alike on derived databases); GeoNames is CC BY 4.0; exchange directories are used as identity facts only.
- **Not collected yet:** logos (need per-file licence and trademark review) and descriptions (no AI spend). Existing completed summary and logo backfills are under Codex review (frontend #291, artifacts 15435495109/15436978434) and are **not regenerated** here.
