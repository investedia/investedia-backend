"""More country-year energy shifts from US EIA International Energy Statistics (2000-2025).

Source: the same key-free EIA bulk file as ``historical_v3_energy.py``
(https://www.eia.gov/opendata/bulk/INTL.zip). EIA data are US-government public domain; attribution
"U.S. Energy Information Administration". No other licence check is needed (decision table: ``LICENCE``).

Families (event_id ``eia-<family>-<ISO2>-YYYY``), all absent from ``historical_v3_energy.py``:

  hydro-generation        hydroelectricity net generation, billion kilowatthours (33-12, BKWH)
  electricity-consumption electricity net consumption, BKWH (2-2)
  gas-exports/-imports    dry natural gas exports / imports, billion cubic meters (26-4 / 26-3, BCM)
  coal-exports/-imports   coal exports / imports, 1000 metric tons stated as million metric tons (7-4 / 7-3)
  refined-production      refined petroleum products production, thousand barrels per day (54-1, TBPD;
                          the file's series end in 2014)

Requested families that ``historical_v3_energy.py`` already covers are NOT repeated here: nuclear generation
(27-12), total electricity generation (2-12), coal consumption (7-2), natural gas production (26-1); total
petroleum and other liquids production (53-1) is left out as the equivalent of its crude oil production family.

A country-year becomes a candidate when, for a family:
  * the year-on-year change is 25% or more, at least 2.5x the country's own median yearly change, and the
    country is above a material size (SIZE) in the current year for a rise or the previous year for a fall;
  * it enters or leaves the global top 10, or becomes #1 (ranked over real countries only, and only when the
    number of reporting countries differs by 10% or less between the two years, at material size);
  * it first crosses a round milestone (previous printed value below it, current printed value at or above it).
Zeros are gaps in the EIA file: no event on a level that prints as zero or on a fall to under 5% of the
previous year. Events are capped per country-family (2, high-income 1), most unusual first. Electricity
consumption is skipped where the energy adapter already has an electricity-generation event that year.

    python tools/historical_v3_energy2.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import re
import zipfile
from collections import Counter

from historical_v3_common import (ROOT, countries, fact, fetch, possessive, read_jsonl, record, source,
                                  with_article, write_jsonl)
from historical_v3_economy import cap_events, has_zero, income_levels, typical_move

URL = "https://www.eia.gov/opendata/bulk/INTL.zip"
ATTRIBUTION = "U.S. Energy Information Administration"
LICENCE = {"EIA International Energy Statistics (all series)":
           {"licence": "US government public domain", "ok": True,
            "reason": "US federal government work (17 U.S.C. 105); attribution to EIA requested"}}

# family -> (series prefix, unit code, theme, divisor, unit text, decimals, label, short label, plural)
FAMILIES = {
    "hydro-generation": ("33-12", "BKWH", "infrastructure", 1, "billion kilowatthours", 1,
                         "hydroelectricity net generation", "hydropower output", False),
    "electricity-consumption": ("2-2", "BKWH", "infrastructure", 1, "billion kilowatthours", 1,
                                "electricity net consumption", "electricity use", False),
    "gas-exports": ("26-4", "BCM", "commodities", 1, "billion cubic meters", 1,
                    "dry natural gas exports", "gas exports", True),
    "gas-imports": ("26-3", "BCM", "commodities", 1, "billion cubic meters", 1,
                    "dry natural gas imports", "gas imports", True),
    "coal-exports": ("7-4", "MT", "commodities", 1000, "million metric tons", 1,
                     "coal exports", "coal exports", True),
    "coal-imports": ("7-3", "MT", "commodities", 1000, "million metric tons", 1,
                     "coal imports", "coal imports", True),
    "refined-production": ("54-1", "TBPD", "commodities", 1, "thousand barrels per day", 0,
                           "refined petroleum products production", "refinery output", False),
}
CONTEXT = {"electricity-generation": ("2-12", "BKWH")}
SIZE = {"hydro-generation": 10, "electricity-consumption": 20, "gas-exports": 5, "gas-imports": 5,
        "coal-exports": 5, "coal-imports": 5, "refined-production": 100}
MILESTONES = {"hydro-generation": (50, 100, 200, 500, 1000), "electricity-consumption": (100, 500, 1000, 5000),
              "gas-exports": (10, 50, 100, 200), "gas-imports": (10, 50, 100, 200),
              "coal-exports": (50, 100, 200, 500), "coal-imports": (50, 100, 200),
              "refined-production": (1000, 2000, 5000, 10000)}
# equivalent families in other adapters: same country-year there means skip here
COVERED = {"electricity-consumption": ("eia-electricity-generation-",)}
CHANGE_MIN, TOP, CAP, CAP_HIC = 0.25, 10, 2, 1
# countries that did not exist before these years (values before then are back-cast estimates)
BORN = {"SS": 2011, "ME": 2006, "TL": 2002, "CW": 2010, "SX": 2010, "XK": 2008}


def parse_value(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def load(blob, iso3_codes):
    wanted = {(p[0], p[1]): k for k, p in FAMILIES.items()}
    wanted.update({v: k for k, v in CONTEXT.items()})
    out = {k: {} for k in [*FAMILIES, *CONTEXT]}
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        with archive.open(archive.namelist()[0]) as handle:
            for raw in io.TextIOWrapper(handle, encoding="utf-8"):
                if not raw.startswith('{"series_id":"INTL.'):
                    continue
                head = raw[len('{"series_id":"INTL.'):].split('"', 1)[0]
                if not head.endswith(".A"):
                    continue
                parts = head[:-2].split("-")
                if len(parts) != 4:
                    continue
                key = wanted.get((f"{parts[0]}-{parts[1]}", parts[3]))
                if key is None or (parts[2] != "WORL" and parts[2] not in iso3_codes):
                    continue
                out[key][parts[2]] = {int(y): v for y, v in ((y, parse_value(v)) for y, v in json.loads(raw)["data"])
                                      if v is not None}
    return out


# ---------------------------------------------------------------- pure logic
def ranks(by_geo, year):
    rows = sorted(((v[year], g) for g, v in by_geo.items() if g != "WORL" and v.get(year, 0) > 0), reverse=True)
    return {g: i for i, (_, g) in enumerate(rows, 1)}


def comparable(now, before):
    """Ranks only compare when the number of reporting countries differs by 10% or less."""
    return bool(now) and bool(before) and len(now) >= 0.9 * len(before) and len(before) >= 0.9 * len(now)


def fmt(value, dec):
    return f"{value:,.{dec}f}"


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def first_crossing(series, year, milestones, dec):
    """Largest milestone first reached in `year`: every earlier printed value below it, current printed >= it."""
    cur = series.get(year)
    earlier = [v for y, v in series.items() if y < year]
    if cur is None or not earlier or round(series.get(year - 1) or 0, dec) == 0:
        return None
    top = round(max(earlier), dec)
    hit = [m for m in milestones if round(cur, dec) >= m > top]
    return max(hit) if hit else None


def evaluate(key, series, year, rank_now, rank_prev, typical):
    """(kinds, score) for one country/family/year; kinds empty when nothing significant happened."""
    cur, prev = series.get(year), series.get(year - 1)
    dec, size = FAMILIES[key][5], SIZE[key]
    if cur is None or round(cur, dec) == 0:
        return [], 0
    if prev is not None and prev > 0 and cur / prev < 0.05:
        return [], 0
    kinds, score = [], 0.0
    change = cur / prev - 1 if prev and prev > 0 and round(prev, dec) > 0 else None
    if change is not None and abs(change) >= CHANGE_MIN:
        material = cur >= size and prev >= size / 4 if change > 0 else prev >= size
        if material and (typical is None or typical == 0 or abs(change) * 100 >= 2.5 * typical):
            kinds.append("change")
            score += abs(change) * 100 / (typical or 10)
    if rank_now and rank_prev and max(cur, prev or 0) >= size:
        if rank_now == 1 and rank_prev != 1:
            kinds.append("first")
            score += 10
        elif rank_now <= TOP < rank_prev:
            kinds.append("top10-in")
            score += 4
        elif rank_prev <= TOP < rank_now:
            kinds.append("top10-out")
            score += 3
    if first_crossing(series, year, MILESTONES[key], dec):
        kinds.append("milestone")
        score += 5
    return kinds, score


def headline(key, name, year, kinds, cur, prev, milestone):
    _, _, _, _, unit, dec, label, short, many = FAMILIES[key]
    who, pos = with_article(name), possessive(name)
    v = (lambda w: {"passes": "pass", "reaches": "reach"}.get(w, w[:-1])) if many else (lambda w: w)
    pick = sum(map(ord, name + key + str(year))) % 2
    if "first" in kinds:
        return f"{who} becomes the world's largest by {label} in {year}"
    if "milestone" in kinds:
        return [f"{pos} {label} {v('passes')} {fmt(milestone, 0)} {unit} in {year}",
                f"{pos} {short} {v('tops')} {fmt(milestone, 0)} {unit} for the first time in {year}"][pick]
    if "change" in kinds:
        p = abs(cur / prev - 1) * 100
        verb = v("rises") if cur > prev else v("falls")
        return [f"{pos} {label} {verb} {p:.1f}% to {fmt(cur, dec)} {unit} in {year}",
                f"In {year}, {pos} {short} {verb} {p:.1f}% from {fmt(prev, dec)} {unit}"][pick]
    if "top10-in" in kinds:
        return f"{who} enters the global top 10 for {short} in {year}"
    return f"{who} drops out of the global top 10 for {short} in {year}"


# ---------------------------------------------------------------- records
def existing_keys(skip=("energy2-",)):
    """Event ids and dedup keys from every other candidates file and from the pool (minus own prior output)."""
    ids, keys = set(), set()
    for path in glob.glob(str(ROOT / "data/historical/v3/candidates/*.jsonl.gz")):
        if any(s in path for s in skip):
            continue
        for r in read_jsonl(path):
            ids.add(r["event_id"])
            keys.update(r.get("dedup_keys", []))
    pool = ROOT / "data/historical/v3/pool.jsonl.gz"
    if pool.exists():
        own = skip[0].rstrip("-") + "|"
        for r in read_jsonl(pool):
            if not any(k.startswith(own) for k in r.get("dedup_keys", [])):
                ids.add(r["event_id"])
                keys.update(r.get("dedup_keys", []))
    return ids, keys


def build(data, table, start, end, src_meta, existing=(frozenset(), frozenset()), income=None, wdi=None):
    ids, keys = existing
    income = income or {}
    by_iso3 = {i["iso3"]: i for i in table.values() if i["region"] and i["iso2"] not in {"XM"}}
    rows = []
    for key, (prefix, ucode, theme, div, unit, dec, label, short, many) in FAMILIES.items():
        geos = {g: {y: v / div for y, v in s.items()} for g, s in data[key].items()}
        world = geos.get("WORL", {})
        found = {}
        for year in range(start, end + 1):
            now, before = ranks(geos, year), ranks(geos, year - 1)
            if not comparable(now, before):
                now, before = {}, {}
            for geo, series in sorted(geos.items()):
                info = by_iso3.get(geo)
                if info is None or year < BORN.get(info["iso2"], 0):
                    continue
                iso2 = info["iso2"]
                if any(f"{p}{iso2}-{year}" in ids for p in COVERED.get(key, ())):
                    continue
                hist = {y: v for y, v in series.items() if y < year}
                kinds, score = evaluate(key, series, year, now.get(geo), before.get(geo),
                                        typical_move(hist, relative=True))
                if kinds:
                    found.setdefault(geo, []).append(dict(year=year, kinds=kinds, score=score,
                                                          rank=now.get(geo), rank_prev=before.get(geo)))
        for geo, events in sorted(found.items()):
            info = by_iso3[geo]
            hic = income.get(info["iso2"]) == "HIC"
            for ev in sorted(cap_events(events, CAP_HIC if hic else CAP), key=lambda e: e["year"]):
                rec = _record(key, info, geos[geo], world, ev, data, src_meta, prefix, ucode, wdi, hic)
                if rec and rec["event_id"] not in ids and not set(rec["dedup_keys"]) & keys:
                    rows.append(rec)
    return rows


def _record(key, info, series, world, ev, data, src_meta, prefix, ucode, wdi, hic):
    _, _, theme, _, unit, dec, label, short, many = FAMILIES[key]
    iso2, name, geo, year, kinds = info["iso2"], info["name"], info["iso3"], ev["year"], ev["kinds"]
    cur, prev = series[year], series.get(year - 1)
    were = "were" if many else "was"
    milestone = first_crossing(series, year, MILESTONES[key], dec)
    lead = f"EIA data show that {possessive(name)} {label} {were} {fmt(cur, dec)} {unit} in {year}"
    change = cur / prev - 1 if prev and round(prev, dec) > 0 else None
    flags = []
    if prev is not None and round(prev, dec) > 0:
        if change is not None and round(change * 100, 1) != 0 and fmt(prev, dec) != fmt(cur, dec):
            lead += f", {'up' if change > 0 else 'down'} {abs(change) * 100:.1f}% from {fmt(prev, dec)} {unit} in {year - 1}"
        if change is not None and change > 3:
            flags.append("change of more than 300%: check for a series break or reporting gap")
    if prev is None or round(prev, dec) == 0:
        flags.append("no comparable prior-year value: possible new series or reporting gap")
    facts, seen = [fact("F1", lead + ".", "S1")], set()

    def ctx(text, sid="S1"):
        if text not in seen and not has_zero(text) and len(facts) < 5:
            seen.add(text)
            facts.append(fact(f"F{len(facts) + 1}", text, sid, "context"))

    if ev["rank"]:
        text = f"On EIA figures for {label}, {with_article(name)} ranked {ordinal(ev['rank'])} among countries in {year}"
        if ev["rank_prev"]:
            text += f", against {ordinal(ev['rank_prev'])} in {year - 1}"
        ctx(text + ".")
    if world.get(year) and round(cur / world[year] * 100, 1) > 0:
        ctx(f"EIA data put world {label} at {fmt(world[year], dec)} {unit} in {year}, so {with_article(name)} "
            f"accounted for {cur / world[year] * 100:.1f}% of the total.")
    if milestone:
        ctx(f"EIA data show {year} as the first year in which {possessive(name)} {label} reached "
            f"{fmt(milestone, 0)} {unit} or more.")
    total = data["electricity-generation"].get(geo, {}).get(year)
    if key == "hydro-generation" and total and round(cur / total * 100, 1) > 0:
        ctx(f"EIA data show total electricity net generation in {with_article(name)} of {fmt(total, 1)} billion "
            f"kilowatthours in {year}, so hydroelectricity made up {cur / total * 100:.1f}% of it.")
    two = series.get(year - 2)
    if two is not None and round(two, dec) > 0 and fmt(two, dec) not in {fmt(cur, dec), fmt(prev or 0, dec)}:
        ctx(f"EIA data show {possessive(name)} {label} at {fmt(two, dec)} {unit} in {year - 2}.")
    sources = [source("S1", f"EIA International Energy Statistics (INTL.{prefix}-{geo}-{ucode}.A)", URL, "A",
                      "US government public domain", ATTRIBUTION, src_meta[0], src_meta[1],
                      series_id=f"INTL.{prefix}-{geo}-{ucode}.A")]
    if wdi is not None and len(facts) < 5:
        macro = wdi.growth_fact(f"F{len(facts) + 1}", "S2", iso2, name, year)
        if macro and not re.search(r"(?<![\d.])-?0\.0%", macro["text"]):
            facts.append(macro)
            sources.append(wdi.source("S2", "NY.GDP.MKTP.KD.ZG", iso2))
    if sum(f["kind"] == "context" for f in facts) < 2:
        return None
    head = headline(key, name, year, kinds, cur, prev, milestone)
    head = head[0].upper() + head[1:]
    if len(head) > 120:
        head = f"{possessive(name)} {short}: {year} shift in EIA data"
        head = head[0].upper() + head[1:]
    imp = 2 if ("first" in kinds or (ev["rank"] and ev["rank"] <= 3)) else 1
    rec = record(event_id=f"eia-{key}-{iso2}-{year}", day=f"{year}-12-31", precision="year", theme=theme,
                 event_type="energy-shift-" + "-".join(kinds), country=iso2, facts=facts, sources=sources,
                 headline=head, assets=[f"energy:{iso2}:{key}"], dedupe_terms=[name, key],
                 importance=max(1, imp - (1 if hic else 0)))
    rec["dedup_keys"] = [f"energy2|{key}|{iso2}|{year}"]
    rec["related_keys"] = []
    if flags:
        rec["review_flags"] = sorted(set(flags))
    return rec


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/energy2-2000-2025.jsonl.gz")
    args = parser.parse_args()
    from historical_v3_wdi import WDI
    print("Licence check:")
    for name, row in LICENCE.items():
        print(f"  keep    {name}: {row['reason']}")
    print("  (no exclusions: every EIA series is public domain)")
    blob, sha, retrieved = fetch(URL, binary=True)
    table = countries()
    data = load(blob, {i["iso3"] for i in table.values()})
    try:
        wdi = WDI()
    except Exception as error:  # macro context is optional
        print(f"WDI context unavailable: {error}")
        wdi = None
    rows = build(data, table, args.start, args.end, (sha, retrieved), existing_keys(), income_levels(), wdi)
    ids = [r["event_id"] for r in rows]
    assert len(ids) == len(set(ids))
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")
    print("by family:", dict(Counter(r["event_id"][4:].rsplit("-", 2)[0] for r in rows).most_common()))
    print("by region:", dict(Counter(r["location"]["region"] for r in rows).most_common()))
    print("by year:", dict(sorted(Counter(r["date"][:4] for r in rows).items())))
    print("flagged:", sum("review_flags" in r for r in rows))


if __name__ == "__main__":
    main()
