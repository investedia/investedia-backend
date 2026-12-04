"""P2 (2019-2021) - adapted from P3's tools/backfill16_p3_reconcile.py - reconcile, link and pack for backfill16 candidates.

Reads every candidates/backfill16/<source>-<YYYY>.jsonl.gz for 2022-2024 on
this branch (plus other agents' branches, already merged as files), drops
duplicates against the published archive, pending v3 packets/articles, the
Azure Codex queue and other backfill16 sources, adds deterministic links
(Globe, facility, company, indicator) and writes packets v3-batch-0400..0499.
Every drop is recorded with a reason. No network, no models.
"""
from __future__ import annotations

import os
import gzip
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_v3_common as C  # noqa: E402

ROOT = C.ROOT
FRONT = Path("/home/user/investedia-frontend/assets/globe")
CAND = ROOT / "data/historical/v3/candidates/backfill16"
PERIODS = {"P1": (("2016", "2017", "2018"), 300, 399), "P2": (("2019", "2020", "2021"), 400, 499),
           "P3": (("2022", "2023", "2024"), 500, 599), "P4": (("2025", "2026"), 600, 699)}
PERIOD = os.environ.get("BACKFILL16_PERIOD", "P2")
OUTDIR = ROOT / f"data/historical/v3/backfill16/{PERIOD}"
PACKETS = ROOT / "data/historical/v3/packets"
YEARS, FIRST, LAST = PERIODS[PERIOD]
SIZE = 100
AZURE_BRANCH = "origin/codex/azure-historical-expansion"
STOP = {"the", "of", "and", "for", "in", "on", "to", "a", "project", "program", "programme", "world", "bank",
        "approves", "phase", "additional", "financing", "development", "s"}
FAC_GENERIC = {"power", "plant", "station", "project", "dam", "hydro", "solar", "wind", "port", "airport",
               "energy", "hydroelectric", "park", "farm", "road", "railway", "line"}
INDICATOR = {"monetary-policy": "policy_rate"}


def norm(text):
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower().replace("’", "'").replace("'", "")).split()


def tokens(text):
    return {t for t in norm(text) if t not in STOP and len(t) > 2}


def load_archive():
    by_country = defaultdict(list)
    for path in sorted(FRONT.glob("library-index/all-*.json")):
        for row in json.loads(path.read_text()):
            t = (row.get("t") or "")[:10]
            if t[:4] in YEARS:
                by_country[row.get("n")].append((t, tokens(row.get("h")), row.get("h"), row.get("id")))
    return by_country


def git_show_gz(ref):
    try:
        raw = subprocess.run(["git", "-C", str(ROOT), "show", ref], capture_output=True, check=True).stdout
        return [json.loads(l) for l in gzip.decompress(raw).decode().splitlines() if l.strip()]
    except Exception:
        return []


def pending_keys():
    keys, ids = set(), set()
    for path in list((ROOT / "data/historical/v3/packets").glob("*.jsonl.gz")) + \
            list((ROOT / "data/historical/v3/articles").glob("**/*.jsonl.gz")):
        if re.search(r"v3-batch-0(4\d\d)", path.name):
            continue  # our own range is rebuilt
        for r in C.read_jsonl(path):
            ids.add(r.get("event_id") or r.get("draft_id"))
            keys.update(r.get("dedup_keys") or [])
    azure = []
    for n in range(128, 286):
        azure += git_show_gz(f"{AZURE_BRANCH}:data/historical/v3/packets/v3-batch-{n:04d}.jsonl.gz")
    for r in azure:
        ids.add(r.get("event_id"))
        keys.update(r.get("dedup_keys") or [])
    return keys, ids, len(azure)


def load_facilities():
    fac = defaultdict(list)
    for p in json.loads((FRONT / "projects.json").read_text())["projects"]:
        fac[p.get("cc")].append((p["n"], f"globe-project:{p['k']}"))
    for p in json.loads((FRONT / "projects-energy.json").read_text())["plants"]:
        fac[p[3]].append((p[1], f"energy-plant:{p[0]}"))
    for p in json.loads((FRONT / "projects-invest.json").read_text())["projects"]:
        if p.get("name") and p.get("id"):
            fac[p.get("cc")].append((p["name"], f"invest-project:{p['id']}"))
    for path in (ROOT / "data/projects/curated").glob("*.json"):
        try:
            for p in json.loads(path.read_text()):
                if isinstance(p, dict) and p.get("name") and p.get("cc"):
                    fac[p["cc"]].append((p["name"], f"project:{p.get('id') or p['name']}"))
        except Exception:
            pass
    table = defaultdict(list)
    for cc, items in fac.items():
        for name, fid in items:
            words = norm(name)
            core = [w for w in words if w not in FAC_GENERIC]
            # Only distinctive names: at least two words and a distinctive core token.
            if len(words) >= 2 and core and len(" ".join(words)) >= 10:
                table[cc].append((" " + " ".join(words) + " ", fid))
    return table


def load_companies():
    by_cik, by_name = {}, {}
    try:
        data = json.loads((ROOT / "data/companies.json").read_text())
        rows = data if isinstance(data, list) else data.get("companies", [])
        for c in rows:
            if c.get("cik"):
                by_cik[str(int(c["cik"]))] = c.get("id") or c.get("symbol")
            if c.get("name"):
                by_name[" ".join(norm(c["name"]))] = c.get("id") or c.get("symbol")
    except Exception:
        pass
    return by_cik, by_name


ARCHIVE_NAME = {"United States": "United States of America", "Russia": "Russian Federation"}
CORP_WORDS = {"ipo": ("ipo", "public offering", "debut", "listing", "go public", "goes public"),
              "bankruptcy": ("bankrupt", "chapter 11", "chapter 7", "insolven", "receivership"),
              "acquisition": ("acqui", "buy", "bought", "deal", "takeover", "merger", "completes"),
              "divestiture": ("sell", "sale", "sold", "divest", "deal", "completes"),
              "deal-agreement": ("deal", "agree", "merger", "acqui", "buy", "takeover"),
              "earnings-turnaround": ("profit", "earnings", "results", "loss", "revenue", "sales"),
              "earnings-loss": ("profit", "earnings", "results", "loss", "revenue", "sales"),
              "revenue-surge": ("profit", "earnings", "results", "revenue", "sales"),
              "revenue-slump": ("profit", "earnings", "results", "revenue", "sales")}
CORP_STOP = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "holdings", "group", "the",
             "and", "international", "global", "energy", "financial", "technologies", "services", "american", "com", "nv", "sa", "ag", "se"}


def corp_dup(rec, archive):
    """Same entity (distinctive company name token in headline) + same event type keyword, +/-3 days."""
    ent = rec.get("entity") or {}
    words = [w for w in norm(ent.get("name", "")) if w not in CORP_STOP and len(w) > 2]
    if not words:
        return None
    need = set(words[:2])  # both leading distinctive name tokens must appear in the headline
    d0 = date.fromisoformat(rec["date"])
    kws = CORP_WORDS.get(rec["event_type"], ())
    for rows in archive.values():
        for t, toks, head, aid in rows:
            if not need <= toks:
                continue
            try:
                if abs((date.fromisoformat(t) - d0).days) > 3:
                    continue
            except ValueError:
                continue
            low = (head or "").lower()
            if any(k in low for k in kws) or (rec.get("entity") or {}).get("tickers", [""])[:1] and False:
                return f"archive {aid}: {head}"
    return None


def archive_dup(rec, archive):
    if rec.get("source_key") == "sec":
        return corp_dup(rec, archive)  # SEC: entity + event-type rule only, no generic token overlap
    name = ARCHIVE_NAME.get(rec["location"]["country"], rec["location"]["country"])
    d0 = date.fromisoformat(rec["date"])
    mine = tokens(rec["headline_seed"]) | tokens(" ".join(rec.get("dedupe_terms", [])[2:3]))
    for t, toks, head, aid in archive.get(name, []):
        try:
            delta = abs((date.fromisoformat(t) - d0).days)
        except ValueError:
            continue
        if delta > 3:
            continue
        overlap = len(mine & toks) / max(1, min(len(mine), len(toks)))
        low = (head or "").lower()
        if rec.get("source_key") == "wb-projects":
            # Same entity (World Bank) + same event type (approval) + same country within 3 days.
            if "world bank" in low and ("approv" in low or overlap >= 0.5):
                return f"archive {aid}: {head}"
            continue
        if rec.get("event_type") == "policy-rate-change":
            # Same central bank/country + rate decision keyword within 3 days.
            bank = (rec.get("dedupe_terms") or [""])[0].lower()
            entity = name.lower() in low or (bank and bank in low) or any(
                k in low for k in ("fed ", "federal reserve", "ecb", "boe", "rbi", "central bank"))
            if entity and re.search(r"\brates?\b|interest rate|\blpr\b|basis points|\bbps\b", low):
                return f"archive {aid}: {head}"
            continue
        if overlap >= 0.5:
            return f"archive {aid}: {head}"
    return None


def main():
    archive = load_archive()
    keys, ids, azure_n = pending_keys()
    fac = load_facilities()
    by_cik, by_name = load_companies()
    centroids = json.loads((ROOT / "data/projects/country-centroids.json").read_text())
    recs, screened = [], Counter()
    for path in sorted(CAND.glob("*-*.jsonl.gz")):
        src, year = path.name.rsplit("-", 1)[0], path.name.rsplit("-", 1)[1][:4]
        if year not in YEARS:
            continue
        for r in C.read_jsonl(path):
            r.setdefault("source_key", src)
            recs.append(r)
            screened[src] += 1
    drops, kept, seen = [], [], {}
    links = Counter()
    for r in sorted(recs, key=lambda r: (r["date"], r["event_id"])):
        reason = None
        if r["event_id"] in ids or any(k in keys for k in r.get("dedup_keys", [])):
            reason = "already pending in v3 packets/articles or Azure queue"
        elif r["event_id"] in seen:
            reason = f"duplicate of {seen[r['event_id']]} in backfill16"
        else:
            reason = archive_dup(r, archive)
        if reason:
            drops.append({"event_id": r["event_id"], "source": r["source_key"], "date": r["date"], "reason": reason})
            continue
        seen[r["event_id"]] = r["source_key"]
        # Globe link
        cc = r["countries"][0]
        info = C._COUNTRIES or C._load_countries()
        ci = info.get(cc, {})
        globe = {"iso2": cc, "iso3": ci.get("iso3"), "region": r["location"]["region"],
                 "lat": r["location"]["lat"], "lon": r["location"]["lon"]}
        if cc in centroids:
            globe["centroid"] = centroids[cc][0]
        r.setdefault("links", {})["globe"] = globe
        links["globe"] += 1
        # Facility link: exact distinctive facility name inside the event text, same country.
        text = " " + " ".join(norm(r["headline_seed"] + " " + " ".join(r.get("dedupe_terms", [])))) + " "
        hits = sorted({fid for name, fid in fac.get(cc, []) if name in text})
        if hits and len(hits) <= 3:
            r["links"]["projects"] = sorted(set(r["links"].get("projects", [])) | set(hits))
            links["facility"] += 1
        # Company link: CIK or exact normalised name only.
        cik = str(r.get("cik") or (r.get("entity") or {}).get("cik") or "").lstrip("0")
        comp = by_cik.get(cik) if cik else None
        if r["links"].get("companies"):
            links["company"] += 1
        elif comp:
            r["links"]["companies"] = sorted(set(r["links"].get("companies", [])) | {comp})
            links["company"] += 1
        # Indicator link
        ind = INDICATOR.get(r["theme"]) if r.get("source_key", "").startswith("bis") else None
        if ind:
            r["links"].setdefault("assets", []).append(f"macro:{cc}:{ind}")
            links["indicator"] += 1
        r["related_keys"] = sorted(set(r.get("related_keys", [])) | set(r.get("dedup_keys", [])))
        r["placeholder"] = C.render_deterministic(r)
        kept.append(r)
    # Pack into our range only.
    for old in PACKETS.glob("v3-batch-04[0-9][0-9].jsonl.gz"):
        old.unlink()
    packets = []
    for i in range(0, len(kept), SIZE):
        n = FIRST + i // SIZE
        if n > LAST:
            raise SystemExit("packet range exhausted")
        pid = f"v3-batch-{n:04d}"
        C.write_jsonl(PACKETS / f"{pid}.jsonl.gz", kept[i:i + SIZE])
        packets.append({"packet": pid, "events": len(kept[i:i + SIZE])})
    OUTDIR.mkdir(parents=True, exist_ok=True)
    (OUTDIR / "dedup-report.json").write_text(json.dumps(
        {"azure_queue_records_checked": azure_n, "pending_keys_checked": len(keys),
         "drops_by_reason": Counter(d["reason"].split(" ")[0] for d in drops), "drops": drops}, indent=1))
    by = lambda f: dict(sorted(Counter(f(r) for r in kept).items()))
    report = {
        "period": "2019-01-01..2021-12-31", "screened_by_source": dict(screened),
        "kept": len(kept), "dropped": len(drops),
        "dropped_by_reason": dict(Counter(d["reason"].split(" ")[0] for d in drops)),
        "by_source": by(lambda r: r["source_key"]), "by_year": by(lambda r: r["date"][:4]),
        "by_month": by(lambda r: r["date"][:7]), "by_region": by(lambda r: r["location"]["region"]),
        "by_country": by(lambda r: r["location"]["country"]), "by_topic": by(lambda r: r["event_type"]),
        "archive_before_by_year": {y: sum(1 for v in archive.values() for t in v if t[0][:4] == y) for y in YEARS},
        "links": dict(links), "packets": packets,
        "review_confidence": sum(r["confidence"] == "review" for r in kept),
    }
    (OUTDIR / "packets-index.json").write_text(json.dumps(packets, indent=1))
    (OUTDIR / "reconcile.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print(json.dumps({k: report[k] for k in ("screened_by_source", "kept", "dropped", "dropped_by_reason", "links", "packets")}))


if __name__ == "__main__":
    main()
