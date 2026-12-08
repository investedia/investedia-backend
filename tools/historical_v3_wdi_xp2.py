"""XP2: new World Bank WDI families for 2000-2015 (labour, demography, health, land, food, resource rents).

Writes candidates only (no Azure, no publishing):
  data/historical/v3/candidates/wdi-xp2-2000-2015.jsonl.gz                (CC BY 4.0, cleared)
  data/historical/v3/candidates/wdi-xp2-licence-uncertain.jsonl.gz        (separate reuse review needed)

Kinds of event (event_id ``wdixp2-<family>-<ISO2>-YYYY``):
* up / down   - first year a series crosses a round threshold in the country's own WDI history
                (the series must have at least 5 earlier observations, so it is a real first);
* shift       - yearly change in points of at least max(floor, 2.5x the country's median yearly move);
* rel         - yearly % change (from unrounded values) of at least max(floor, 2.5x typical), base >= min_base.
Every series' metadata is read at start-up: licence must be CC BY 4.0, the series may not be in
LICENCE_HOLD (tools/historical_v3_audit.py) and its source note may not name a restricted publisher.
Skips any (country, year, series) already cited, any listed covered family for the same country-year,
and any event_id / dedup_key already present in candidates, packets, holds, articles, codex candidates
or the published list.

    HISTORICAL_V3_CACHE=<dir> python3 tools/historical_v3_wdi_xp2.py --index <idx.pkl>
"""
from __future__ import annotations

import argparse
import json
import pickle
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from historical_v3_audit import LICENCE_HOLD  # noqa: E402
from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, write_jsonl  # noqa: E402

ATTRIBUTION = "The World Bank: World Development Indicators (CC BY 4.0)"
RESTRICTED = re.compile(r"International Monetary Fund|\bIMF\b|UN Tourism|World Tourism|Bloomberg|World Federation of "
                        r"Exchanges|S&P|SIPRI|International Telecommunication|\bITU\b|UNICEF|World Health Organization|"
                        r"International Energy Agency|\bIEA\b|Comtrade|non.commercial", re.I)
# Publishers whose own data terms have not been confirmed for commercial reuse here.
UNCERTAIN = {"SM.POP.REFG": "UNHCR Refugee Data Finder terms not separately confirmed",
             "SM.POP.REFG.OR": "UNHCR Refugee Data Finder terms not separately confirmed",
             "DT.ODA.ODAT.CD": "OECD DAC data: OECD terms changed in 2024; not separately confirmed"}
FIRST, LAST = 2000, 2015
HIC_CAP = 2

# code, family, kind, label, unit, params, theme, covered event_id families (same country-year)
SPECS = [
    ("SL.UEM.TOTL.ZS", "unemployment-shift", "shift", "unemployment rate (ILO modelled estimate)", "%", {"floor": 2.5}, "economic-crisis", ("wdi-stress",)),
    ("SL.UEM.1524.ZS", "youth-unemployment-shift", "shift", "youth unemployment rate (ages 15-24, ILO modelled estimate)", "%", {"floor": 6}, "economic-crisis", ("wdixp2-unemployment-shift",)),
    ("SL.AGR.EMPL.ZS", "farm-jobs-milestone", "down", "share of employment in agriculture (ILO modelled estimate)", "%", {"t": (60, 50, 40, 30, 20, 10, 5)}, "economic-crisis", ()),
    ("SL.SRV.EMPL.ZS", "services-jobs-milestone", "up", "share of employment in services (ILO modelled estimate)", "%", {"t": (30, 40, 50, 60, 70, 80)}, "markets", ()),
    ("SL.TLF.CACT.FE.ZS", "female-participation-milestone", "up", "female labour force participation rate (ages 15+, ILO modelled estimate)", "%", {"t": (30, 40, 50, 60, 70)}, "markets", ()),
    ("SP.POP.65UP.TO.ZS", "ageing-milestone", "up", "share of the population aged 65 and over", "%", {"t": (7, 10, 14, 21)}, "economic-crisis", ()),
    ("SP.POP.0014.TO.ZS", "youth-share-milestone", "down", "share of the population aged under 15", "%", {"t": (45, 40, 35, 30, 25, 20, 15)}, "markets", ()),
    ("SP.DYN.LE00.IN", "life-expectancy-milestone", "up", "life expectancy at birth", "years", {"t": (50, 55, 60, 65, 70, 75, 80)}, "markets", ()),
    ("SP.DYN.LE00.IN", "life-expectancy-drop", "shift", "life expectancy at birth", "years", {"floor": 1.5, "only": "fall"}, "economic-crisis", ()),
    ("SP.DYN.CDRT.IN", "death-rate-spike", "rel", "crude death rate (per 1,000 people)", "per1000", {"floor": 20, "only": "rise", "min_base": 1}, "economic-crisis", ("wdixp2-life-expectancy-drop",)),
    ("SP.DYN.TFRT.IN", "fertility-milestone", "down", "fertility rate", "births", {"t": (6, 5, 4, 3, 1.5, 1.3)}, "markets", ()),
    ("SP.DYN.CBRT.IN", "birth-rate-milestone", "down", "crude birth rate (per 1,000 people)", "per1000", {"t": (40, 30, 20, 15, 10)}, "markets", ("wdixp2-fertility-milestone",)),
    ("SP.URB.TOTL.IN.ZS", "urbanisation-milestone", "up", "urban share of the population", "%", {"t": (20, 30, 40, 60, 70, 80, 90)}, "infrastructure", ()),
    ("SP.POP.TOTL", "population-milestone", "up", "population", "people", {"t": (1e6, 2e6, 5e6, 10e6, 20e6, 25e6, 30e6, 40e6, 50e6, 75e6, 100e6, 150e6, 200e6, 250e6, 1e9)}, "markets", ()),
    ("NY.GDP.MINR.RT.ZS", "mineral-rents-shift", "shift", "mineral rents", "%gdp", {"floor": 4}, "commodities", ("wdi-resource-rents",)),
    ("NY.GDP.PETR.RT.ZS", "oil-rents-shift", "shift", "oil rents", "%gdp", {"floor": 6}, "commodities", ("wdi-resource-rents",)),
    ("NY.GDP.NGAS.RT.ZS", "gas-rents-shift", "shift", "natural gas rents", "%gdp", {"floor": 3}, "commodities", ("wdi-resource-rents",)),
    ("NY.GDP.FRST.RT.ZS", "forest-rents-shift", "shift", "forest rents", "%gdp", {"floor": 3}, "commodities", ("wdi-resource-rents",)),
    ("AG.PRD.FOOD.XD", "food-production-shift", "rel", "FAO food production index (2014-2016 = 100)", "index", {"floor": 15, "min_base": 20}, "commodities", ("wdi-cereal-output",)),
    ("AG.PRD.LVSK.XD", "livestock-production-shift", "rel", "FAO livestock production index (2014-2016 = 100)", "index", {"floor": 15, "min_base": 20}, "commodities", ("wdixp2-food-production-shift",)),
    ("AG.LND.FRST.ZS", "forest-cover-milestone", "down", "forest area as a share of land area", "%", {"t": (70, 60, 50, 40, 30, 20, 10, 5)}, "commodities", ()),
    ("NV.IND.TOTL.ZS", "industry-share-shift", "shift", "industry (including construction) value added", "%gdp", {"floor": 5}, "markets", ("wdi-industry-shock", "wdi-manufacturing-share")),
    ("NY.GDP.PCAP.PP.CD", "ppp-income-milestone", "up", "GDP per capita at purchasing power parity", "ppp", {"t": (2000, 5000, 10000, 20000, 30000, 40000, 50000, 75000, 100000)}, "markets", ("wdi-nominal-income",)),
    ("SL.EMP.WORK.ZS", "wage-jobs-milestone", "up", "share of workers in wage and salaried jobs (ILO modelled estimate)", "%", {"t": (20, 30, 40, 50, 60, 70, 80)}, "markets", ()),
    ("SL.IND.EMPL.ZS", "industry-jobs-shift", "shift", "share of employment in industry (ILO modelled estimate)", "%", {"floor": 2.5}, "markets", ()),
    ("SP.POP.DPND", "dependency-milestone", "down", "age dependency ratio (dependants per 100 working-age people)", "ratio", {"t": (90, 80, 70, 60, 50, 45)}, "markets", ()),
    ("SP.ADO.TFRT", "teen-birth-milestone", "down", "adolescent fertility rate (births per 1,000 women aged 15-19)", "per1000w", {"t": (150, 100, 75, 50, 25, 10)}, "markets", ()),
    ("SP.POP.80UP.FE.5Y", "oldest-women-milestone", "up", "share of women aged 80 and over", "%", {"t": (2, 3, 4, 5, 6, 7)}, "markets", ()),
    ("SP.RUR.TOTL", "rural-population-peak", "peak", "rural population", "people", {"run": 5, "min_level": 500000}, "markets", ()),
    ("SP.POP.TOTL", "population-peak", "peak", "population", "people", {"run": 5, "min_level": 1000000}, "markets", ("wdi-demographic-milestone",)),
    ("AG.YLD.CREL.KG", "cereal-yield-milestone", "up", "cereal yield", "kgha", {"t": (1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000)}, "commodities", ("wdi-cereal-output",)),
    ("AG.PRD.CROP.XD", "crop-production-shift", "rel", "FAO crop production index (2014-2016 = 100)", "index", {"floor": 20, "min_base": 20}, "commodities", ("wdixp2-food-production-shift", "wdi-cereal-output")),
    ("ER.FSH.AQUA.MT", "aquaculture-milestone", "up", "aquaculture production", "tonnes", {"t": (1e4, 5e4, 1e5, 2.5e5, 5e5, 1e6, 2e6, 5e6)}, "commodities", ()),
    ("ER.FSH.CAPT.MT", "fish-catch-shift", "rel", "capture fisheries production", "tonnes", {"floor": 25, "min_base": 50000}, "commodities", ()),
    ("NE.CON.GOVT.ZS", "government-consumption-share-shift", "shift", "general government final consumption expenditure", "%gdp", {"floor": 3}, "markets", ("wdi-government-consumption-growth",)),
    ("NE.CON.PRVT.ZS", "household-consumption-share-shift", "shift", "household final consumption expenditure", "%gdp", {"floor": 8}, "markets", ("wdi-consumption-growth", "wdi-savings-share", "wdi-savings-swing")),
    ("SM.POP.REFG", "refugees-hosted-surge", "rel", "refugee population hosted (by country of asylum)", "people", {"floor": 100, "only": "rise", "min_base": 1000, "min_level": 20000}, "geopolitics", ()),
    ("SM.POP.REFG.OR", "refugee-outflow-surge", "rel", "refugee population originating from the country", "people", {"floor": 100, "only": "rise", "min_base": 1000, "min_level": 20000}, "geopolitics", ()),
    ("DT.ODA.ODAT.CD", "aid-swing", "rel", "net official development assistance received", "usd", {"floor": 60, "min_base": 1e8, "min_level": 3e8}, "geopolitics", ()),
]
CAP = 4  # per country and family over 2000-2015, most unusual first


def api(code):
    return f"https://api.worldbank.org/v2/country/all/indicator/{code}?source=2&format=json&date=1960:2025&per_page=20000"


def licence(code):
    if code in LICENCE_HOLD:
        return False, f"LICENCE_HOLD ({LICENCE_HOLD[code]})", ""
    text, _, _ = fetch(f"https://api.worldbank.org/v2/sources/2/series/{code}/metadata?format=json")
    meta = {v["id"]: v["value"] for v in json.loads(text)["source"][0]["concept"][0]["variable"][0]["metatype"]}
    lic, note = meta.get("License_Type", ""), " ".join((meta.get("Source") or "").split())
    if lic.replace("-", " ").strip().upper() != "CC BY 4.0":
        return False, f"licence {lic}", note
    if RESTRICTED.search(note):
        return False, "restricted publisher " + RESTRICTED.search(note).group(0), note
    return True, "CC BY 4.0", note


def load(code):
    body, sha, retrieved = fetch(api(code))
    head, rows = json.loads(body)
    assert int(head["pages"]) == 1 and len(rows) == int(head["total"]), code
    pts = defaultdict(dict)
    for r in rows:
        if r["value"] is not None:
            pts[r["country"]["id"]][int(r["date"])] = float(r["value"])
    return pts, sha, retrieved


def fmt(v, unit):
    if unit in ("%", "%gdp"):
        return f"{v:.1f}%" + (" of GDP" if unit == "%gdp" else "")
    if unit == "years":
        return f"{v:.1f} years"
    if unit == "ratio":
        return f"{v:.1f}"
    if unit == "per1000w":
        return f"{v:.1f} births per 1,000 women aged 15-19"
    if unit == "kgha":
        return f"{v:,.0f} kg per hectare"
    if unit == "tonnes":
        return f"{v:,.0f} tonnes"
    if unit == "births":
        return f"{v:.2f} births per woman"
    if unit == "per1000":
        return f"{v:.1f} per 1,000 people"
    if unit == "index":
        return f"{v:.1f}"
    if unit == "people":
        return f"{v / 1e6:,.2f} million" if v >= 1e6 else f"{v:,.0f}"
    if unit == "usd":
        return f"US${v / 1e9:,.2f} billion" if v >= 1e9 else f"US${v / 1e6:,.0f} million"
    if unit == "ppp":
        return f"US${v:,.0f} (current international dollars)"
    return f"{v:.2f}"


def tfmt(t, unit):
    if unit == "people":
        return f"{t / 1e9:g} billion" if t >= 1e9 else f"{t / 1e6:g} million"
    if unit == "ppp":
        return f"US${t:,.0f}"
    if unit == "births":
        return f"{t:g} births per woman"
    if unit == "ratio":
        return f"{t:g}"
    if unit == "per1000w":
        return f"{t:g} per 1,000"
    if unit == "kgha":
        return f"{t:,.0f} kg per hectare"
    if unit == "tonnes":
        return f"{t:,.0f} tonnes"
    if unit == "years":
        return f"{t:g} years"
    if unit == "per1000":
        return f"{t:g} per 1,000"
    return f"{t:g}%"


def typical(series, rel):
    moves = []
    for y, v in series.items():
        p = series.get(y - 1)
        if p is None:
            continue
        if rel:
            if p > 0:
                moves.append(abs(v / p - 1) * 100)
        else:
            moves.append(abs(v - p))
    return statistics.median(moves) if len(moves) >= 8 else None


def since(series, year, value, higher):
    """Most recent earlier year at least as extreme, or None (record in the series)."""
    for y in range(year - 1, min(series) - 1, -1):
        if y in series and ((series[y] >= value) if higher else (series[y] <= value)):
            return y
    return None


def detect(kind, p, s, y):
    now, prev = s.get(y), s.get(y - 1)
    if now is None or prev is None:
        return None
    if kind in ("up", "down"):
        earlier = [v for yy, v in s.items() if yy < y]
        if len(earlier) < 5:
            return None
        if kind == "up":
            hit = [t for t in p["t"] if now >= t and max(earlier) < t and round(max(earlier), 1) < t]
            return ("milestone", max(hit), 1.0) if hit else None
        hit = [t for t in p["t"] if now < t and min(earlier) >= t and round(now, 2) < t]
        return ("milestone", min(hit), 1.0) if hit else None
    if kind == "peak":
        vals = [s.get(yy) for yy in range(y - p["run"] - 1, y + 1)]
        if any(v is None for v in vals) or vals[-2] < p["min_level"]:
            return None
        if all(vals[i + 1] > vals[i] for i in range(p["run"])) and vals[-1] < vals[-2] and max(s.values()) == vals[-2]:
            return ("peak", vals[-2], 1.0)
        return None
    rel = kind == "rel"
    if rel:
        if prev < p.get("min_base", 0) or prev <= 0 or max(now, prev) < p.get("min_level", 0):
            return None
        mv = (now / prev - 1) * 100
    else:
        mv = now - prev
    direction = "rise" if mv > 0 else "fall"
    if p.get("only") and p["only"] != direction:
        return None
    typ = typical({k: v for k, v in s.items() if k < y}, rel)
    if abs(mv) < p["floor"] or (typ and abs(mv) < 2.5 * typ):
        return None
    return (direction, mv, abs(mv) / (typ or p["floor"] / 2.5))


def build(spec, data, table, idx, hic, existing_cy):
    code, fam, kind, label, unit, p, theme, covered = spec
    pts, sha, retrieved = data
    ids, keys, cyf, ser = idx
    out, flags = [], Counter()
    for iso2, s in pts.items():
        info = table.get(iso2)
        if not info or not info["region"] or iso2 == "XM":
            continue
        cands = []
        for y in range(FIRST, LAST + 1):
            hit = detect(kind, p, s, y)
            if not hit:
                continue
            eid = f"wdixp2-{fam}-{iso2}-{y}"
            key = f"wdixp2|{fam}|{iso2}|{y}"
            if (eid in ids or key in keys or (iso2, str(y), code) in ser
                    or any((iso2, str(y), c) in cyf for c in covered)
                    or any(c.startswith("wdixp2-") and (c, iso2, y) in existing_cy for c in covered)):
                flags["dedupe-skip"] += 1
                continue
            cands.append((hit[2], y, hit, eid, key))
        cap = HIC_CAP if iso2 in hic else CAP
        for score, y, hit, eid, key in sorted(cands, reverse=True)[:cap]:
            out.append(make(spec, info, s, y, hit, eid, key, sha, retrieved))
            existing_cy.add((f"wdixp2-{fam}", iso2, y))
    return out, flags


def make(spec, info, s, y, hit, eid, key, sha, retrieved):
    code, fam, kind, label, unit, p, theme, covered = spec
    name, iso2 = info["name"], info["iso2"]
    now, prev = s[y], s[y - 1]
    src = source("S1", f"World Bank, World Development Indicators ({code})",
                 f"https://data.worldbank.org/indicator/{code}?locations={iso2}", "A", "CC BY 4.0", ATTRIBUTION,
                 sha, retrieved, api=api(code))
    lab = label[0].upper() + label[1:]
    first = min(s)
    if hit[0] == "peak":
        f1 = (f"World Bank data show that {possessive(name)} {label} fell to {fmt(now, unit)} in {y} from "
              f"{fmt(prev, unit)} in {y - 1}, the first decline after at least {p['run']} years of growth.")
        f2 = f"The {y - 1} figure is the highest in the series, which goes back to {first}."
        if (y - 10) in s:
            f2 += f" In {y - 10} it was {fmt(s[y - 10], unit)}."
        facts = [fact("F1", f1, "S1"), fact("F2", f2, "S1", "context")]
        head = f"{name}: {label} starts to shrink in {y}"
        etype = fam
    elif hit[0] == "milestone":
        t = hit[1]
        word = "rose to" if kind == "up" else "fell to"
        side = "above" if kind == "up" else "below"
        if unit in ("people",) or unit == "ppp":
            side = "at or above" if kind == "up" else "below"
        f1 = (f"World Bank data show that {possessive(name)} {label} {word} {fmt(now, unit)} in {y}, "
              f"the first year {side} {tfmt(t, unit)} in a series going back to {first}.")
        ctx = f"It had been {fmt(prev, unit)} in {y - 1}"
        if (y - 10) in s:
            ctx += f" and {fmt(s[y - 10], unit)} in {y - 10}"
        facts = [fact("F1", f1, "S1"), fact("F2", ctx + ".", "S1", "context")]
        short = {"up": "passes", "down": "falls below"}[kind]
        head = f"{name}: {label.split(' (')[0]} {short} {tfmt(t, unit)} in {y}"
        etype = f"{fam}"
    else:
        direction, mv = hit[0], hit[1]
        verb = "rose" if direction == "rise" else "fell"
        if kind == "rel":
            f1 = (f"World Bank data show that {possessive(name)} {label} {verb} {abs(mv):.1f}% in {y}, "
                  f"from {fmt(prev, unit)} in {y - 1} to {fmt(now, unit)}.")
        else:
            pts = "years" if unit == "years" else "percentage points"
            f1 = (f"World Bank data show that {possessive(name)} {label} {verb} from {fmt(prev, unit)} in {y - 1} "
                  f"to {fmt(now, unit)} in {y}, a change of {abs(mv):.1f} {pts}.")
        higher = direction == "rise"
        back = since(s, y, now, higher)
        extreme = "highest" if higher else "lowest"
        if back is None:
            f2 = f"The {y} level was the {extreme} in the series, which goes back to {first}."
        else:
            f2 = f"The {y} level was the {extreme} since {back}, when it was {fmt(s[back], unit)}."
        facts = [fact("F1", f1, "S1"), fact("F2", f2, "S1", "context")]
        if (y + 1) in s:
            facts.append(fact("F3", f"In {y + 1} it was {fmt(s[y + 1], unit)}.", "S1", "context"))
        short = label.split(" (")[0]
        head = f"{name}: {short} {verb} {abs(mv):.1f}{'%' if kind == 'rel' else (' years' if unit == 'years' else ' points')} in {y}"
        etype = f"{fam}-{direction}"
    if len(head) > 120:
        head = head[:117].rsplit(" ", 1)[0] + "..."
    rec = record(event_id=eid, day=f"{y}-12-31", precision="year", theme=theme, event_type=etype, country=iso2,
                 facts=facts, sources=[src], headline=head, confidence="medium" if "ILO modelled" in label else "high",
                 dedupe_terms=(name, fam))
    rec["dedup_keys"] = [key]
    rec["related_keys"] = []
    if "ILO modelled" in label:
        rec["review_flags"] = ["ilo-modelled-estimate"]
    if code in UNCERTAIN:
        rec["licence_uncertain"] = UNCERTAIN[code]
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", required=True, help="pickle of (event_ids, dedup_keys, (iso2,year,family), (iso2,year,series))")
    ap.add_argument("--out-dir", default=str(ROOT / "data/historical/v3/candidates"))
    ap.add_argument("--licence-log", default=None)
    a = ap.parse_args()
    idx = pickle.load(open(a.index, "rb"))
    table = countries()
    wb = json.loads((ROOT / "tools/globe-news/wb-countries.json").read_text())[1]
    hic = {e["iso2Code"] for e in wb if e.get("incomeLevel", {}).get("id") == "HIC"}
    cleared, uncertain, log, existing_cy, stats = [], [], {}, set(), Counter()
    cache = {}
    for spec in SPECS:
        code = spec[0]
        ok, why, note = licence(code)
        log[code] = {"ok": ok, "reason": why, "source_note": note[:200], "uncertain": UNCERTAIN.get(code)}
        if not ok:
            print("skip", code, why)
            continue
        if code not in cache:
            try:
                cache[code] = load(code)
            except Exception as error:  # series missing from WDI (source 2): report and carry on
                log[code].update(ok=False, reason=f"data unavailable ({error!r})"[:200])
                print("unavailable", code, error)
                continue
        rows, flags = build(spec, cache[code], table, idx, hic, existing_cy)
        stats[spec[1]] = len(rows)
        (uncertain if code in UNCERTAIN else cleared).extend(rows)
        print(spec[1], len(rows), dict(flags))
    out = Path(a.out_dir)
    write_jsonl(out / "wdi-xp2-2000-2015.jsonl.gz", cleared)
    write_jsonl(out / "wdi-xp2-licence-uncertain.jsonl.gz", uncertain)
    if a.licence_log:
        Path(a.licence_log).write_text(json.dumps(log, indent=1))
    print("cleared", len(cleared), "uncertain", len(uncertain))


if __name__ == "__main__":
    main()
