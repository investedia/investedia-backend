# History backfill queue tools

Prepare controlled historical backfilling without any model call. Nothing here writes to
production, publishes or spends money. Outputs go to the private docs repo
(`design/backfill/<date>/`).

| Script | What it does | Network |
|---|---|---|
| `coverage.py` | Coverage of the published History set by year, decade, country, region and event family; gaps against GDP weight and reference events → `coverage.json`, `COVERAGE.md` | api.worldbank.org (GDP) |
| `collect_iati.py --via dportal` | IATI development-finance commitments from licence-cleared publishers, screened for size, actual start date confirmed from the activity XML | d-portal.org |
| `collect_iati.py --via datastore` | Same records from the IATI Datastore (cross-check) | iatidatastore.iatistandard.org (GitHub Actions only) |
| `collect_govinfo.py` | Confirms Federal Register items on govinfo (second official source) | api.govinfo.gov (GitHub Actions only) |
| `resolve_reference_sec.py` | Finds the primary SEC filing for uncovered candidate reference events (all output marked needs-verification) → `reference-sec.jsonl.gz` | efts.sec.gov, www.sec.gov |
| `build_queue.py` | Cleans, normalises, dedupes (published, withdrawn, held), verifies and scores candidates → `queue.jsonl`, `pilot-4.json`, `queue-summary.json` | none |
| `reference_events_candidates.json` | Candidate major events (added public knowledge, every row needs source verification; gap finding only, never publish) | – |

World Bank Projects, Federal Register and SEC EDGAR candidates come from the existing
backfill16 adapters (`tools/backfill16_*.py` on `claude/intelligent-maxwell-olydby-p4`
@6686cee0). The blocked hosts run from `.github/workflows/history-backfill-collect.yml`
(manual dispatch, artifact only).

Tests: `python -m unittest discover -s tests -p "test_history_backfill_queue.py"`.

Not investment advice.
