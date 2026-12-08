"""Notable commodity price events, 2000-2015, from the World Bank Pink Sheet (xp5).

Complements ``historical_v3_commodities.py`` (month-on-month moves and
five-year monthly highs/lows) with three event kinds it does not produce:

* annual: the calendar-year average moved by at least 2.5x the commodity's own
  median absolute year-on-year move (and by at least 15%);
* record: the annual average was the highest or lowest for at least 20 years,
  and broke a record that had stood for at least 10 years (so runs of
  consecutive records yield one event, not one per year);
* cross: the first month in the series in which the monthly average reached a
  round price ($1, $2, $5 x 10^k); at most one per commodity per year.

Percentages use unrounded workbook values. Location follows the existing
commodities adapter: the benchmark's market or origin country and place
(``record()`` needs a country; the common module has no world-level code).
Records that touch an existing record go to the near-duplicates file.

    python tools/historical_v3_pinkannual_xp5.py
"""
from __future__ import annotations

import argparse
import glob
import gzip
import io
import json
import math
import statistics
import subprocess
from pathlib import Path

from historical_v3_common import ROOT, fact, fetch, read_jsonl, record, source, write_jsonl
from historical_v3_commodities import PAGE, PINK, SERIES as BASE, month_label, money

# Extra Pink Sheet series not covered by the base adapter.
EXTRA = {
    "Palm oil": ("palm oil", "a tonne", "MY", "Kuala Lumpur", "commodity:palm-oil", None),
    "Palm kernel oil": ("palm kernel oil", "a tonne", "MY", "Kuala Lumpur", "commodity:palm-kernel-oil", None),
    "Groundnuts": ("groundnuts (peanuts)", "a tonne", "NL", "Rotterdam", "commodity:groundnuts", None),
    "Groundnut oil **": ("groundnut oil", "a tonne", "NL", "Rotterdam", "commodity:groundnut-oil", None),
    "Coal, South African **": ("South African thermal coal", "a tonne", "ZA", "Richards Bay", "commodity:coal-za", None),
    "Potassium chloride **": ("potash (potassium chloride)", "a tonne", "CA", "Vancouver", "commodity:potash", None),
    "Beef **": ("beef (Australia/New Zealand)", "a kilogram", "AU", "Canberra", "commodity:beef", None),
    "Plywood": ("tropical plywood (Tokyo wholesale)", "a sheet", "JP", "Tokyo", "commodity:plywood", None),
    "Rubber, TSR20 **": ("natural rubber (TSR 20)", "a kilogram", "SG", "Singapore", "commodity:rubber-tsr20", None),
}
SERIES = {**BASE, **EXTRA}
# Benchmark as the workbook's Description sheet gives it for 2000-2015.
BENCH = {
    "Crude oil, Brent": "UK Brent 38 API spot", "Crude oil, WTI": "US West Texas Intermediate 40 API spot",
    "Crude oil, Dubai": "Dubai Fateh 32 API spot", "Natural gas, US": "spot price at Henry Hub, Louisiana",
    "Natural gas, Europe": "average import border price into Europe",
    "Liquefied natural gas, Japan": "Japanese LNG import price, cif",
    "Coal, Australian": "thermal coal f.o.b. Newcastle/Port Kembla", "Coal, South African **": "thermal coal f.o.b. Richards Bay",
    "Cocoa": "International Cocoa Organization daily price", "Coffee, Arabica": "ICO indicator price, other mild Arabicas",
    "Coffee, Robusta": "ICO indicator price, Robustas", "Tea, Colombo": "Colombo auctions, Sri Lankan origin",
    "Tea, Kolkata": "Kolkata auctions, leaf", "Tea, Mombasa": "Mombasa/Nairobi auctions, African origin",
    "Coconut oil": "Philippines/Indonesia crude, CIF NW Europe", "Fish meal": "German, 64% protein, Hamburg",
    "Groundnuts": "US Runners 40/50, CFR NW Europe", "Groundnut oil **": "US crude, FOB South-East",
    "Palm oil": "Malaysian RBD, CIF Rotterdam", "Palm kernel oil": "Malaysian crude, CIF NW Europe",
    "Soybeans": "US origin, CIF Rotterdam", "Soybean oil": "Dutch crude degummed, FOB NW Europe",
    "Soybean meal": "Brazilian pellets 48% protein, CIF Rotterdam", "Rapeseed oil": "Dutch, FOB Rotterdam",
    "Sunflower oil": "European crude, FOB Rotterdam / NW Europe ports", "Maize": "US no. 2 yellow, f.o.b. US Gulf ports",
    "Sorghum": "US no. 2 milo yellow, f.o.b. Gulf ports", "Rice, Thai 5% ": "Thai 5% broken white rice, f.o.b. Bangkok",
    "Rice, Viet Namese 5%": "Vietnamese 5% broken, f.o.b. Hanoi", "Wheat, US SRW": "US no. 2 soft red winter, Gulf export price",
    "Wheat, US HRW": "US no. 1 hard red winter, Gulf export price", "Banana, Europe": "Central and South American, major brands, Europe",
    "Banana, US": "Central and South American, US import price", "Beef **": "Australia/New Zealand mixed trimmings 85%, US East Coast",
    "Orange": "Mediterranean navel, EU import price, c.i.f. Paris", "Shrimps, Mexican": "US brown shrimp, Gulf of Mexico, wholesale",
    "Sugar, EU": "EU negotiated import price for ACP raw sugar", "Sugar, US": "US nearby futures contract",
    "Sugar, world": "International Sugar Agreement daily price, raw", "Tobacco, US import u.v.": "US general import unit value",
    "Logs, Cameroon": "sapele logs, f.o.b. Douala", "Logs, Malaysian": "Sarawak meranti logs, Tokyo importer price",
    "Sawnwood, Cameroon": "sapele sawnwood, Cameroonian ports", "Sawnwood, Malaysian": "dark red meranti, c. & f. UK ports",
    "Plywood": "Lauan 3-ply, wholesale spot Tokyo", "Cotton, A Index": "Cotlook A index, middling 1-3/32 inch",
    "Rubber, RSS3": "RSS grade, Singapore", "Rubber, TSR20 **": "TSR 20, SGX/SICOM nearby futures",
    "Phosphate rock": "f.o.b. North Africa", "DAP": "spot, f.o.b. US Gulf", "TSP": "spot, import US Gulf",
    "Urea ": "prill spot, f.o.b. Black Sea", "Potassium chloride **": "muriate of potash, f.o.b. Vancouver",
    "Aluminum": "LME primary ingots", "Copper": "LME grade A cathodes", "Lead": "LME refined 99.97%",
    "Tin": "LME refined 99.85%", "Nickel": "LME cathodes", "Zinc": "LME high grade",
    "Iron ore, cfr spot": "fines 62% Fe, c.f.r. China", "Gold": "London afternoon fixing, 99.5% fine",
    "Silver": "London fixing, 99.9% refined", "Platinum": "London afternoon fixing, 99.9% refined",
}
# Spec changes (from the Description sheet): year-on-year comparisons touching these years are skipped,
# and record windows start in the first year after the change.
BREAKS = {
    "Palm oil": [2001, 2002], "Sunflower oil": [2011, 2012], "Natural gas, Europe": [2000, 2001, 2010, 2011],
    "Coal, Australian": [2002, 2003], "Coal, South African **": [2002, 2003, 2006, 2007],
    "Banana, Europe": [2006, 2007], "Cotton, A Index": [2006, 2007], "Rubber, RSS3": [2000, 2001, 2004, 2005],
    "Sawnwood, Malaysian": [2005, 2006], "Soybeans": [2007, 2008], "Palm kernel oil": [2001, 2002],
    "Groundnut oil **": [1999, 2000], "Groundnuts": [1999, 2000], "Coconut oil": [1999, 2000],
    "Fish meal": [1999, 2000], "Soybean meal": [1999, 2000], "Soybean oil": [1999, 2000],
    "Shrimps, Mexican": [2004, 2005], "Beef **": [1995, 1996], "Aluminum": [2005], "Nickel": [2005],
    "Iron ore, cfr spot": [2009], "Logs, Malaysian": [1993, 1994],
}
START, END = 2000, 2015
SPAN, STOOD = 20, 10
FACTOR, FLOOR = 2.5, 0.15
SLUG = "pinkannual"


def load():
    import openpyxl
    blob, sha, retrieved = fetch(PINK, binary=True)
    sheet = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)["Monthly Prices"]
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[4]
    data = {}
    for col, name in enumerate(header):
        if name not in SERIES:
            continue
        first = SERIES[name][5]
        pts = []
        for row in rows[6:]:
            stamp, value = row[0], row[col]
            if isinstance(stamp, str) and "M" in stamp and isinstance(value, (int, float)):
                y, m = stamp.split("M")
                st = f"{y}-{m}"
                if not first or st >= first:
                    pts.append((st, float(value)))
        data[name] = pts
    return data, sha, retrieved


def annual(points):
    by = {}
    for st, v in points:
        by.setdefault(int(st[:4]), []).append(v)
    return {y: sum(v) / 12 for y, v in by.items() if len(v) == 12}


def unit_money(value, unit):
    if unit == "a sheet":  # plywood is quoted in US cents per sheet
        return f"{value:,.1f} US cents"
    return money(value)


def build(name, points, src):
    label, unit, iso2, place, asset, _ = SERIES[name]
    slug = asset.split(":")[1]
    cap = label[0].upper() + label[1:]
    plural = label.split(" (")[0].split()[-1] in {"bananas", "oranges", "soybeans", "groundnuts", "logs"} or label.startswith("bananas")
    sfx = "" if plural else "s"
    bench = f"The benchmark is {label} ({BENCH[name]}), in nominal US dollars, as defined in the World Bank Pink Sheet."
    if unit == "a sheet":
        bench = f"The benchmark is {label} ({BENCH[name]}), quoted in US cents per sheet, as defined in the World Bank Pink Sheet."
    ann = annual(points)
    breaks = set(BREAKS.get(name, []))
    window_start = max([min(ann)] + [b + 1 for b in breaks if b <= END])
    moves = [abs(ann[y] / ann[y - 1] - 1) for y in ann if y - 1 in ann and y not in breaks and ann[y - 1]]
    typical = statistics.median(moves) if len(moves) >= 10 else None
    out = []
    for y in range(START, END + 1):
        if y not in ann:
            continue
        v = ann[y]
        months = [(s, p) for s, p in points if s.startswith(str(y))]
        hi = max(months, key=lambda p: p[1]); lo = min(months, key=lambda p: p[1])
        rng = fact("F3", f"Within {y}, monthly averages ranged from {unit_money(lo[1], unit)} in {month_label(lo[0])} "
                         f"to {unit_money(hi[1], unit)} in {month_label(hi[0])}.", "S1", "context")
        # ---- annual move
        if typical and y - 1 in ann and y not in breaks and y - 1 not in breaks:
            chg = v / ann[y - 1] - 1
            if abs(chg) >= max(FLOOR, FACTOR * typical):
                facts = [fact("F1", f"World Bank Pink Sheet data put the {y} average price of {label} at "
                                    f"{unit_money(v, unit)} {unit if unit != 'a sheet' else 'per sheet'}, against {unit_money(ann[y - 1], unit)} in {y - 1}, "
                                    f"a change of {chg * 100:+.1f}%.", "S1"),
                         fact("F2", f"The median year-on-year move in the series' annual averages "
                                    f"({min(ann)}-{max(ann)}, complete years) was {typical * 100:.1f}%, so the {y} move "
                                    f"was {abs(chg) / typical:.1f} times the typical change.", "S1", "context"),
                         rng, fact("F4", bench, "S1", "context")]
                verb = ("jump" if chg > 0 else "slump") + sfx
                head = f"{cap} {verb} {abs(chg) * 100:.0f}% on the year in {y}"
                out.append(("annual", y, record(
                    event_id=f"{SLUG}-xp5-annual-{slug}-{y}", day=f"{y}-12-31", precision="year",
                    theme="commodities", event_type="commodity-annual-move", country=iso2, place=place, facts=facts,
                    sources=[src], headline=head[:120], assets=[asset],
                    dedupe_terms=[label.split(" (")[0], "annual average price"],
                    importance=2 if abs(chg) >= 0.4 else 1)))
        # ---- long-window record (annual)
        prior = {k: a for k, a in ann.items() if window_start <= k < y}
        if len(prior) >= SPAN:
            for kind, better in (("high", lambda a, b: a > b), ("low", lambda a, b: a < b)):
                if not all(better(v, a) for a in prior.values()):
                    continue
                prev_best = (max if kind == "high" else min)(prior, key=prior.get)
                if y - prev_best < STOOD:
                    continue
                word = "highest" if kind == "high" else "lowest"
                f2 = (f"The previous {word} annual average since {window_start} was {unit_money(prior[prev_best], unit)} "
                      f"in {prev_best}, so the {y} figure was {(v / prior[prev_best] - 1) * 100:+.1f}% against it.")
                window_note = ("the series began in" if window_start == min(ann) else "the comparable series began in")
                facts = [fact("F1", f"World Bank Pink Sheet data put the {y} average price of {label} at "
                                    f"{unit_money(v, unit)}{'' if unit == 'a sheet' else ' ' + unit}, the {word} annual average "
                                    f"in nominal terms since {window_note} {window_start}.", "S1"),
                         fact("F2", f2, "S1", "context"), rng, fact("F4", bench, "S1", "context")]
                head = f"{cap} hit{sfx} a {word} annual average since {window_start} in {y}"
                if len(head) > 120:
                    head = f"{cap}: {word} annual average since {window_start} ({y})"
                out.append(("record", y, record(
                    event_id=f"{SLUG}-xp5-record{kind}-{slug}-{y}", day=f"{y}-12-31", precision="year",
                    theme="commodities", event_type=f"commodity-annual-record-{kind}", country=iso2, place=place,
                    facts=facts, sources=[src], headline=head[:120], assets=[asset],
                    dedupe_terms=[label.split(" (")[0], f"record annual {kind}"], importance=2)))
    # ---- first crossing of a round price (upward), at most one per year
    levels = sorted({m * 10 ** k for k in range(-2, 6) for m in (1, 2, 5)})
    best = 0.0
    seen = {}
    for i, (st, v) in enumerate(points):
        y = int(st[:4])
        crossed = [L for L in levels if best < L <= v]
        best = max(best, v)
        if not crossed or not START <= y <= END or i == 0 or int(st[:4]) - 1 < int(points[0][0][:4]) + 5:
            continue
        if any(st[:4] == str(b) for b in breaks):
            continue
        L = crossed[-1]
        prev_st, prev_v = points[i - 1]
        seen[y] = (st, v, L, prev_st, prev_v)
    for y, (st, v, L, prev_st, prev_v) in seen.items():
        lvl = unit_money(L, unit)
        facts = [fact("F1", f"World Bank Pink Sheet data put the {month_label(st)} average price of {label} at "
                            f"{unit_money(v, unit)}{'' if unit == 'a sheet' else ' ' + unit}, the first monthly average at or above "
                            f"{lvl} in the series, which starts in {points[0][0][:4]}.", "S1"),
                 fact("F2", f"The previous month, {month_label(prev_st)}, averaged {unit_money(prev_v, unit)}, so the "
                            f"price moved {(v / prev_v - 1) * 100:+.1f}% in a month.", "S1", "context"),
                 fact("F4", bench, "S1", "context")]
        head = f"{cap} top{sfx} {lvl} for the first time ({month_label(st)})"
        if len(head) > 120:
            head = f"{cap.split(' (')[0]} top{sfx} {lvl} for the first time ({month_label(st)})"
        out.append(("cross", y, record(
            event_id=f"{SLUG}-xp5-cross-{slug}-{st}", day=f"{st}-01", precision="month", theme="commodities",
            event_type="commodity-price-threshold", country=iso2, place=place, facts=facts, sources=[src],
            headline=head[:120], assets=[asset], dedupe_terms=[label.split(" (")[0], f"{lvl} first"],
            importance=2)))
    for kind, y, rec in out:
        rec["dedup_keys"] = [f"{SLUG}|{slug}|{kind}|{rec['date'][:7] if kind == 'cross' else y}"]
    return out


# ---------------------------------------------------------------- dedupe
def existing():
    ids, keys, rows = set(), set(), []
    base = ROOT / "data/historical/v3"
    paths = [*glob.glob(str(base / "candidates/**/*.jsonl.gz"), recursive=True),
             *glob.glob(str(base / "packets/*.jsonl.gz")), *glob.glob(str(base / "backfill16/holds/*.jsonl.gz")),
             *glob.glob(str(base / "articles/*.jsonl.gz"))]
    for p in paths:
        if "xp5" in p:
            continue
        try:
            rows += read_jsonl(p)
        except Exception:
            pass
    listing = subprocess.run(["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", "origin/codex-exp",
                              "data/historical/v3/candidates/"], capture_output=True, text=True).stdout.split()
    for p in listing:
        if p.endswith(".jsonl.gz"):
            blob = subprocess.run(["git", "-C", str(ROOT), "show", f"origin/codex-exp:{p}"], capture_output=True).stdout
            try:
                rows += [json.loads(l) for l in gzip.decompress(blob).decode().splitlines() if l.strip()]
            except Exception:
                pass
    pub = Path("/tmp/claude-0/-home-user/d3357c4d-8805-5d64-b432-3085b8d78598/scratchpad/pub.json")
    if pub.exists():
        rows += json.loads(pub.read_text()).get("articles", [])
    for r in rows:
        for k in ("event_id", "draft_id"):
            if r.get(k):
                ids.add(r[k])
        keys.update(r.get("dedup_keys") or [])
    return ids, keys, rows


ENERGY_WORDS = {"oil": ("oil", "crude", "petroleum"), "gas": ("gas", "lng"), "coal": ("coal",)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/historical/v3/candidates/pinkannual-xp5-2000-2015.jsonl.gz")
    args = ap.parse_args()
    data, sha, retrieved = load()
    src = source("S1", "World Bank Commodity Price Data (The Pink Sheet), monthly prices", PAGE, "A", "CC BY 4.0",
                 "World Bank, Commodity Price Data (The Pink Sheet), CC BY 4.0", sha, retrieved, download=PINK,
                 catalog="https://datacatalog.worldbank.org/search/dataset/0037798")
    built = []
    for name, pts in data.items():
        built += build(name, pts, src)
    ids, keys, rows = existing()
    monthly = {r.get("event_id") or r.get("draft_id") for r in rows}
    monthly_heads = {str(r.get("event_id") or r.get("draft_id")): str(r.get("headline_seed") or r.get("headline") or "")
                     for r in rows if str(r.get("event_id") or r.get("draft_id") or "").startswith("pink-")}
    energy = [r for r in rows if str(r.get("event_id") or r.get("draft_id") or "").startswith(("eia-", "energy2", "energy3", "ember"))]
    keep, near = [], []
    seen_ids = set()
    for kind, y, rec in built:
        if rec["event_id"] in ids or set(rec["dedup_keys"]) & keys or rec["event_id"] in seen_ids:
            continue
        seen_ids.add(rec["event_id"])
        slug = rec["links"]["assets"][0].split(":")[1]
        reasons = []
        if kind == "cross" and f"pink-{slug}-{rec['date'][:7]}" in monthly:
            reasons.append(f"same month as existing pink-{slug}-{rec['date'][:7]}")
        if kind == "record":
            same = [m for m, h in monthly_heads.items() if m.startswith(f"pink-{slug}-{y}-") and "record nominal" in h]
            if same:
                reasons.append(f"existing record-level monthly episode in {y}: {', '.join(sorted(same)[:3])}")
        topic = next((t for t, ws in ENERGY_WORDS.items() if any(w in rec["dedupe_terms"][0].lower() for w in ws)), None)
        if topic:
            hits = [str(r.get("event_id") or r.get("draft_id")) for r in energy
                    if rec["countries"][0] in (r.get("countries") or []) and str(r.get("date", ""))[:4] == str(y)
                    and any(w in str(r.get("event_id") or r.get("draft_id")) for w in ENERGY_WORDS[topic])]
            if hits:
                reasons.append(f"energy record same country/year/subject: {', '.join(sorted(hits)[:3])}")
        if reasons:
            rec["near_duplicate_of"] = reasons
            near.append(rec)
        else:
            keep.append(rec)
    keep.sort(key=lambda r: (r["date"], r["event_id"]))
    out = Path(args.out)
    write_jsonl(out, keep)
    write_jsonl(str(out).replace(".jsonl.gz", "-near-duplicates.jsonl.gz"), near)
    write_jsonl(str(out).replace(".jsonl.gz", "-licence-uncertain.jsonl.gz"), [])
    print(f"{len(keep)} kept, {len(near)} near-duplicates -> {out}")


if __name__ == "__main__":
    main()
