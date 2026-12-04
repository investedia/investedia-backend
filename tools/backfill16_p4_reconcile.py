"""P4 (2025-2026): reconcile backfill16 candidates against the archive and pending queues, link, pack.

Inputs: candidates/backfill16/{fedreg,bis-policy,wb-projects,sec-edgar}-{2025,2026}.jsonl.gz
(other agents' files read from their branches by the caller and placed in the same folder).
Packets: v3-batch-0600.. (P4 range 0600-0699), rule-built placeholders only.
"""
from __future__ import annotations

import glob
import gzip
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backfill16_fedreg  # noqa: F401,E402  (installs the 2026-aware validator)
import historical_v3_common as common  # noqa: E402
from historical_v3_common import ROOT, read_jsonl, render_deterministic  # noqa: E402

V3 = ROOT / "data/historical/v3"
CAND = V3 / "candidates/backfill16"
OUTDIR = V3 / "backfill16/P4"
FRONT = Path("/home/user/investedia-frontend/assets/globe")
YEARS = ("2025", "2026")
FIRST, LAST = 600, 699
STOP = set("the a an of in on to for and with from by at as is its new us u.s. united states notice rule order "
           "certain regulations executive".split())


def tokens(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP and len(w) > 2}


def archive_index():
    idx = defaultdict(list)  # (country name lower, date) -> token sets
    files = sorted(glob.glob(str(FRONT / "library-index/all-*.json")))
    n = 0
    for f in files:
        for a in json.load(open(f)):
            t = (a.get("t") or "")[:10]
            if t[:4] in YEARS:
                idx[t].append((tokens(a.get("h")), (a.get("n") or "").lower(), a.get("h")))
                n += 1
    return idx, n


def pending_keys():
    """Event ids and headline tokens already pending in v3 packets/articles and the Azure queue."""
    ids, heads = set(), defaultdict(list)
    for p in list((V3 / "packets").glob("*.jsonl.gz")) + list((V3 / "articles").rglob("*.jsonl.gz")):
        for r in read_jsonl(p):
            e = r.get("event_id") or r.get("draft_id")
            ids.add(e)
            d = r.get("date", "")
            if d[:4] in YEARS:
                heads[d].append((tokens(r.get("headline_seed") or r.get("headline")), "", r.get("headline_seed")))
    try:
        names = subprocess.run(["git", "ls-tree", "-r", "--name-only", "origin/codex/azure-historical-expansion",
                                "data/historical/v3/packets/"], cwd=ROOT, capture_output=True, text=True).stdout.split()
        for name in names:
            if not name.endswith(".jsonl.gz"):
                continue
            blob = subprocess.run(["git", "show", f"origin/codex/azure-historical-expansion:{name}"], cwd=ROOT,
                                  capture_output=True).stdout
            for line in gzip.decompress(blob).decode().splitlines():
                r = json.loads(line)
                ids.add(r.get("event_id"))
                d = r.get("date", "")
                if d[:4] in YEARS:
                    heads[d].append((tokens(r.get("headline_seed")), "", r.get("headline_seed")))
    except Exception as error:  # branch missing locally
        print("azure queue unavailable:", error, file=sys.stderr)
    return ids, heads


def near(day, idx, days=3):
    d0 = date.fromisoformat(day)
    for k in range(-days, days + 1):
        yield from idx.get((d0 + timedelta(days=k)).isoformat(), [])


def match(rec, idx):
    mine = tokens(rec["headline_seed"])
    names = {rec["location"]["country"].lower()} | {c.lower() for c in rec.get("dedupe_terms", [])}
    for toks, country, head in near(rec["date"], idx):
        if not toks or not mine:
            continue
        overlap = len(mine & toks) / min(len(mine), len(toks))
        same_place = not country or country in names or any(n and n in country for n in names)
        if overlap >= 0.6 and same_place and len(mine & toks) >= 3:
            return head
    return None


TOPIC_WORDS = {"policy-rate": re.compile(r"(cuts?|hikes?|raises?|lowers?|holds?|keeps?|leaves?|policy|interest|benchmark|key) (\w+ )?rates?|rate (cut|hike|decision)", re.I),
               "trade": re.compile(r"tariff|dut(y|ies)|import|anti-?dumping|trade", re.I),
               "sanctions": re.compile(r"sanction|blocking|ofac", re.I),
               "export": re.compile(r"entity list|export control|chip", re.I)}


def topic_key(rec):
    et = rec["event_type"]
    if "rate" in et:
        return "policy-rate"
    if "sanction" in et:
        return "sanctions"
    if "export" in et:
        return "export"
    if et.startswith("trade"):
        return "trade"
    return None


CORP_WORDS = {"acquisition": r"acqui|buy|deal|merge|takeover", "divestiture": r"sell|sale|divest|deal|spin",
              "deal-agreement": r"acqui|buy|deal|merge|agree", "bankruptcy": r"bankrupt|chapter 11|insolven",
              "ipo": r"\bipo\b|listing|debut|public", "earnings-loss": r"loss|results|earnings|quarter|profit",
              "earnings-turnaround": r"profit|results|earnings", "revenue-surge": r"revenue|sales|results|earnings",
              "revenue-slump": r"revenue|sales|results|earnings"}
SUFFIX = re.compile(r"\b(inc|corp|corporation|co|ltd|plc|holdings?|group|company|sa|nv|ag|se|llc|lp|the)\b\.?", re.I)


def corporate_match(rec, idx):
    name = (rec.get("entity") or {}).get("name")
    pat = CORP_WORDS.get(rec["event_type"])
    if not name or not pat:
        return None
    core = SUFFIX.sub(" ", name).strip(" ,.&")
    core = re.sub(r"\s+", " ", core)
    if len(core) < 3:
        return None
    rx = re.compile(r"(?<!\w)" + re.escape(core) + r"(?!\w)", re.I)
    days = 3 if rec["event_type"] not in ("revenue-surge", "revenue-slump", "earnings-loss", "earnings-turnaround") else 7
    for _, _, head in near(rec["date"], idx, days):
        if head and rx.search(head) and re.search(pat, head, re.I):
            return head
    return None


def event_match(rec, idx):
    """Same entity + same event type within +-3 days, archive keyword match (news already covers it)."""
    if rec.get("entity"):
        return corporate_match(rec, idx)
    key = topic_key(rec)
    if not key:
        return None
    word = TOPIC_WORDS[key]
    country = rec["location"]["country"].lower()
    mine = tokens(rec.get("fedreg", {}).get("title") or rec["headline_seed"])
    for toks, n, head in near(rec["date"], idx, 1 if key != "policy-rate" else 3):
        if not head or not word.search(head):
            continue
        hl = head.lower()
        if key == "policy-rate":
            if country in hl or (n == country and "central bank" in hl):
                return head
        elif len(mine & toks) >= 2 and (country in hl or n in (country, "united states of america")):
            return head
    return None


def centroid_link(rec):
    table = common._COUNTRIES or common._load_countries()
    iso2 = rec["countries"][0] if rec["countries"] else None
    info = next((v for v in table.values() if v["name"] == rec["location"]["country"]), None)
    return {"iso2": info["iso2"] if info else iso2, "iso3": info["iso3"] if info else None,
            "region": rec["location"]["region"], "lat": rec["location"]["lat"], "lon": rec["location"]["lon"]}


def main():
    idx, archive_n = archive_index()
    ids, pend = pending_keys()
    files = [p for y in YEARS for p in sorted(CAND.glob(f"*-{y}.jsonl.gz"))]
    kept, drops, screened = [], [], Counter()
    seen_ids = set()
    for path in files:
        src = path.name.rsplit("-", 1)[0]
        for rec in read_jsonl(path):
            screened[src] += 1
            if rec["date"][:4] not in YEARS:
                continue
            reason = None
            if rec["event_id"] in seen_ids:
                reason = "duplicate within candidates"
            elif rec["event_id"] in ids:
                reason = "already pending in v3 packets/articles or Azure queue (event id)"
            else:
                hit = match(rec, idx)
                if not hit and rec["date"] >= "2025-01-01":
                    hit = event_match(rec, idx)
                if hit:
                    reason = f"published archive match: {hit}"
                else:
                    hit = match(rec, pend)
                    if hit:
                        reason = f"pending queue headline match: {hit}"
            if reason:
                drops.append({"event_id": rec["event_id"], "source": src, "reason": reason})
                continue
            seen_ids.add(rec["event_id"])
            rec = dict(rec)
            rec.setdefault("links", {})
            rec["links"].setdefault("globe", centroid_link(rec))
            rec["status"] = "eligible"
            rec["dedupe"] = {"checked": ["archive", "v3-packets", "v3-articles", "azure-queue", "backfill16"]}
            rec["placeholder_article"] = render_deterministic(rec)
            rec["_src"] = src
            kept.append(rec)
    # gap priority: thin countries first (archive count for the year), then date
    arc_country = Counter()
    for v in idx.values():
        for _, c, _ in v:
            arc_country[c] += 1
    alias = {"united states": "united states of america", "south korea": "korea, republic of"}

    def arc(r):
        c = r["location"]["country"].lower()
        return max(arc_country[c], arc_country[alias.get(c, c)])
    kept.sort(key=lambda r: (arc(r) >= 5, r["date"], r["event_id"]))
    OUTDIR.mkdir(parents=True, exist_ok=True)
    from historical_v3_plan import write_packet  # noqa: E402
    packets = []
    for i in range(0, len(kept), 100):
        n = FIRST + i // 100
        if n > LAST:
            print("packet range exhausted", file=sys.stderr)
            break
        rows = [{k: v for k, v in r.items() if k != "_src"} for r in kept[i:i + 100]]
        name = f"v3-batch-{n:04d}"
        write_packet(name, rows, "P4 backfill16 2025-2026; rule-built placeholders; awaiting owner approval")
        packets.append({"packet": name, "records": len(rows)})
    (OUTDIR / "dedup-report.json").write_text(json.dumps({"dropped": len(drops), "by_reason": Counter(
        d["reason"].split(":")[0] for d in drops), "drops": drops}, indent=1, default=dict) + "\n")
    (OUTDIR / "packets-index.json").write_text(json.dumps(packets, indent=1) + "\n")
    links = Counter()
    for r in kept:
        links["globe"] += 1
        links["company"] += bool(r["links"].get("companies"))
        links["facility"] += bool(r["links"].get("projects"))
        links["indicator"] += bool(r["links"].get("assets"))
    summary = {
        "period": "2025-01-01..2026-12-04", "archive_articles_in_period": archive_n,
        "screened_by_source": screened, "kept": len(kept), "dropped": len(drops),
        "kept_by_source": Counter(r["_src"] for r in kept),
        "kept_by_year": Counter(r["date"][:4] for r in kept),
        "kept_by_month": dict(sorted(Counter(r["date"][:7] for r in kept).items())),
        "kept_by_region": Counter(r["location"]["region"] for r in kept),
        "kept_by_topic": Counter(r.get("topic") or r["event_type"] for r in kept),
        "kept_by_country_top": dict(Counter(r["location"]["country"] for r in kept).most_common(40)),
        "kept_in_thin_countries": sum(arc(r) < 5 for r in kept),
        "archive_by_region_before": Counter(), "links": links, "packets": packets,
    }
    (OUTDIR / "report.json").write_text(json.dumps(summary, indent=1, default=dict) + "\n")
    print(json.dumps({k: summary[k] for k in ("screened_by_source", "kept", "dropped", "kept_by_source",
                                              "kept_by_year", "links", "packets")}, default=dict))


if __name__ == "__main__":
    main()
