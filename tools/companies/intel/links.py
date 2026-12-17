"""Connect directory companies to news, projects, parents/subsidiaries (deterministic, offline).

News: the company's name appears in an Investedia headline (normalised, whole-word). One-word names need >= 5 letters,
must not be a common word, and the article country must equal the company country. Multi-word names (>= 10 letters)
may match articles from any country. Links are candidates with the rule recorded; nothing is merged.
Projects: owner/operator names in frontend projects.json and projects-energy.json equal the company's normalised name.
Parents: GLEIF direct/ultimate parent LEI inside the directory (or an existing Investedia company by Wikidata ID).

Usage:
  python3 tools/companies/intel/links.py COMPANIES_JSON FRONTEND_DIR OUT_JSON [--existing-wd companies-wd.json]
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import norm_name  # noqa: E402

COMMON = set("""group bank holding holdings energy power capital global national international general united american
first new industries industrial invest investment development company trust oil gas mining metals steel cement
telecom airlines airline airport hotel hotels foods food motors auto pharma media insurance finance financial
""".split())
MAX_NEWS = 25


def name_keys(r: dict) -> list[str]:
    keys = {norm_name(r.get("name")), norm_name(r.get("legal_name"))}
    return sorted(k for k in keys if k)


def key_ok(k: str, same_country: bool) -> bool:
    toks = k.split()
    if len(toks) == 1:
        return same_country and len(k) >= 5 and k not in COMMON
    if all(t in COMMON for t in toks):
        return False
    return same_country or len(k) >= 10


def link_news(records: list[dict], frontend: Path) -> dict:
    index = collections.defaultdict(list)  # first token -> [(key tokens, record id, country name)]
    for r in records:
        for k in name_keys(r):
            index[k.split()[0]].append((k.split(), r["id"], r["country"]))
    hits = collections.defaultdict(list)
    for f in sorted(glob.glob(str(frontend / "assets/globe/library-index/all-*.json"))):
        for a in json.load(open(f)):
            toks = norm_name(a.get("h")).split()
            country = a.get("n")
            for i, t in enumerate(toks):
                for ktoks, rid, rc in index.get(t, ()):
                    if toks[i:i + len(ktoks)] == ktoks and key_ok(" ".join(ktoks), country == rc):
                        hits[rid].append((a.get("t") or "", a["id"], " ".join(ktoks)))
    out = {}
    for rid, xs in hits.items():
        xs = sorted(set(xs), reverse=True)[:MAX_NEWS]
        out[rid] = [{"article": aid, "at": t, "rule": "headline name match: " + k} for t, aid, k in xs]
    return out


def link_projects(records: list[dict], frontend: Path) -> dict:
    by_key = collections.defaultdict(list)
    for r in records:
        for k in name_keys(r):
            if len(k) >= 4:
                by_key[k].append(r["id"])
    out = collections.defaultdict(list)
    p = frontend / "assets/globe/projects.json"
    if p.exists():
        for pr in json.load(open(p))["projects"]:
            for o in pr.get("own") or []:
                for rid in by_key.get(norm_name(o.get("name")), []):
                    out[rid].append({"project": pr["k"], "name": pr["n"], "role": o.get("role"), "source": "projects.json"})
    e = frontend / "assets/globe/projects-energy.json"
    if e.exists():
        E = json.load(open(e))
        fi = {f: i for i, f in enumerate(E["fields"])}
        for row in E["plants"]:
            owner = row[fi["owner"]] or ""
            for part in re.split(r";|,(?![^\[]*\])", owner):
                nm = re.sub(r"\[.*?\]", "", part).strip()
                for rid in by_key.get(norm_name(nm), []):
                    stake = re.search(r"\[([\d.]+%)\]", part)
                    out[rid].append({"project": row[fi["id"]], "name": row[fi["name"]], "role": "owner", "stake": stake.group(1) if stake else None,
                                     "source": "projects-energy.json (GEM, CC BY 4.0)"})
    return {k: sorted(v, key=lambda x: x["project"])[:50] for k, v in out.items()}


def link_parents(records: list[dict], existing_wd: list[dict]) -> dict:
    by_lei = {r["ids"]["lei"]: r["id"] for r in records if (r.get("ids") or {}).get("lei")}
    by_qid_existing = {x["q"]: x.get("n") for x in existing_wd}
    out = {}
    for r in records:
        rel = r.get("relationships") or {}
        parent = None
        for key in ("gleif_direct_parent", "gleif_ultimate_parent"):
            if rel.get(key) and rel[key] in by_lei:
                parent = {"directory_id": by_lei[rel[key]], "via": key}
                break
        if not parent:
            for q in rel.get("wikidata_parent") or []:
                if q in by_qid_existing:
                    parent = {"existing_investedia_wikidata": q, "name": by_qid_existing[q], "via": "Wikidata P749"}
                    break
        if parent:
            out[r["id"]] = parent
    subs = collections.defaultdict(list)
    for rid, p in out.items():
        if p.get("directory_id"):
            subs[p["directory_id"]].append(rid)
    return {"parents": out, "subsidiaries": {k: sorted(v) for k, v in subs.items()}}


def apply(records: list[dict], frontend: Path, existing_wd: list[dict]) -> dict:
    news = link_news(records, frontend)
    projects = link_projects(records, frontend)
    fam = link_parents(records, existing_wd)
    for r in records:
        r.setdefault("links", {})
        r["links"]["news"] = news.get(r["id"], [])
        r["links"]["projects"] = projects.get(r["id"], [])
        r["links"]["parent_in_directory"] = fam["parents"].get(r["id"])
        r["links"]["subsidiaries_in_directory"] = fam["subsidiaries"].get(r["id"], [])
        r["links"].setdefault("events", [])
    return {"with_news": len(news), "news_links": sum(len(v) for v in news.values()), "with_projects": len(projects),
            "with_parent": len(fam["parents"]), "parents_with_subsidiaries": len(fam["subsidiaries"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("companies", type=Path)
    ap.add_argument("frontend", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--existing-wd", type=Path)
    a = ap.parse_args()
    doc = json.load(open(a.companies))
    ex = json.load(open(a.existing_wd))["companies"] if a.existing_wd else []
    stats = apply(doc["companies"], a.frontend, ex)
    doc["link_stats"] = stats
    json.dump(doc, open(a.out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(stats)


if __name__ == "__main__":
    main()
