"""Backfill16 P1 (2016-2018): dedupe, link, prioritise and pack backfill16 candidates into v3-batch-0300..0399.

Inputs: data/historical/v3/candidates/backfill16/<source>-<YYYY>.jsonl.gz for the period (own BIS policy
adapter plus other agents' files copied from their branches; the source owner's file is authoritative).

Dedup against (rules of tools/historical_v3_dedupe.Index plus a monetary rule):
 1. published archive (frontend library-index all-*.json);
 2. v3 articles and packets on the integration branch (event_id / id);
 3. Azure Codex queue: origin/codex/azure-historical-expansion packets 0128-0285 and candidates/;
 4. Corporate Intelligence: company ids are linked, not deduped (no corporate records unless P2 lands);
 5. within backfill16: same event_id, or same dedup key.
 Monetary rule: policy-rate records also drop if an archive headline in the same country within +/-3 days
 mentions a rate move and a central bank.

    python tools/backfill16_p1_pack.py --archive /home/user/investedia-frontend/assets/globe/library-index
"""
from __future__ import annotations

import argparse
import glob
import gzip
import io
import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from historical_v3_common import ROOT, countries, read_jsonl, write_jsonl
from historical_v3_dedupe import Index, load_items
import historical_v3_plan as plan

V3 = ROOT / "data/historical/v3"
OUT = V3 / "backfill16/P1"
YEARS = (2016, 2017, 2018)
FIRST, LAST = 300, 399
AZURE = "origin/codex/azure-historical-expansion"
RATE = re.compile(r"\b(rates?|repo|interest|hikes?|cuts?|raises?|raised|lowers|lowered|basis points|bps|tighten\w*|eas\w*)\b", re.I)
BANK = re.compile(r"\b(bank|fed|fomc|ecb|boe|rbi|boj|pboc|rba|rbnz|snb|copom|banxico|riksbank|norges|"
                  r"monetary|central|bsp|cbrt|nbp|cnb|mnb|bnm|bot)\b", re.I)


def git_jsonl(ref, path):
    blob = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT, capture_output=True, check=True).stdout
    return [json.loads(l) for l in gzip.GzipFile(fileobj=io.BytesIO(blob)) if l.strip()]


def git_ls(ref, prefix):
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref, prefix], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [p for p in out.split() if p.endswith(".jsonl.gz")]


def load_archive(path, names):
    index, raw = Index(), defaultdict(list)
    n = 0
    for f in sorted(glob.glob(str(Path(path) / "all-*.json"))):
        for item in load_items(f):
            index.add(item, "archive", names)
            code = names.get(item.get("n", ""))
            t = item.get("t", "")[:10]
            if code and re.match(r"\d{4}-\d{2}-\d{2}", t):
                raw[(code, t)].append(item)
            n += 1
    return index, raw, n


def monetary_hit(rec, raw):
    day = date.fromisoformat(rec["date"])
    for code in rec["countries"]:
        for off in range(-3, 4):
            for it in raw.get((code, (day + timedelta(days=off)).isoformat()), ()):
                h = it.get("h", "")
                if RATE.search(h) and BANK.search(h):
                    return {"rule": "archive_monetary_same_country_3d", "ref": it.get("id"), "headline": h,
                            "offset_days": off}
    return None


def ecb_index(raw):
    out = defaultdict(list)
    for (c, d), items in raw.items():
        for it in items:
            if re.search(r"\b(ecb|european central bank)\b", it.get("h", ""), re.I):
                out[d].append(it)
    return out


def facility_index():
    p = Path("/home/user/investedia-frontend/assets/globe/projects.json")
    d = json.loads(p.read_text())
    rows = d if isinstance(d, list) else next(v for v in d.values() if isinstance(v, list))
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return {(norm(r.get("n")), r.get("cc")): r.get("k") for r in rows if isinstance(r, dict)}, norm


LICENCES = {
    "bis-policy": "BIS terms of permitted use of statistics: commercial use allowed with BIS cited, no extra charge; "
                  "original publisher (central bank) named per record. Clear.",
    "wb-projects": "World Bank Projects API, CC BY 4.0 (per P3). Clear.",
    "sec": "SEC EDGAR, US government work, public domain (per P2); adapter run by P1 for 2016-2018. Clear.",
    "fedreg": "Federal Register, US public domain (per P4).",
}


def markdown(r):
    t = lambda d: " | ".join(f"{k}: {v}" for k, v in d.items())
    out = ["# Backfill16 P1 report (2016-2018)", "",
           f"Screened {r['screened']} candidates, kept {r['kept']}, dropped {r['dropped']}.", "",
           f"- Screened by source: {t(r['screened_by_source'])}",
           f"- Kept by source: {t(r['kept_by_source'])}",
           f"- Dropped by reason: {t(r['dropped_by_reason']) or 'none'}",
           f"- Kept by year (archive before -> added): " +
           " | ".join(f"{y}: {r['before']['archive_by_year'][y]} -> +{r['kept_by_year'].get(y, 0)}"
                      for y in r['before']['archive_by_year']),
           f"- Kept by region: {t(r['kept_by_region'])}",
           f"- Kept by topic: {t(r['kept_by_topic'])}",
           f"- Kept in audit thin months: {r['kept_in_thin_months']}; for thin countries: {r['kept_for_thin_countries']}",
           f"- Links: {t(r['links'])}",
           f"- licence_hold: {r['licence_hold']}; confidence review: {r['review_confidence']}",
           f"- Countries covered: {len(r['kept_by_country'])}", "",
           "## Sources and licences", *[f"- {k}: {LICENCES.get(k, 'see source owner')}" for k in r['screened_by_source']],
           "", "## Kept by month", t(r['kept_by_month']), "",
           "## Azure-ready queue", *[f"- {p['packet']}: {p['records']} events" for p in r['packets']], "",
           "## Remaining gaps",
           "- BIS covers only 49 areas (no daily policy series for most of Africa, Central Asia and small economies);",
           "  euro-area members are carried by the ECB series; Argentina and Croatia excluded (market rates).",
           "- No company or facility links: BIS and WB records are not corporate; WB project names do not match",
           "  facility names exactly. Corporate thin topics (IPO, M&A, bankruptcy) depend on P2 SEC EDGAR.",
           "- Frontend Historical Explorer has no policy-rate key; indicator links use v3 asset `policy-rate:<area>`.", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True)
    a = ap.parse_args()
    table = countries()
    names = {info["name"]: code for code, info in table.items()}
    names.update({"United States of America": "US", "Turkey": "TR", "Russia": "RU", "South Korea": "KR",
                  "Iran": "IR", "Egypt": "EG", "Vietnam": "VN", "Czechia": "CZ"})
    index, raw, archive_n = load_archive(a.archive, names)
    ecb = ecb_index(raw)

    # 2. integration-branch v3 articles and packets; 3. Azure queue
    known, origin_n = {}, Counter()
    for f in sorted((V3 / "packets").glob("*.jsonl.gz")) + sorted((V3 / "articles").glob("*.jsonl.gz")):
        m = re.search(r"v3-batch-(\d{4})", f.name)
        if f.parent.name == "packets" and m and FIRST <= int(m.group(1)) <= LAST:
            continue  # own output
        for r in read_jsonl(f):
            for k in ("event_id", "id"):
                if r.get(k):
                    known[r[k]] = f"v3:{f.parent.name}/{f.name}"
            origin_n["v3"] += 1
            index.add(r, "v3", names)
    for p in git_ls(AZURE, "data/historical/v3/packets") + git_ls(AZURE, "data/historical/v3/candidates"):
        m = re.search(r"v3-batch-(\d{4})", p)
        if "packets" in p and not (m and 128 <= int(m.group(1)) <= 285):
            continue
        for r in git_jsonl(AZURE, p):
            for k in ("event_id", "id"):
                if r.get(k):
                    known.setdefault(r[k], f"azure:{p}")
            origin_n["azure"] += 1
            index.add(r, "azure", names)

    fac, norm = facility_index()
    audit = json.loads((ROOT / "data/coverage/backfill-2016-audit.json").read_text())
    thin_months = audit["thin_months"]
    thin_countries = {y: set(v) for y, v in audit["countries_thin_by_year"].items()}

    kept, drops, screened, seen = [], [], Counter(), set()
    for y in YEARS:
        for f in sorted((V3 / "candidates/backfill16").glob(f"*-{y}.jsonl.gz")):
            src = f.name.rsplit("-", 1)[0]
            for rec in read_jsonl(f):
                screened[src] += 1
                keys = {rec["event_id"]} | {k for k in rec.get("dedup_keys") or [] if k.startswith("wb-project|")}
                hit = None
                for k in (rec["event_id"], rec["id"]):
                    if k in known:
                        hit = {"rule": "same_id_existing_queue", "ref": known[k]}
                if not hit and keys & seen:
                    hit = {"rule": "duplicate_in_backfill16"}
                if not hit and rec["event_type"].startswith("policy-rate"):
                    hit = monetary_hit(rec, raw)
                    if not hit and rec["countries"] == ["XM"]:
                        d0 = date.fromisoformat(rec["date"])
                        for off in range(-3, 4):
                            its = ecb.get((d0 + timedelta(days=off)).isoformat())
                            if its and any(RATE.search(i["h"]) for i in its):
                                hit = {"rule": "archive_ecb_3d", "headline": its[0]["h"], "offset_days": off}
                                break
                if not hit:
                    hit = index.match(rec)
                seen |= keys
                if hit:
                    drops.append({"event_id": rec["event_id"], "source": src, "date": rec["date"], **hit})
                    continue
                links = rec.setdefault("links", {})
                info = table.get(rec["countries"][0], {})
                links.setdefault("globe", {"iso2": info.get("iso2"), "iso3": info.get("iso3"),
                                           "region": rec["location"]["region"],
                                           "lat": rec["location"]["lat"], "lon": rec["location"]["lon"]})
                name = next((t for t in rec.get("dedupe_terms", []) if len(t) > 12), None)
                if name and (norm(name), rec["countries"][0]) in fac:
                    links.setdefault("facilities", []).append(fac[(norm(name), rec["countries"][0])])
                rk = set(rec.get("related_keys") or [])
                rk |= {f"country:{c}" for c in rec["countries"]} | {f"region:{rec['location']['region']}"}
                rec["related_keys"] = sorted(rk)
                month = rec["date"][:7]
                cname = rec["location"]["country"]
                thin_c = cname in thin_countries.get(rec["date"][:4], set())
                rec["backfill16_priority"] = {"thin_month": month in thin_months, "thin_country": thin_c,
                                              "archive_month_count": thin_months.get(month)}
                rec["status"] = "eligible" if rec.get("licence_status", "clear") != "licence_hold" else "licence_hold"
                rec["dedupe"] = None
                kept.append(rec)

    def prio(r):
        p = r["backfill16_priority"]
        return (not p["thin_month"], p["archive_month_count"] or 10 ** 6, not p["thin_country"],
                r["confidence"] == "review", -r.get("importance", 1), r["date"], r["event_id"])

    ready = sorted([r for r in kept if r["status"] == "eligible"], key=prio)
    packets = []
    for i in range(0, len(ready), 100):
        n = FIRST + i // 100
        if n > LAST:
            break
        name = f"v3-batch-{n:04d}"
        plan.write_packet(name, ready[i:i + 100],
                          "Backfill16 P1 (2016-2018): eligible after backfill16 dedupe; thin months and countries "
                          "first; deterministic placeholders only (render_deterministic), awaiting Azure Nano.")
        packets.append({"packet": name, "records": len(ready[i:i + 100])})

    OUT.mkdir(parents=True, exist_ok=True)
    by = lambda f, rows: dict(sorted(Counter(f(r) for r in rows).items()))
    before_year = {str(y): audit["by_year"][str(y)] for y in YEARS}
    report = {
        "period": "2016-01-01..2018-12-31", "packet_range": "v3-batch-0300..0399",
        "dedup_inputs": {"archive_items": archive_n, **origin_n, "known_ids": len(known)},
        "screened_by_source": dict(screened), "screened": sum(screened.values()),
        "kept": len(kept), "dropped": len(drops),
        "dropped_by_reason": dict(Counter(d["rule"] for d in drops)),
        "dropped_by_source": dict(Counter(d["source"] for d in drops)),
        "kept_by_source": by(lambda r: r.get("source_key") or r["event_id"].split("-")[0], kept),
        "kept_by_year": by(lambda r: r["date"][:4], kept),
        "kept_by_month": by(lambda r: r["date"][:7], kept),
        "kept_by_region": by(lambda r: r["location"]["region"], kept),
        "kept_by_country": by(lambda r: r["location"]["country"], kept),
        "kept_by_topic": by(lambda r: r["theme"], kept),
        "kept_in_thin_months": sum(r["backfill16_priority"]["thin_month"] for r in kept),
        "kept_for_thin_countries": sum(r["backfill16_priority"]["thin_country"] for r in kept),
        "before": {"archive_by_year": before_year,
                   "archive_by_year_region": {str(y): audit["by_year_region"][str(y)] for y in YEARS},
                   "archive_central_bank_topic": {str(y): audit["by_year_topic"][str(y)].get("central_bank")
                                                  for y in YEARS},
                   "thin_months": thin_months},
        "links": {"globe": sum(1 for r in kept if r["links"].get("globe")),
                  "indicator": sum(1 for r in kept if r["links"].get("indicator")),
                  "company": sum(1 for r in kept if r["links"].get("companies")),
                  "facility": sum(1 for r in kept if r["links"].get("facilities"))},
        "licence_hold": sum(1 for r in kept if r["status"] == "licence_hold"),
        "review_confidence": sum(1 for r in kept if r["confidence"] == "review"),
        "packets": packets,
    }
    (OUT / "dedup-report.json").write_text(json.dumps({"drops": drops}, indent=1) + "\n")
    (OUT / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    write_jsonl(OUT / "kept-2016-2018.jsonl.gz", kept)
    (OUT / "report.md").write_text(markdown(report))
    print(json.dumps({k: v for k, v in report.items() if k not in ("before", "kept_by_country", "kept_by_month")},
                     indent=1))


if __name__ == "__main__":
    main()
