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
Added products (series and units checked in the bulk file, US row and World row):
  petroleum-consumption   petroleum and other liquids consumption, thousand barrels per day (5-2, TBPD)
  crude-exports/-imports  crude oil incl. lease condensate exports / imports, thousand barrels per
                          day (57-4 / 57-3, TBPD; the file's series end in 2018)
  nuclear-generation      nuclear electricity net generation, billion kilowatthours (27-12, BKWH)
  nonhydro-generation     non-hydro renewable electricity net generation, BKWH (34-12)
  solar-generation        solar electricity net generation, BKWH (116-12)
  wind-generation         wind electricity net generation, BKWH (37-12)
  capacity                electricity installed capacity, million kilowatts (2-7, MK)
  co2-emissions           CO2 emissions (energy), million metric tonnes CO2 (4008-8, MMTCD)
  energy-consumption      total energy consumption, quadrillion Btu (44-2, QBTU)
The bulk file has no refinery capacity series, so refinery capacity is not covered.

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
    # added products; existing keys above stay first so earlier records keep their order and text
    "petroleum-consumption": ("5-2", "TBPD", "petroleum", "consumption", "commodities", 1,
                              "thousand barrels per day", 0),
    "crude-exports": ("57-4", "TBPD", "crude", "exports", "commodities", 1, "thousand barrels per day", 0),
    "crude-imports": ("57-3", "TBPD", "crude", "imports", "commodities", 1, "thousand barrels per day", 0),
    "nuclear-generation": ("27-12", "BKWH", "nuclear", "generation", "infrastructure", 1,
                           "billion kilowatthours", 1),
    "nonhydro-generation": ("34-12", "BKWH", "renewables", "generation", "infrastructure", 1,
                            "billion kilowatthours", 1),
    "solar-generation": ("116-12", "BKWH", "solar", "generation", "infrastructure", 1, "billion kilowatthours", 1),
    "wind-generation": ("37-12", "BKWH", "wind", "generation", "infrastructure", 1, "billion kilowatthours", 1),
    "capacity": ("2-7", "MK", "electricity", "capacity", "infrastructure", 1, "million kilowatts", 1),
    "co2-emissions": ("4008-8", "MMTCD", "co2", "emissions", "infrastructure", 1,
                      "million metric tons of carbon dioxide", 1),
    "energy-consumption": ("44-2", "QBTU", "energy", "consumption", "infrastructure", 1,
                           "quadrillion Btu", 2),
}
NEW = {"petroleum-consumption", "crude-exports", "crude-imports", "nuclear-generation", "nonhydro-generation",
       "solar-generation", "wind-generation", "capacity", "co2-emissions", "energy-consumption"}
PLURAL = {"crude-exports", "crude-imports", "co2-emissions"}  # labels that take plural verbs
POWER_SHARE = {"nuclear-generation", "nonhydro-generation", "solar-generation", "wind-generation"}
CONTEXT = {"nuclear": ("27-12", "BKWH"), "renewable": ("29-12", "BKWH")}
SIZE = {"oil-production": 100, "gas-production": 5, "gas-consumption": 5, "coal-production": 10,
        "coal-consumption": 10, "electricity-generation": 20,
        # added: about a mid-sized producer/consumer in each unit, so small systems do not qualify
        "petroleum-consumption": 100,   # 100 thousand b/d (roughly a mid-sized European country)
        "crude-exports": 100, "crude-imports": 100,  # 100 thousand b/d of crude trade
        "nuclear-generation": 10,       # 10 BKWH, about one to two large reactors for a year
        "nonhydro-generation": 5,       # 5 BKWH
        "solar-generation": 5, "wind-generation": 5,  # 5 BKWH, roughly 3-5 GW of solar or 2 GW of wind
        "capacity": 10,                 # 10 million kW (10 GW) installed
        "co2-emissions": 50,            # 50 million t CO2
        "energy-consumption": 0.5}      # 0.5 quadrillion Btu
MILESTONES = {"oil-production": (1000, 2000, 5000, 10000), "gas-production": (50, 100, 200, 500),
              "gas-consumption": (50, 100, 200, 500), "coal-production": (100, 500, 1000, 2000),
              "coal-consumption": (100, 500, 1000, 2000), "electricity-generation": (100, 500, 1000, 5000),
              "petroleum-consumption": (1000, 2000, 5000, 10000), "crude-exports": (1000, 2000, 5000),
              "crude-imports": (1000, 2000, 5000), "nuclear-generation": (100, 200, 500),
              "nonhydro-generation": (50, 100, 500, 1000), "solar-generation": (10, 50, 100, 500),
              "wind-generation": (10, 50, 100, 500), "capacity": (50, 100, 500, 1000),
              "co2-emissions": (100, 500, 1000, 5000, 10000), "energy-consumption": (1, 5, 10, 50, 100)}
LABEL = {"oil-production": "crude oil production", "gas-production": "dry natural gas production",
         "gas-consumption": "dry natural gas consumption", "coal-production": "coal production",
         "coal-consumption": "coal consumption", "electricity-generation": "electricity net generation",
         "petroleum-consumption": "petroleum and other liquids consumption", "crude-exports": "crude oil exports",
         "crude-imports": "crude oil imports", "nuclear-generation": "nuclear electricity generation",
         "nonhydro-generation": "non-hydro renewable electricity generation",
         "solar-generation": "solar electricity generation", "wind-generation": "wind electricity generation",
         "capacity": "installed electricity generating capacity",
         "co2-emissions": "energy-related carbon dioxide emissions", "energy-consumption": "total energy consumption"}
SHORT = {"oil-production": "oil output", "gas-production": "gas output", "gas-consumption": "gas use",
         "coal-production": "coal output", "coal-consumption": "coal use",
         "electricity-generation": "power generation", "petroleum-consumption": "oil demand",
         "crude-exports": "crude exports", "crude-imports": "crude imports", "nuclear-generation": "nuclear output",
         "nonhydro-generation": "non-hydro renewable output", "solar-generation": "solar output",
         "wind-generation": "wind output", "capacity": "generating capacity", "co2-emissions": "energy CO2 emissions",
         "energy-consumption": "energy use"}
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
    if key in NEW:
        # added products: a rise must reach the material size in the current year (no tiny-base
        # percentages, e.g. a first solar farm), and a fall must start from a material size.
        material = change is not None and (cur >= size and prev >= size / 4 if change > 0 else prev >= size)
    else:
        material = change is not None and max(cur, prev) >= size and prev >= size / 4
    if change is not None and abs(change) >= CHANGE_MIN and material:
        found.append("change")
    ranked = bool(rank_now and rank_prev)
    if key in NEW and ranked:
        # added products: rank moves count only at material size (early solar/wind ranks churn on tiny values)
        ranked = (cur or 0) >= size or (prev or 0) >= size
    if ranked:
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
    if key in NEW:
        return new_headline(key, name, year, kinds, cur, prev, milestone, unit, dec)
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
        return f"{who} ranks {ordinal(rank_now)} for {label} in {year}"
    return f"{who} ranks {ordinal(rank_now)} for {label} in {year}"


def new_headline(key, name, year, kinds, cur, prev, milestone, unit, dec):
    """Fact-led headlines for the added products, rotated per country, product and year."""
    label, short, who, pos = LABEL[key], SHORT[key], with_article(name), possessive(name)
    pick = sum(map(ord, name + key + str(year))) % 3
    many = key in PLURAL

    def v(word):  # 'rises' -> 'rise' for plural subjects such as crude exports
        return ({"passes": "pass", "reaches": "reach"}.get(word, word[:-1]) if many else word)
    if "first" in kinds:
        return [f"{who} becomes the world's largest by {label} in {year}",
                f"{who} moves to first place worldwide for {label} in {year}",
                f"{pos} {short} {v('reaches')} {fmt(cur, dec)} {unit} in {year}, the most of any country"][pick]
    if "milestone" in kinds:
        return [f"{pos} {label} {v('passes')} {fmt(milestone, 0)} {unit} in {year}",
                f"{pos} {short} {v('tops')} {fmt(milestone, 0)} {unit} for the first time in {year}",
                f"{pos} {short} {v('reaches')} {fmt(cur, dec)} {unit} in {year}, first year at {fmt(milestone, 0)} or more"][pick]
    if "change" in kinds:
        pct = abs(cur / prev - 1) * 100
        verb, way = (v("rises"), "up") if cur > prev else (v("falls"), "down")
        return [f"{pos} {label} {verb} {pct:.1f}% to {fmt(cur, dec)} {unit} in {year}",
                f"{pos} {short} {v('reaches')} {fmt(cur, dec)} {unit} in {year}, {way} {pct:.1f}%",
                f"In {year}, {pos} {short} {verb} {pct:.1f}% from {fmt(prev, dec)} {unit}"][pick]
    if "top10-in" in kinds:
        return [f"{who} joins the 10 largest countries for {label} in {year}",
                f"{who} enters the global top 10 for {short} in {year}",
                f"{pos} {short} of {fmt(cur, dec)} {unit} {v('places')} it in the global top 10 in {year}"][pick]
    return [f"{who} leaves the 10 largest countries for {label} in {year}",
            f"{who} drops out of the global top 10 for {short} in {year}",
            f"{pos} {short} of {fmt(cur, dec)} {unit} {v('falls')} outside the global top 10 in {year}"][pick]


# ---------------------------------------------------------------- records
def build(data, table, start, end, src_meta):
    by_iso3 = {info["iso3"]: info for info in table.values() if info["region"] and info["iso2"] != "XM"}
    rows = []
    for key, (prefix, ucode, product, metric, theme, div, unit, dec) in PRODUCTS.items():
        geos = {g: {y: v / div for y, v in s.items()} for g, s in data[key].items()}
        world = geos.get("WORL", {})
        for year in range(start, end + 1):
            now, before = ranks(geos, year), ranks(geos, year - 1)
            # ranks are only comparable when about as many countries report in both years (EIA's latest
            # years are often incomplete, which would inflate a reporting country's rank)
            if len(now) < 0.9 * len(before) or len(before) < 0.9 * len(now):
                now, before = {}, {}
            for geo, series in sorted(geos.items()):
                if geo not in by_iso3:
                    continue
                kinds = triggers(key, series, year, now.get(geo), before.get(geo))
                if not kinds:
                    continue
                info = by_iso3[geo]
                iso2, name = info["iso2"], info["name"]
                cur, prev = series[year], series.get(year - 1)
                # EIA bulk data stores gaps and unreported years as 0, so a zero cannot be told apart from
                # missing data: never build an event on a zero level or a near-total (95%+) fall.
                if round(cur, dec) == 0 or (prev is not None and prev > 0 and cur / prev < 0.05):
                    continue
                milestone = first_crossing(series, year, MILESTONES[key])
                sid = "S1"
                series_id = f"INTL.{prefix}-{geo}-{ucode}.A"
                facts = []
                lead = f"EIA data show that {possessive(name)} {LABEL[key]} {'were' if key in PLURAL else 'was'} " \
                       f"{fmt(cur, dec)} {unit} in {year}"
                if prev is not None:
                    change = yoy(cur, prev)
                    pct = f", against {fmt(prev, dec)} {unit} in {year - 1}"
                    if change is not None and round(change * 100, 1) != 0:
                        pct = f", {'up' if change > 0 else 'down'} {abs(change) * 100:.1f}% from {fmt(prev, dec)} {unit} in {year - 1}"
                    lead += pct
                facts.append(fact("F1", lead + ".", sid))
                rank = now.get(geo)
                if rank:
                    text = f"On the same EIA figures, {with_article(name)} ranked {ordinal(rank)} among countries in {year}"
                    if before.get(geo):
                        text += f", against {ordinal(before[geo])} in {year - 1}"
                        if rank <= TOP < before[geo]:
                            text += f", entering the top {TOP}"
                        elif before[geo] <= TOP < rank:
                            text += f", leaving the top {TOP}"
                    facts.append(fact("F2", text + ".", sid, "context"))
                if world.get(year) and round(cur / world[year] * 100, 1) > 0:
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
                elif key in POWER_SHARE and data["electricity-generation"].get(geo, {}).get(year) and len(facts) < 4 \
                        and round(cur / data["electricity-generation"][geo][year] * 100, 1) > 0:
                    total = data["electricity-generation"][geo][year]
                    facts.append(fact("F4", f"EIA data show total electricity net generation in {with_article(name)} "
                                            f"of {fmt(total, 1)} billion kilowatthours in {year}, so "
                                            f"{LABEL[key]} made up {cur / total * 100:.1f}% of it.", sid, "context"))
                elif prev is not None and series.get(year - 2) and round(series[year - 2], dec) > 0 and len(facts) < 4:
                    facts.append(fact("F4", f"EIA data show {possessive(name)} {LABEL[key]} at "
                                            f"{fmt(series[year - 2], dec)} {unit} in {year - 2}.", sid, "context"))
                facts = facts[:4]
                for number, item in enumerate(facts, 1):
                    item["id"] = f"F{number}"
                headline = headline_for(key, name, year, kinds, cur, prev, rank, milestone, unit, dec)
                headline = headline[0].upper() + headline[1:]
                if len(headline) > 120:
                    headline = f"{possessive(name)} {LABEL[key]}: {year} shift in EIA data"
                    if key in NEW:
                        headline = f"{possessive(name)} {SHORT[key]}: {year} shift in EIA data"
                        headline = headline[0].upper() + headline[1:]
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
