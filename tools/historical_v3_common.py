"""Shared evidence contract for the 2000-2025 historical backfill (v3).

Every adapter turns primary, commercially reusable source data into one
evidence record per historical event. A record carries numbered facts, each
tied to one source. Two writers consume the same record:

* ``render_deterministic`` - fixed rules, no model (the baseline);
* ``tools/historical_v3_generate.py`` - Azure Nano or Mini, whose prose is
  accepted only if every sentence cites fact IDs and every figure, date and
  name it states appears in the cited facts.

Output articles use the schema of the reviewed historical batches in
investedia-frontend PR #370 (``data/historical-articles/*/articles.json``), so
the Historical Explorer and Universal Search consume them unchanged.
Nothing here calls Azure, writes to production or publishes.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "investedia.historical-evidence/v3"
CACHE = Path(os.environ.get("HISTORICAL_V3_CACHE", "/tmp/historical-v3-cache"))
USER_AGENT = "Investedia historical research (contact via repository owner)"

THEMES = {
    # theme -> archive category used by the site
    "monetary-policy": "economy",
    "economic-crisis": "economy",
    "commodities": "commodities",
    "corporate": "companies",
    "geopolitics": "geopolitics",
    "technology": "technology",
    "infrastructure": "economy",
    "markets": "markets",
}
REGIONS = {"asia", "eu", "na", "af", "latam", "me", "oc"}
OCEANIA = {"AU", "NZ", "PG", "FJ", "SB", "VU", "WS", "TO", "KI", "TV", "NR", "FM", "MH", "PW", "NC", "PF", "GU", "AS", "MP"}
NORTH_AFRICA = {"EG", "MA", "DZ", "TN", "LY", "DJ"}
RIGHTS = {
    "A": "Licence allows commercial reuse with attribution (or public domain / CC0).",
    "B": "Reuse allowed by the publisher's terms with attribution; no paywall over the credited content.",
}


# ---------------------------------------------------------------- countries
def _wb_region(entry):
    iso2, region = entry["iso2Code"], entry["region"]["id"]
    if iso2 in OCEANIA:
        return "oc"
    if iso2 in NORTH_AFRICA or region == "SSF":
        return "af"
    return {"EAS": "asia", "SAS": "asia", "ECS": "eu", "LCN": "latam", "MEA": "me", "NAC": "na"}.get(region)


DISPLAY = {"Bahamas, The": "The Bahamas", "Congo, Dem. Rep.": "Democratic Republic of the Congo",
           "Congo, Rep.": "Republic of the Congo", "Egypt, Arab Rep.": "Egypt", "Micronesia, Fed. Sts.": "Micronesia",
           "Gambia, The": "The Gambia", "Hong Kong SAR, China": "Hong Kong", "Iran, Islamic Rep.": "Iran",
           "Korea, Rep.": "South Korea", "Macao SAR, China": "Macao", "St. Martin (French part)": "Saint Martin",
           "Puerto Rico (US)": "Puerto Rico", "Korea, Dem. People's Rep.": "North Korea", "Somalia, Fed. Rep.": "Somalia",
           "Sint Maarten (Dutch part)": "Sint Maarten", "Turkiye": "Türkiye", "Venezuela, RB": "Venezuela",
           "Virgin Islands (U.S.)": "US Virgin Islands", "Yemen, Rep.": "Yemen", "Russian Federation": "Russia",
           "Slovak Republic": "Slovakia", "Kyrgyz Republic": "Kyrgyzstan", "Lao PDR": "Laos", "Viet Nam": "Vietnam",
           "Syrian Arab Republic": "Syria", "Czechia": "Czech Republic", "Brunei Darussalam": "Brunei",
           "St. Lucia": "Saint Lucia", "St. Kitts and Nevis": "Saint Kitts and Nevis",
           "St. Vincent and the Grenadines": "Saint Vincent and the Grenadines", "Cabo Verde": "Cape Verde",
           "West Bank and Gaza": "Palestinian territories"}
THE = {"United States", "United Kingdom", "Netherlands", "Philippines", "euro area", "Czech Republic",
       "United Arab Emirates", "Dominican Republic", "Central African Republic", "Maldives", "Marshall Islands",
       "Solomon Islands", "Cayman Islands", "Faroe Islands", "Palestinian territories", "Democratic Republic of the Congo",
       "Republic of the Congo"}


def with_article(name):
    """'United States' -> 'the United States' for use mid-sentence."""
    return ("the " + name) if name in THE else name


def possessive(name):
    return with_article(name) + ("'" if name.endswith("s") else "'s")


def countries():
    """ISO2 -> name, capital, coordinates and archive region (World Bank list)."""
    rows = json.loads((ROOT / "tools/globe-news/wb-countries.json").read_text())[1]
    table = {}
    for entry in rows:
        if entry["region"]["id"] == "NA" or not entry["latitude"]:
            continue
        table[entry["iso2Code"]] = {
            "iso2": entry["iso2Code"], "iso3": entry["id"],
            "name": DISPLAY.get(entry["name"].strip(), entry["name"].strip()),
            "capital": entry["capitalCity"], "lat": round(float(entry["latitude"]), 2),
            "lon": round(float(entry["longitude"]), 2), "region": _wb_region(entry),
        }
    # Areas the World Bank list does not carry as countries.
    table.setdefault("TW", {"iso2": "TW", "iso3": "TWN", "name": "Taiwan", "capital": "Taipei",
                            "lat": 25.03, "lon": 121.57, "region": "asia"})
    table.setdefault("XM", {"iso2": "XM", "iso3": "EMU", "name": "euro area", "capital": "Frankfurt",
                            "lat": 50.11, "lon": 8.68, "region": "eu"})
    return table


# ---------------------------------------------------------------- fetching
def fetch(url, *, binary=False, max_age_days=30, retries=3, pause=0.0):
    """GET with an on-disk cache. Returns (body, sha256, retrieved_at)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    path, meta = CACHE / key, CACHE / (key + ".json")
    if path.exists() and meta.exists() and time.time() - path.stat().st_mtime < max_age_days * 86400:
        data = path.read_bytes()
        info = json.loads(meta.read_text())
    else:
        last = None
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
                with urllib.request.urlopen(request, timeout=90) as response:
                    data = response.read()
                break
            except Exception as error:  # network errors are retried, then raised
                last = error
                time.sleep(2 * (attempt + 1))
        else:
            raise last
        info = {"url": url, "sha256": hashlib.sha256(data).hexdigest(), "retrieved_at": date.today().isoformat()}
        path.write_bytes(data)
        meta.write_text(json.dumps(info))
        if pause:
            time.sleep(pause)
    return (data if binary else data.decode("utf-8", "replace")), info["sha256"], info["retrieved_at"]


# ---------------------------------------------------------------- records
NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def numbers_in(text):
    """Normalised figures stated in a text ('1,250.50' -> '1250.5')."""
    found = []
    for raw in NUMBER.findall(text):
        value = raw.replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        found.append(value)
    return found


def stable_id(event_id):
    return "h" + hashlib.sha1(event_id.encode()).hexdigest()[:10]


def source(sid, name, url, rights_tier, licence, attribution, sha256, retrieved_at, **extra):
    if not url.startswith("https://"):
        raise ValueError(f"HTTPS source required: {url}")
    if rights_tier not in RIGHTS:
        raise ValueError("Only tier A or B sources are allowed in the backfill")
    return {"id": sid, "name": name, "url": url, "sha256": sha256, "retrieved_at": retrieved_at,
            "rights": {"tier": rights_tier, "licence": licence, "attribution": attribution,
                       "commercial_reuse": True}, **extra}


def fact(fid, text, src, kind="event"):
    return {"id": fid, "kind": kind, "text": text.strip(), "source": src}


def record(*, event_id, day, precision, theme, event_type, country, facts, sources, headline,
           place=None, lat=None, lon=None, companies=(), assets=(), projects=(), extra_countries=(),
           confidence="high", dedupe_terms=(), importance=1):
    table = _COUNTRIES or _load_countries()
    if theme not in THEMES:
        raise ValueError(f"Unknown theme {theme}")
    info = table.get(country)
    if not info or not info["region"]:
        raise ValueError(f"Unknown country {country}")
    rec = {
        "schema": SCHEMA, "id": stable_id(event_id), "event_id": event_id,
        "date": day, "date_precision": precision, "theme": theme, "category": THEMES[theme],
        "event_type": event_type, "importance": importance, "headline_seed": headline,
        "location": {"country": info["name"], "place": place or info["capital"],
                     "lat": lat if lat is not None else info["lat"], "lon": lon if lon is not None else info["lon"],
                     "region": info["region"]},
        "countries": sorted({country, *extra_countries}),
        "facts": facts, "sources": sources,
        "links": {"companies": list(companies), "assets": list(assets), "projects": list(projects),
                  "events": []},
        "confidence": confidence, "dedupe_terms": list(dedupe_terms),
        "published": False, "editorial_status": "candidate",
    }
    validate(rec)
    return rec


_COUNTRIES = {}


def _load_countries():
    _COUNTRIES.update(countries())
    return _COUNTRIES


def validate(rec):
    problems = []
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", rec["date"]):
        problems.append("date")
    elif not "2000-01-01" <= rec["date"] <= "2025-12-31":
        problems.append("date outside 2000-2025")
    if rec["date_precision"] not in {"day", "month", "year"}:
        problems.append("precision")
    if not 20 <= len(rec["headline_seed"]) <= 120:
        problems.append("headline length")
    ids = {s["id"] for s in rec["sources"]}
    if not rec["facts"] or not ids:
        problems.append("facts/sources")
    if any(f["source"] not in ids for f in rec["facts"]):
        problems.append("fact without source")
    if len({f["id"] for f in rec["facts"]}) != len(rec["facts"]):
        problems.append("duplicate fact id")
    if not any(f["kind"] == "event" for f in rec["facts"]):
        problems.append("no event fact")
    if any("�" in f["text"] for f in rec["facts"]):
        problems.append("garbled text")
    if rec["published"]:
        problems.append("published")
    if problems:
        raise ValueError(f"{rec['event_id']}: {', '.join(problems)}")
    return rec


# ---------------------------------------------------------------- rendering
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def human_date(iso, precision="day"):
    y, m, d = (int(x) for x in iso.split("-"))
    if precision == "year":
        return str(y)
    if precision == "month":
        return f"{MONTHS[m - 1]} {y}"
    return f"{d} {MONTHS[m - 1]} {y}"


def render_deterministic(rec):
    """Baseline article: facts in order, grouped into short paragraphs."""
    event = [f["text"] for f in rec["facts"] if f["kind"] == "event"]
    context = [f["text"] for f in rec["facts"] if f["kind"] != "event"]
    body = [" ".join(event)]
    for start in range(0, len(context), 2):
        body.append(" ".join(context[start:start + 2]))
    return to_article(rec, rec["headline_seed"], body, writer="deterministic")


def to_article(rec, headline, body, *, writer, model=None, fact_citations=None):
    tiers = sorted({s["rights"]["tier"] for s in rec["sources"]})
    article = {
        "id": rec["id"], "draft_id": rec["event_id"], "headline": headline,
        "summary": body[0] if len(body[0]) <= 320 else body[0][:317].rsplit(" ", 1)[0] + "…",
        "body": body, "date": rec["date"], "date_precision": rec["date_precision"],
        "category": rec["category"], "theme": rec["theme"], "event_type": rec["event_type"],
        "importance": rec["importance"], "location": rec["location"], "countries": rec["countries"],
        "companies": rec["links"]["companies"], "projects": rec["links"]["projects"],
        "assets": rec["links"]["assets"], "related_events": rec["links"]["events"],
        "sources": [{"name": s["name"], "url": s["url"]} for s in rec["sources"]],
        "attribution": "; ".join(dict.fromkeys(s["rights"]["attribution"] for s in rec["sources"])),
        "rights": {"tier": "B" if "B" in tiers else "A",
                   "basis": sorted({s["rights"]["licence"] for s in rec["sources"]}),
                   "no_paywall": True},  # every v3 source is a free, open public dataset
        "confidence": rec["confidence"], "historical": True,
        "ai_written": writer != "deterministic", "writer": writer, "model": model,
        "fact_citations": fact_citations,
        "editorial_status": "awaiting_owner_approval", "published": False,
    }
    return article


# ---------------------------------------------------------------- io
def write_jsonl(path, rows, *, deterministic=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if deterministic and path.suffix == ".gz":
        with path.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as compressed:
            for row in rows:
                compressed.write((json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        return
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def read_jsonl(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
