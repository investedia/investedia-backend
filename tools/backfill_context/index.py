"""Evidence index: every record a pack can cite, built once per frontend snapshot and reused.

Reads only published frontend files (backfill library, history archive, registry, prices). The index is cached as a
pickle named by the SHA-256 of its inputs, so repeated batches on the same snapshot load it in seconds.
"""
import collections
import glob
import hashlib
import json
import os
import pickle
import re
import time

from .common import norm_company

INPUTS = ["assets/globe/library-days/2*.json", "assets/history/articles/*.json", "assets/globe/iso.json",
          "assets/globe/companies-wd.json", "data/companies.json", "data/registry.json", "assets/hist/*.json",
          "assets/globe/economy-history/*.json"]
INDEX_VERSION = "index-1"


def input_digest(fe):
    h = hashlib.sha256(INDEX_VERSION.encode())
    for pat in INPUTS:
        for f in sorted(glob.glob(os.path.join(fe, pat))):
            h.update(os.path.relpath(f, fe).encode())
            with open(f, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
    return h.hexdigest()


def load_or_build(fe, cache_dir, log=print):
    """Return (index, digest). Reuses <cache_dir>/index-<digest16>.pkl when the inputs are unchanged."""
    t = time.time()
    dg = input_digest(fe)
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"index-{dg[:16]}.pkl")
    if os.path.exists(path):
        with open(path, "rb") as f:
            ix = pickle.load(f)
        log(f"index: reused {os.path.basename(path)} ({time.time() - t:.1f}s)")
        return ix, dg
    ix = build(fe)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        pickle.dump(ix, f, protocol=5)
    os.replace(tmp, path)
    for old in glob.glob(os.path.join(cache_dir, "index-*.pkl")):
        if old != path:
            os.remove(old)
    log(f"index: built {os.path.basename(path)} in {time.time() - t:.1f}s · news {len(ix['news'])} · archive {len(ix['arch'])}")
    return ix, dg


def build(FE):
    J = lambda p: json.load(open(os.path.join(FE, p)))


    iso = J("assets/globe/iso.json")
    iso.update({"United States of America": "US", "United States": "US", "UK": "GB", "Russia": "RU",
                "South Korea": "KR", "Czech Republic": "CZ", "Czechia": "CZ", "Ivory Coast": "CI",
                "Côte d'Ivoire": "CI", "Vietnam": "VN", "Iran": "IR", "Syria": "SY", "Taiwan": "TW",
                "Democratic Republic of the Congo": "CD", "Tanzania": "TZ", "Bolivia": "BO", "Laos": "LA"})
    EURO = {"AT", "BE", "CY", "DE", "EE", "ES", "FI", "FR", "GR", "HR", "IE", "IT", "LT", "LU", "LV", "MT", "NL",
            "PT", "SI", "SK"}

    # ---------- backfill / news library ----------
    news = {}
    for f in sorted(glob.glob(os.path.join(FE, "assets/globe/library-days/2*.json"))):
        for a in json.load(open(f)).values():
            loc = a.get("location") or {}
            news[a["id"]] = {
                "id": a["id"], "date": (a.get("published_at") or "")[:10], "headline": a.get("headline"),
                "summary": a.get("summary"), "why": a.get("why"), "why_moved": a.get("why_moved"),
                "category": a.get("category"), "event_type": a.get("event_type"),
                "country": loc.get("country"), "cc": iso.get(loc.get("country") or "", None), "place": loc.get("place"),
                "entities": [{"name": e.get("name"), "ticker": e.get("ticker"), "kind": e.get("kind")}
                             for e in a.get("entities") or []],
                "impacts": a.get("impacts") or [], "source": a.get("source"), "sources": a.get("sources"),
                "backfilled": bool(a.get("backfilled")), "ai_summary": a.get("ai_summary"),
                "provenance": (a.get("backfill_provenance") or {}).get("version"),
                "market_moving": a.get("market_moving"), "official": a.get("official"),
            }

    # ---------- published historical archive ----------
    arch = {}
    for f in sorted(glob.glob(os.path.join(FE, "assets/history/articles/*.json"))):
        for r in json.load(open(f))["rows"]:
            arch[r["id"]] = {
                "id": r["id"], "date": r.get("date"), "headline": r.get("headline"), "summary": r.get("summary"),
                "body": r.get("body") or [], "event_type": r.get("event_type"), "category": r.get("category"),
                "countries": r.get("countries") or [],
                "companies": [{"name": c.get("name"), "ticker": c.get("ticker"), "qid": c.get("qid"),
                               "cik": c.get("cik"), "lei": c.get("lei")} for c in r.get("companies") or []],
                "assets": r.get("assets") or [], "sources": r.get("sources") or [],
                "attribution": r.get("attribution"), "context": (r.get("context") or {}).get("text"),
                "ai_written": r.get("ai_written"), "macro_charts": r.get("macro_charts") or [],
            }

    # ---------- series extracted from official archive records ----------
    growth = collections.defaultdict(dict)     # cc -> {year: (value, source_article_id)}
    inflation = collections.defaultdict(dict)  # cc -> {year: (value, source_article_id)}
    rates = collections.defaultdict(list)      # cc -> [article ids], central-bank decisions (BIS)
    fx = collections.defaultdict(list)         # cc -> [article ids], currency moves (BIS)
    commod = collections.defaultdict(list)     # commodity word -> [article ids] (World Bank Pink Sheet)
    INFL = re.compile(r"[Ii]nflation (?:was|of) (-?\d+(?:\.\d+)?)% in (\d{4})")
    for r in arch.values():
        ccs = r["countries"]
        for c in r["macro_charts"]:
            if c.get("indicator") == "NY.GDP.MKTP.KD.ZG" and len(ccs) == 1:
                for y, v in c.get("points") or []:
                    growth[ccs[0]].setdefault(int(y), (v, r["id"]))
        if len(ccs) == 1:
            for v, y in INFL.findall(" ".join(r["body"])):
                if any("FP.CPI" in (s.get("url") or "") or "World Development" in (s.get("name") or "") for s in r["sources"]):
                    inflation[ccs[0]].setdefault(int(y), (float(v), r["id"]))
        et = r["event_type"] or ""
        if et == "central-bank-meeting":
            for cc in ccs:
                rates[cc].append(r["id"])
        if et in ("currency-move", "bilateral-fx-rise"):
            for cc in ccs:
                fx[cc].append(r["id"])
        if et in ("commodity-prices", "commodity-price-episode"):
            m = re.search(r"(?:average|The) ([A-Za-z .,()0-9-]+?) price", r["headline"] or "")
            key = (m.group(1) if m else r["headline"] or "").lower()
            for w in ("crude oil", "brent", "gold", "copper", "aluminum", "aluminium", "wheat", "maize", "rice",
                      "coffee", "cocoa", "sugar", "natural gas", "coal", "iron ore", "nickel", "zinc", "silver",
                      "palm oil", "soybean", "cotton", "tea", "rubber", "platinum", "lead", "tin"):
                if w in key:
                    commod[w].append(r["id"])
    for cc in EURO:  # euro-area members: ECB decisions are filed under "EU"
        rates[cc] = rates.get(cc, []) + [i for i in rates.get("EU", []) if i not in rates.get(cc, [])]
    for d in (rates, fx):
        for k in d:
            d[k].sort(key=lambda i: arch[i]["date"])

    # latest-only WDI values held by the economy layer (country-basics / economy-history)
    econ_latest = {}
    for f in glob.glob(os.path.join(FE, "assets/globe/economy-history/*.json")):
        d = json.load(open(f))
        econ_latest[d.get("country")] = {k: v.get("values") for k, v in (d.get("series") or {}).items()}

    # ---------- company registry ----------
    reg = {}
    for c in J("assets/globe/companies-wd.json")["companies"]:
        reg.setdefault(norm_company(c["n"]), {"name": c["n"], "qid": c["q"], "cc": (c.get("cc") or "").upper(),
                                              "sector": c.get("s"), "desc": c.get("d"), "src": "Wikidata"})
    pages = {}
    for c in J("data/companies.json")["companies"]:
        k = norm_company(c.get("legal_name") or c["name"])
        pages[k] = {"slug": c["slug"], "name": c["name"], "country": c.get("country"), "sector": c.get("sector"),
                    "hq": c.get("hq"), "public": c.get("public")}
        pages.setdefault(norm_company(c["name"]), pages[k])
    tick = {}
    for k, a in J("data/registry.json")["assets"].items():
        if a.get("class") in ("stock", "equity"):
            tick[norm_company(a.get("name"))] = a.get("id")

    # company mention index across news + archive (by normalised name)
    mentions = collections.defaultdict(list)
    for a in news.values():
        for e in a["entities"]:
            if e["kind"] in (None, "company") and e["name"]:
                mentions[norm_company(e["name"])].append(("n", a["id"]))
    for r in arch.values():
        for c in r["companies"]:
            if c["name"]:
                mentions[norm_company(c["name"])].append(("h", r["id"]))
    # headline mentions in the archive for registry-known names (≥ 2 words or ≥ 6 letters, to avoid noise)
    known = {k for k in set(mentions) | set(pages) if k and (len(k) >= 6 or " " in k)}

    # ---------- prices ----------
    prices = {}
    for f in glob.glob(os.path.join(FE, "assets/hist/*.json")):
        d = json.load(open(f))
        if d.get("weekly"):
            prices[d["s"]] = {"src": d.get("src"), "weekly": d["weekly"]}

    # by-country/by-date index for news
    by_cc = collections.defaultdict(list)
    for a in news.values():
        if a["cc"]:
            by_cc[a["cc"]].append(a["id"])
    for k in by_cc:
        by_cc[k].sort(key=lambda i: news[i]["date"])
    arch_by_cc = collections.defaultdict(list)
    for r in arch.values():
        for cc in r["countries"]:
            arch_by_cc[cc].append(r["id"])
    for k in arch_by_cc:
        arch_by_cc[k].sort(key=lambda i: arch[i]["date"] or "")

    return {"news": news, "arch": arch, "growth": dict(growth), "inflation": dict(inflation), "rates": dict(rates),
                "fx": dict(fx), "commod": dict(commod), "econ_latest": econ_latest, "reg": reg, "pages": pages,
                "tick": tick, "mentions": dict(mentions), "known": known, "prices": prices, "by_cc": dict(by_cc),
                "arch_by_cc": dict(arch_by_cc), "iso": iso}
