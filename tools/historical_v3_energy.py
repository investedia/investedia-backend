"""Country-year energy shifts from US EIA International Energy Statistics (2000-2025).

Source: the key-free EIA bulk file https://www.eia.gov/opendata/bulk/INTL.zip
(one JSON series per line). EIA data are US-government public domain;
attribution "U.S. Energy Information Administration".

Products (annual series):
  oil-production          crude oil incl. lease condensate, thousand barrels per day (57-1, TBPD)
  gas-production/-consumption  dry natural gas, billion cubic meters (26-1 / 26-2, BCM)
  coal-production/-consumption coal, 1000 metric tons, stated as million metric tons (7-1 / 7-2, MT)
  electricity-generation  total electricity net generation, billion kilowatthours (2-12, BKWH);
                          nuclear (27-12) and renewable (29-12) generation give context shares.

A country-year becomes an event when, for a product, any of these hold:
  * the year-on-year change is 20% or more either way and the country is above a
    material size threshold (SIZE) in either year;
  * it enters or leaves the global top 10, or becomes #1 (ranked over real
    countries only, from the same file);
  * it crosses a round milestone (MILESTONES) for the first time in its series.
Triggers for the same country/product/year merge into one record. Facts only
state figures from the file and percentages computed from them; no causes.

    python tools/historical_v3_energy.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import io
import json
import zipfile

from historical_v3_common import countries, fact, fetch, possessive, record, source, with_article, write_jsonl

URL = "https://www.eia.gov/opendata/bulk/INTL.zip"
ATTRIBUTION = "U.S. Energy Information Administration"

# key -> (series prefix, unit code, product, metric, theme, divisor, unit text, decimals)
PRODUCTS = {
    "oil-production": ("57-1", "TBPD", "oil", "production", "commodities", 1, "thousand barrels per day", 0),
    "gas-production": ("26-1", "BCM", "gas", "production", "commodities", 1, "billion cubic meters", 1),
    "gas-consumption": ("26-2", "BCM", "gas", "consumption", "infrastructure", 1, "billion cubic meters", 1),
    "coal-production": ("7-1", "MT", "coal", "production", "commodities", 1000, "million metric tons", 1),
    "coal-consumption": ("7-2", "MT", "coal", "consumption", "infrastructure", 1000, "million metric tons", 1),
    "electricity-generation": ("2-12", "BKWH", "electricity", "generation", "infrastructure", 1,
                               "billion kilowatthours", 1),
}
CONTEXT = {"nuclear": ("27-12", "BKWH"), "renewable": ("29-12", "BKWH")}
SIZE = {"oil-production": 100, "gas-production": 5, "gas-consumption": 5, "coal-production": 10,
        "coal-consumption": 10, "electricity-generation": 20}
MILESTONES = {"oil-production": (1000, 2000, 5000, 10000), "gas-production": (50, 100, 200, 500),
              "gas-consumption": (50, 100, 200, 500), "coal-production": (100, 500, 1000, 2000),
              "coal-consumption": (100, 500, 1000, 2000), "electricity-generation": (100, 500, 1000, 5000)}
LABEL = {"oil-production": "crude oil production", "gas-production": "dry natural gas production",
         "gas-consumption": "dry natural gas consumption", "coal-production": "coal production",
         "coal-consumption": "coal consumption", "electricity-generation": "electricity net generation"}
SHORT = {"oil-production": "oil output", "gas-production": "gas output", "gas-consumption": "gas use",
         "coal-production": "coal output", "coal-consumption": "coal use",
         "electricity-generation": "power generation"}
CHANGE_MIN = 0.20
TOP = 10


# ---------------------------------------------------------------- loading
def parse_value(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def load(blob, iso3_codes):
    """series key -> {geo: {year: value}} for the wanted annual series."""
    wanted = {(p[0], p[1]): k for k, p in PRODUCTS.items()}
    wanted.update({v: k for k, v in CONTEXT.items()})
    out = {k: {} for k in [*PRODUCTS, *CONTEXT]}
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        name = archive.namelist()[0]
        with archive.open(name) as handle:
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
                geo = parts[2]
                if key is None or (geo != "WORL" and geo not in iso3_codes):
                    continue
                series = json.loads(raw)
                out[key][geo] = {int(y): v for y, v in ((y, parse_value(v)) for y, v in series["data"])
                                 if v is not None}
    return out


# ---------------------------------------------------------------- pure logic
def ranks(by_geo, year):
    """geo -> rank (1 = largest) among geos with a positive value in that year."""
    rows = sorted(((v[year], g) for g, v in by_geo.items() if g != "WORL" and v.get(year, 0) > 0), reverse=True)
    return {g: i for i, (_, g) in enumerate(rows, 1)}


def yoy(cur, prev):
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev - 1


def first_crossing(series, year, milestones):
    """Largest milestone first exceeded in `year` (never reached in any earlier year)."""
    cur = series.get(year)
    if cur is None:
        return None
    earlier = max((v for y, v in series.items() if y < year), default=None)
    if earlier is None:
        return None
    hit = [m for m in milestones if cur >= m > earlier]
    return max(hit) if hit else None


def triggers(key, series, year, rank_now, rank_prev):
    """List of trigger names for one country/product/year."""
    cur, prev = series.get(year), series.get(year - 1)
    found = []
    change = yoy(cur, prev)
    size = SIZE[key]
    if change is not None and abs(change) >= CHANGE_MIN and max(cur, prev) >= size and prev >= size / 4:
        found.append("change")
    if rank_now and rank_prev:
        if rank_now == 1 and rank_prev != 1:
            found.append("first")
        elif rank_now <= TOP < rank_prev:
            found.append("top10-in")
        elif rank_prev <= TOP < rank_now:
            found.append("top10-out")
    if first_crossing(series, year, MILESTONES[key]):
        found.append("milestone")
    return found


def fmt(value, decimals):
    return f"{value:,.{decimals}f}"


def ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def headline_for(key, name, year, kinds, cur, prev, rank_now, milestone, unit, dec):
    label = LABEL[key]
    pick = sum(map(ord, name + key)) % 3
    who = with_article(name)
    if "first" in kinds:
        return f"{who} ranks first in the world for {label} in {year}"
    if "milestone" in kinds:
        return f"{possessive(name)} {label} passes {fmt(milestone, 0)} {unit} in {year}"
    if "change" in kinds:
        pct = abs(cur / prev - 1) * 100
        verb = "rises" if cur > prev else "falls"
        options = [f"{possessive(name)} {label} {verb} {pct:.1f}% in {year}",
                   f"{year}: {possessive(name)} {SHORT[key]} {verb} {pct:.1f}% to {fmt(cur, dec)} {unit}",
                   f"In {year}, {possessive(name)} {SHORT[key]} {verb} {pct:.1f}% year on year"]
        return options[pick]
    if "top10-in" in kinds:
        return f"{who} enters the global top 10 for {label} in {year}"
    return f"{who} drops out of the global top 10 for {label} in {year}"


# ---------------------------------------------------------------- records
def build(data, table, start, end, src_meta):
    by_iso3 = {info["iso3"]: info for info in table.values() if info["region"] and info["iso2"] != "XM"}
    rows = []
    for key, (prefix, ucode, product, metric, theme, div, unit, dec) in PRODUCTS.items():
        geos = {g: {y: v / div for y, v in s.items()} for g, s in data[key].items()}
        world = geos.get("WORL", {})
        for year in range(start, end + 1):
            now, before = ranks(geos, year), ranks(geos, year - 1)
            for geo, series in sorted(geos.items()):
                if geo not in by_iso3:
                    continue
                kinds = triggers(key, series, year, now.get(geo), before.get(geo))
                if not kinds:
                    continue
                info = by_iso3[geo]
                iso2, name = info["iso2"], info["name"]
                cur, prev = series[year], series.get(year - 1)
                milestone = first_crossing(series, year, MILESTONES[key])
                sid = "S1"
                series_id = f"INTL.{prefix}-{geo}-{ucode}.A"
                facts = []
                lead = f"EIA data show that {possessive(name)} {LABEL[key]} was {fmt(cur, dec)} {unit} in {year}"
                if prev is not None:
                    change = yoy(cur, prev)
                    pct = f", {'up' if change >= 0 else 'down'} {abs(change) * 100:.1f}% from {fmt(prev, dec)} {unit} in {year - 1}" \
                        if change is not None else f", against {fmt(prev, dec)} {unit} in {year - 1}"
                    lead += pct
                facts.append(fact("F1", lead + ".", sid))
                rank = now.get(geo)
                if rank:
                    text = f"On the same EIA figures, {with_article(name)} ranked {ordinal(rank)} among countries in {year}"
                    if before.get(geo):
                        text += f", against {ordinal(before[geo])} in {year - 1}"
                    facts.append(fact("F2", text + ".", sid, "context"))
                if world.get(year):
                    share = cur / world[year] * 100
                    facts.append(fact("F3", f"EIA data put world {LABEL[key]} at {fmt(world[year], dec)} {unit} in "
                                            f"{year}, so {with_article(name)} accounted for {share:.1f}% of the total.",
                                      sid, "context"))
                if milestone:
                    facts.append(fact("F4", f"EIA data show {year} as the first year in which {possessive(name)} "
                                            f"{LABEL[key]} reached {fmt(milestone, 0)} {unit} or more.", sid, "context"))
                elif key == "electricity-generation" and len(facts) < 4:
                    parts = []
                    for ctx in ("nuclear", "renewable"):
                        val = data[ctx].get(geo, {}).get(year)
                        if val and val >= 0.05 and cur > 0:
                            parts.append(f"{ctx} plants generated {fmt(val, 1)} billion kilowatthours ({val / cur * 100:.1f}% of the total)")
                    if parts:
                        facts.append(fact("F4", f"In {year}, EIA data show " + " and ".join(parts) + ".", sid, "context"))
                elif prev is not None and series.get(year - 2) is not None and len(facts) < 4:
                    facts.append(fact("F4", f"EIA data show {possessive(name)} {LABEL[key]} at "
                                            f"{fmt(series[year - 2], dec)} {unit} in {year - 2}.", sid, "context"))
                facts = facts[:4]
                for number, item in enumerate(facts, 1):
                    item["id"] = f"F{number}"
                headline = headline_for(key, name, year, kinds, cur, prev, rank, milestone, unit, dec)
                headline = headline[0].upper() + headline[1:]
                if len(headline) > 120:
                    headline = f"{possessive(name)} {LABEL[key]}: {year} shift in EIA data"
                src = source(sid, f"EIA International Energy Statistics ({series_id})", URL, "A",
                             "US government public domain", ATTRIBUTION, src_meta[0], src_meta[1],
                             series_id=series_id)
                rec = record(event_id=f"eia-{product}-{metric}-{iso2}-{year}", day=f"{year}-12-31",
                             precision="year", theme=theme, event_type="energy-shift-" + "-".join(kinds),
                             country=iso2, facts=facts, sources=[src], headline=headline,
                             assets=[f"energy:{iso2}:{product}-{metric}"], dedupe_terms=[name, product, metric],
                             importance=2 if ("first" in kinds or (rank and rank <= 3)) else 1)
                rec["dedup_keys"] = [f"energy-shift|{iso2}|{product}-{metric}|{year}"]
                rec["related_keys"] = []
                rows.append(rec)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/energy-2000-2025.jsonl.gz")
    args = parser.parse_args()
    blob, sha, retrieved = fetch(URL, binary=True)
    table = countries()
    data = load(blob, {info["iso3"] for info in table.values()})
    rows = build(data, table, args.start, args.end, (sha, retrieved))
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")


if __name__ == "__main__":
    main()
