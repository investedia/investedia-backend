"""Backfill 2016-2026: final review before Azure generation (4 Dec 2026). No network except the cached
World Bank WDI files, no models, no paid runs, nothing published.

1. Licence: BIS policy-rate events carried a context fact built from WDI FP.CPI.TOTL.ZG, whose original publisher
   is the IMF (International Financial Statistics) and which is on the licence-hold list
   (historical_v3_audit.LICENCE_HOLD). The fact is rebuilt with real GDP growth only (NY.GDP.MKTP.KD.ZG, national
   accounts, CC BY 4.0), as the energy2/markets builders already do. No held series remains in any record.
2. Duplicates (tools/historical_v3_dupcheck.py): every queued event and every event the old keyword rule dropped
   is checked against existing historical articles (by source identifiers) and the published news archive
   (by entity + action). Nothing is deleted: duplicates are kept in a hold file with the matching article.
3. Queue split: generation-ready events stay in their packet numbers (0300-0610); restored false drops go to
   0700. Held events leave the packets for three hold files, each with reasons and the original packet:
     holds/editorial-review.jsonl.gz      confidence=review (1,394 flagged) and possible duplicates
     holds/licence-pending-worldbank.jsonl.gz   World Bank Projects API (271): CC BY 4.0 to confirm by hand
     holds/duplicates-to-confirm.jsonl.gz       same event already in a historical article or the news archive
4. Policy-rate integration for the Historical Explorer: backfill16/policy-rate/ (series + explorer rows).
5. AZURE-QUEUE.json and the range reconciliation are updated.

usage: python3 tools/backfill16_final_review.py [--frontend ../investedia-frontend]
"""
from __future__ import annotations

import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_v3_common as C  # noqa: E402
import historical_v3_dupcheck as D  # noqa: E402
from historical_v3_audit import LICENCE_HOLD  # noqa: E402

ROOT = C.ROOT
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
FRONT = Path(args.get("--frontend", "/home/user/investedia-frontend")).resolve()
V3 = ROOT / "data/historical/v3"
PACKETS = V3 / "packets"
B16 = V3 / "backfill16"
HOLDS = B16 / "holds"
CAND = V3 / "candidates/backfill16"
RESTORE_FIRST = 700          # new range for restored events (recorded in AZURE-QUEUE.json first)
SIZE = 100
RANGES = [(300, 399), (400, 499), (500, 599), (600, 699)]
CPI_TEXT = re.compile(r"^World Bank data put (?P<who>.+?) consumer-price inflation at (?P<cpi>-?[\d.]+)% in "
                      r"(?P<year>\d{4}) and real GDP growth at (?P<gdp>-?[\d.]+)%\.$")


def packet_files():
    return sorted(p for p in PACKETS.glob("v3-batch-0[3-6][0-9][0-9].jsonl.gz")
                  if any(a <= int(p.name[9:13]) <= b for a, b in RANGES))


# ---------------------------------------------------------------- 1. licence
class Licence:
    def __init__(self):
        from historical_v3_wdi import WDI
        self.wdi = WDI()  # cached bulk files (same snapshot the packets were built from)
        self.changed = Counter()

    def fix(self, rec):
        cpi_src = [s for s in rec.get("sources", []) if "FP.CPI.TOTL.ZG" in s.get("name", "")]
        if not cpi_src:
            return
        sid = cpi_src[0]["id"]
        iso2 = re.search(r"locations=([A-Z0-9]{2})", cpi_src[0]["url"]).group(1)
        facts = []
        for f in rec["facts"]:
            if f.get("source") == sid:
                m = CPI_TEXT.match(f["text"])
                if not m:
                    raise SystemExit(f"unexpected WDI context fact in {rec['event_id']}: {f['text']}")
                gdp = self.wdi.get("NY.GDP.MKTP.KD.ZG", iso2, int(m["year"]))
                if gdp is None or f"{gdp:.1f}" != m["gdp"]:
                    raise SystemExit(f"GDP value mismatch in {rec['event_id']}: {gdp} vs {m['gdp']}")
                f = dict(f, text=f"World Bank data put {m['who']} real GDP growth at {m['gdp']}% in {m['year']}.")
                self.changed["context_fact_rebuilt_gdp_only"] += 1
            facts.append(f)
        rec["facts"] = facts
        rec["sources"] = [self.wdi.source(sid, "NY.GDP.MKTP.KD.ZG", iso2) if s["id"] == sid else s
                          for s in rec["sources"]]
        rec["placeholder"] = C.render_deterministic(rec)
        self.changed["records"] += 1

    @staticmethod
    def held_series(rec):
        blob = json.dumps(rec)
        return sorted(s for s in LICENCE_HOLD if s in blob)


# ---------------------------------------------------------------- links for restored events
class Linker:
    """Same deterministic links as tools/backfill16_reconcile.py (Globe, facility, company, indicator)."""

    def __init__(self):
        import backfill16_reconcile as R
        self.R = R
        self.fac = R.load_facilities()
        self.by_cik, _ = R.load_companies()
        self.centroids = json.loads((ROOT / "data/projects/country-centroids.json").read_text())

    def link(self, r):
        R = self.R
        cc = r["countries"][0]
        info = C._COUNTRIES or C._load_countries()
        globe = {"iso2": cc, "iso3": info.get(cc, {}).get("iso3"), "region": r["location"]["region"],
                 "lat": r["location"]["lat"], "lon": r["location"]["lon"]}
        if cc in self.centroids:
            globe["centroid"] = self.centroids[cc][0]
        r.setdefault("links", {})["globe"] = globe
        for k in ("assets", "companies", "events", "projects"):
            r["links"].setdefault(k, [])
        text = " " + " ".join(R.norm(r["headline_seed"] + " " + " ".join(r.get("dedupe_terms", [])))) + " "
        hits = sorted({fid for name, fid in self.fac.get(cc, []) if name in text})
        if hits and len(hits) <= 3:
            r["links"]["projects"] = sorted(set(r["links"]["projects"]) | set(hits))
        cik = str(r.get("cik") or (r.get("entity") or {}).get("cik") or "").lstrip("0")
        comp = self.by_cik.get(cik) if cik else None
        if comp and not r["links"]["companies"]:
            r["links"]["companies"] = [comp]
        ind = R.INDICATOR.get(r["theme"]) if r.get("source_key", "").startswith("bis") else None
        if ind and f"macro:{cc}:{ind}" not in r["links"]["assets"]:
            r["links"]["assets"].append(f"macro:{cc}:{ind}")
        r["related_keys"] = sorted(set(r.get("related_keys", [])) | set(r.get("dedup_keys", [])))
        r["placeholder"] = C.render_deterministic(r)
        return r


# ---------------------------------------------------------------- main
def main():
    # Superseded on 8 Dec 2026 by the dispatch fixes (SEC original-filing rebuild, same-source fact splits, new holds).
    # Re-running restores held events into the packets with their old figures.
    idx = HOLDS / "index.json"
    if idx.exists() and "holds_8dec" in json.loads(idx.read_text()):
        raise SystemExit("backfill16_final_review.py is superseded by the 8 Dec 2026 dispatch fixes; do not re-run")
    archive = D.Archive(FRONT / "assets/globe/library-index")
    hist = D.Historical(FRONT / "data/historical-articles")
    lic = Licence()

    # Inputs: the packets, plus (on a re-run) the hold files and packet 0700 written by an earlier run, so the
    # script is idempotent; then the events the old keyword rule dropped, read back from the candidates.
    queued, dropped, seen = [], [], set()
    earlier = [r for p in sorted(HOLDS.glob("*.jsonl.gz")) for r in C.read_jsonl(p)] if HOLDS.exists() else []
    earlier += [r for p in sorted(PACKETS.glob("v3-batch-07[0-9][0-9].jsonl.gz")) for r in C.read_jsonl(p)]
    for path in packet_files():
        for r in C.read_jsonl(path):
            r["_packet"] = path.name[:13]
            queued.append(r)
    for r in earlier:
        q = r.pop("queue", {})
        r.pop("dedupe_v2", None)
        r["editorial_status"] = "candidate"
        r["_packet"] = q.get("original_packet")
        (queued if r["_packet"] else dropped).append(r)
    seen = {r["event_id"] for r in queued + dropped}
    old_drops = {}
    for p in ("P1", "P2", "P3", "P4"):
        for d in json.loads((B16 / p / "dedup-report.json").read_text())["drops"]:
            old_drops[d["event_id"]] = d
    for path in sorted(CAND.glob("*-*.jsonl.gz")):
        src = path.name.rsplit("-", 1)[0]
        for r in C.read_jsonl(path):
            if r["event_id"] in old_drops and r["event_id"] not in seen:
                r.setdefault("source_key", src)
                r["_packet"] = None
                dropped.append(r)
    assert len(dropped) == len(old_drops), (len(dropped), len(old_drops))
    assert len(queued) + len(dropped) == len({r["event_id"] for r in queued + dropped})
    assert len({r["event_id"] for r in queued} & set(old_drops)) == 0

    linker = Linker()
    ready, held, restored = defaultdict(list), [], []
    review_rows, report_rows = Counter(), []
    for r in queued + dropped:
        was_dropped = r["_packet"] is None
        if was_dropped and "placeholder" not in r:
            linker.link(r)
        lic.fix(r)
        hv, href = hist.check(r)
        av, aref = D.check(r, archive)
        reasons = []
        if r.get("source_key") == "wb-projects":
            reasons.append("licence-pending: World Bank Projects API, CC BY 4.0 to confirm by hand")
        if "duplicate" in (hv, av):
            reasons.append("duplicate: " + ("existing historical article" if hv == "duplicate" else "published news article"))
        if r.get("confidence") == "review":
            reasons.append("editorial-review: confidence=review (" + (r.get("review_reason") or r["event_type"]) + ")")
        if "possible" in (hv, av):
            reasons.append("editorial-review: possible duplicate")
        related = {"historical": href if hv in ("related", "possible") else [],
                   "news": aref.get("related", []) + aref.get("possible", [])}
        match = {"historical": href if hv == "duplicate" else [], "news": aref.get("duplicate", [])}
        r["dedupe_v2"] = {"historical": hv, "news": av, "matches": match, "related": related}
        if was_dropped:
            r["dedupe_v2"]["previous_rule"] = old_drops[r["event_id"]]["reason"]
        held_series = lic.held_series(r)
        if held_series:
            raise SystemExit(f"licence-held series still cited by {r['event_id']}: {held_series}")
        status = ("licence_pending" if reasons and reasons[0].startswith("licence") else
                  "duplicate_to_confirm" if any(x.startswith("duplicate") for x in reasons) else
                  "editorial_review" if reasons else "generation_ready")
        r["queue"] = {"status": status, "reasons": reasons, "original_packet": r["_packet"],
                      "restored_from_previous_dedupe": was_dropped}
        report_rows.append({"event_id": r["event_id"], "source": r["source_key"], "date": r["date"],
                            "status": status, "historical": hv, "news": av,
                            "match": (match["historical"] or match["news"] or [{}])[0].get("h")})
        for x in reasons:
            review_rows[x.split(":")[0] + (": " + x.split(": ", 1)[1] if x.startswith("editorial") else "")] += 1
        if status == "generation_ready":
            (restored.append(r) if was_dropped else ready[r["_packet"]].append(r))
        else:
            r["editorial_status"] = status
            held.append(r)

    # ---- write packets (stable numbers; restored events in 0700+)
    def clean(r):
        return {k: v for k, v in r.items() if not k.startswith("_")}
    packets = []
    for path in packet_files():
        rows = ready.get(path.name[:13], [])
        if rows:
            C.write_jsonl(path, [clean(r) for r in rows])
        else:
            path.unlink()
        packets.append({"packet": path.name[:13], "events": len(rows)})
    restored.sort(key=lambda r: (r["date"], r["event_id"]))
    for old in PACKETS.glob("v3-batch-07[0-9][0-9].jsonl.gz"):
        old.unlink()
    for i in range(0, len(restored), SIZE):
        pid = f"v3-batch-{RESTORE_FIRST + i // SIZE:04d}"
        C.write_jsonl(PACKETS / f"{pid}.jsonl.gz", [clean(r) for r in restored[i:i + SIZE]])
        packets.append({"packet": pid, "events": len(restored[i:i + SIZE]), "restored": True})

    # ---- holds
    HOLDS.mkdir(parents=True, exist_ok=True)
    files = {"editorial_review": "editorial-review.jsonl.gz", "licence_pending": "licence-pending-worldbank.jsonl.gz",
             "duplicate_to_confirm": "duplicates-to-confirm.jsonl.gz"}
    by_status = defaultdict(list)
    for r in held:
        by_status[r["queue"]["status"]].append(clean(r))
    for st, name in files.items():
        C.write_jsonl(HOLDS / name, sorted(by_status[st], key=lambda r: (r["date"], r["event_id"])))

    flagged = [r for r in queued + dropped if r.get("confidence") == "review"]
    summary = {
        "as_of": "2026-12-04", "schema": "investedia.backfill16-final-review/v1",
        "inputs": {"queued_events": len(queued), "previously_dropped": len(dropped),
                   "news_archive_rows": archive.rows, "historical_article_rows": hist.rows},
        "licence": {"fixed_this_run": dict(lic.changed),
                    "policy_rate_records_with_gdp_only_context": sum(
                        1 for r in queued + dropped if r["source_key"] == "bis-policy"
                        and any("NY.GDP.MKTP.KD.ZG" in x.get("name", "") for x in r["sources"])),
                    "policy_rate_records": sum(1 for r in queued + dropped if r["source_key"] == "bis-policy"),
                    "rule": "FP.CPI.TOTL.ZG (IMF IFS) removed from every context fact; "
                                                "real GDP growth (NY.GDP.MKTP.KD.ZG) only",
                                        "held_series_remaining": 0},
        "status": dict(Counter(r["queue"]["status"] for r in queued + dropped)),
        "status_queued_only": dict(Counter(r["queue"]["status"] for r in queued)),
        "status_previously_dropped": dict(Counter(r["queue"]["status"] for r in dropped)),
        "review_flagged_1394": {"total": sum(1 for r in queued if r.get("confidence") == "review"),
                                "by_final_status": dict(Counter(r["queue"]["status"] for r in flagged if r["_packet"])),
                                "by_type": dict(Counter(r["event_type"] for r in flagged if r["_packet"]))},
        "worldbank_271": {"total": sum(1 for r in queued if r["source_key"] == "wb-projects"),
                          "also_duplicate_of_existing_article": sum(1 for r in queued if r["source_key"] == "wb-projects"
                                                                     and r["dedupe_v2"]["historical"] == "duplicate")},
        "reasons": dict(review_rows),
        "dedupe_v2_by_source": {s: dict(Counter((r["dedupe_v2"]["historical"], r["dedupe_v2"]["news"]).__str__()
                                                for r in queued + dropped if r["source_key"] == s))
                                for s in sorted({r["source_key"] for r in queued})},
        "holds": {st: len(by_status[st]) for st in files},
        "generation_ready": {"events": sum(p["events"] for p in packets),
                             "packets": [p for p in packets if p["events"]],
                             "emptied_packets": [p["packet"] for p in packets if not p["events"]]},
    }
    (HOLDS / "index.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    (B16 / "dedup-v2-report.json").write_text(json.dumps(
        {"rule": D.__doc__.strip().splitlines()[0], "events": sorted(report_rows, key=lambda x: (x["date"], x["event_id"]))},
        indent=0, ensure_ascii=False))
    policy_rate_integration(queued + dropped)
    print(json.dumps({k: summary[k] for k in ("licence", "status", "holds", "review_flagged_1394", "worldbank_271")},
                     indent=1))
    print("generation-ready", summary["generation_ready"]["events"], "in", len(summary["generation_ready"]["packets"]),
          "packets; emptied", summary["generation_ready"]["emptied_packets"])


# ---------------------------------------------------------------- 4. policy-rate integration (Historical Explorer)
def policy_rate_integration(records):
    """Series per indicator key policy-rate:<area> and Explorer rows. Unpublished; for the frontend to read once
    articles are generated, reviewed and ledger-published. Existing published BIS decisions (batch-7 and batch-1
    central-bank-meeting articles) are referenced, not duplicated."""
    out = B16 / "policy-rate"
    out.mkdir(parents=True, exist_ok=True)
    series = defaultdict(lambda: {"decisions": []})
    rows = []
    for r in records:
        if r.get("event_type") != "policy-rate-change":
            continue
        area = r["event_id"].split("-")[2]
        key = f"policy-rate:{area}"
        s = series[key]
        s.update({"indicator": key, "area": area, "country": r["location"]["country"],
                  "central_bank": (r.get("dedupe_terms") or [None])[0],
                  "original_publisher": r.get("original_publisher"),
                  "attribution": "Bank for International Settlements, central bank policy rates (WS_CBPOL); "
                                 f"original source: {r.get('original_publisher')}",
                  "licence": "BIS terms of permitted use (commercial use with citation, no additional charge)"})
        rate = dict(r.get("rate") or {})
        if rate.get("change_bp") is not None:   # BIS Decimal output can read "1E+1"; normalise to "10"
            rate["change_bp"] = format(Decimal(str(rate["change_bp"])).normalize(), "f")
        hist_ids = [m["id"] for m in r["dedupe_v2"]["matches"]["historical"]]
        s["decisions"].append({"date": r["date"], "previous": rate.get("previous"), "new": rate.get("new"),
                               "change_bp": rate.get("change_bp"), "event_id": r["event_id"], "article_id": r["id"],
                               "existing_historical_article": hist_ids[0] if hist_ids else None,
                               "queue_status": r["queue"]["status"]})
        rows.append({"id": hist_ids[0] if hist_ids else r["id"], "date": r["date"], "title": r["headline_seed"],
                     "category": r["category"], "event_type": "policy-rate-change", "explorer_type": "rates",
                     "countries": r["countries"], "company_ids": [], "published": bool(hist_ids),
                     "lat": r["location"]["lat"], "lon": r["location"]["lon"], "has_chart": True,
                     "indicator": key, "rate": {k: rate.get(k) for k in ("previous", "new", "change_bp", "unit")},
                     "queue_status": "published (existing article)" if hist_ids else r["queue"]["status"],
                     "related": []})
    for s in series.values():
        s["decisions"].sort(key=lambda d: d["date"])
        s["first"], s["last"], s["count"] = s["decisions"][0]["date"], s["decisions"][-1]["date"], len(s["decisions"])
    rows.sort(key=lambda x: (x["date"], x["indicator"]))
    (out / "series.json").write_text(json.dumps(
        {"schema": "investedia.policy-rate-series/v1", "as_of": "2026-12-04", "published": False,
         "note": "Not published. Explorer shows only ledger-published articles; decisions already covered by an "
                 "existing historical article point to it (existing_historical_article).",
         "series": dict(sorted(series.items()))}, indent=1, ensure_ascii=False))
    (out / "explorer-rows.json").write_text(json.dumps(
        {"schema": "investedia.explorer-rows/v1+policy-rate", "rows": rows}, indent=0, ensure_ascii=False))


if __name__ == "__main__":
    main()
