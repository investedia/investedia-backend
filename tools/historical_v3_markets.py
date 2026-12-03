"""Country-year market-size, investment, savings and export events from World Bank WDI (2000-2025).

Families (event_id ``wdi-<family>-<ISO2>-YYYY``), none produced by another adapter:

* gdp-milestone    - GDP in current US$ (NY.GDP.MKTP.CD) first reaches US$100bn, 500bn, 1tn, 5tn or 10tn: every
                     earlier printed value below the threshold and the current printed value at or above it;
* investment-swing - gross capital formation (NE.GDI.TOTL.ZS, % of GDP) moves by max(5 points, 2.5x the
                     country's own median yearly move);
* savings-swing    - gross savings (NY.GNS.ICTR.ZS, % of GDP) moves by max(6 points, 2.5x own median move);
* exports-value    - exports of goods and services in current US$ (NE.EXP.GNFS.CD) change by 30% or more and
                     2.5x own median relative change, at US$5bn or more (current year for a rise, previous for a
                     fall); skipped where ``wdi-export-shock-*`` (real export growth, shocks adapter) has the year;
* hightech-exports - high-technology exports (TX.VAL.TECH.CD), only if the licence check clears it;
* income-group     - World Bank income-group transitions by fiscal year, from the historical classification
                     file (OGHIST), only if that file and its CC BY 4.0 licence page are reachable; otherwise
                     nothing is derived.

Licence (``LICENCE``, filled at start-up): each indicator's WDI metadata must say CC BY 4.0 and its original
publisher must not be one with its own restrictive terms (IEA, IMF IFS, UN Tourism, WTO, UN Comtrade).
Exclusions are printed. Events are capped per country-family (3, high-income 1), most unusual first; facts
state only figures, and unusual moves carry review_flags.

    python tools/historical_v3_markets.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import io
import json
import re
from collections import Counter

import historical_v3_economy as eco
from historical_v3_common import countries, fact, fetch, possessive, record, source, with_article, write_jsonl
from historical_v3_economy import cap_events, has_zero, income_levels, pct, typical_move, unusual
from historical_v3_energy2 import BORN, existing_keys, ordinal
from historical_v3_wdi import ATTRIBUTION, WDI

GDP_USD, GCF, GNS = "NY.GDP.MKTP.CD", "NE.GDI.TOTL.ZS", "NY.GNS.ICTR.ZS"
EXP_USD, EXP_GDP, TECH = "NE.EXP.GNFS.CD", "NE.EXP.GNFS.ZS", "TX.VAL.TECH.CD"
EXTRA = {GDP_USD: "GDP (current US$)", GCF: "gross capital formation (% of GDP)",
         GNS: "gross savings (% of GDP)", EXP_USD: "exports of goods and services (current US$)",
         EXP_GDP: "exports of goods and services (% of GDP)", TECH: "high-technology exports (current US$)"}
RESTRICTED = re.compile(r"International Energy Agency|\bIEA\b|UN Tourism|World Tourism Organization|UNWTO|"
                        r"International Financial Statistics|World Trade Organization|\bWTO\b|Comtrade", re.I)
LICENCE = {}
THRESHOLDS = (1e11, 5e11, 1e12, 5e12, 1e13)
CAP, CAP_HIC = 3, 1
COVERED = {"exports-value": ("wdi-export-shock-",)}
OGHIST = "https://datacatalogfiles.worldbank.org/ddh-published/0037712/DR0090754/OGHIST.xlsx"
OGHIST_PAGE = "https://datacatalogapi.worldbank.org/ddhxext/DatasetView?dataset_unique_id=0037712"
OGHIST_META = ["", ""]  # sha256, retrieved_at of the classification file
GROUPS = {"L": "low income", "LM": "lower-middle income", "UM": "upper-middle income", "H": "high income"}


def check_licence(indicator):
    ok = eco.check_licence(indicator)
    row = dict(eco.LICENCE[indicator])
    if ok and RESTRICTED.search(row["source"] or ""):
        ok, row["ok"] = False, False
        row["reason"] = f"third-party publisher with own terms: {RESTRICTED.search(row['source']).group(0)}"
    LICENCE[indicator] = row
    return ok


def _url(indicator, page=1):
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?format=json&date=1990:2025&per_page=4000&page={page}")


class MarketWDI(WDI):
    def __init__(self):
        super().__init__()
        self.missing, self.excluded = [], {}
        for indicator in EXTRA:
            if not check_licence(indicator):
                self.excluded[indicator] = LICENCE[indicator]["reason"]
                continue
            try:
                rows, page, pages = [], 1, 1
                while page <= pages:
                    text, sha, retrieved = fetch(_url(indicator, page))
                    head, data = json.loads(text)
                    pages = head["pages"]
                    rows += data or []
                    if page == 1:
                        first = (sha, retrieved)
                    page += 1
            except Exception as error:
                self.missing.append(f"{indicator} ({error})")
                continue
            self.meta[indicator] = first
            for row in rows:
                if row["value"] is not None and row["country"]["id"] and round(float(row["value"]), 1) != 0:
                    self.values[(indicator, row["country"]["id"], int(row["date"]))] = float(row["value"])

    def source(self, sid, indicator, iso2):
        if indicator not in EXTRA:
            return super().source(sid, indicator, iso2)
        sha, retrieved = self.meta[indicator]
        return source(sid, f"World Bank, World Development Indicators ({indicator})",
                      f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
                      "A", "CC BY 4.0", ATTRIBUTION, sha, retrieved, api=_url(indicator))


# ---------------------------------------------------------------- pure helpers
def usd(v):
    """Printed US$ amount: trillions with 2 decimals, billions with 1 decimal."""
    a = abs(v)
    s = f"US${a / 1e12:,.2f} trillion" if a >= 1e12 else f"US${a / 1e9:,.1f} billion"
    return ("minus " if v < 0 else "") + s


def printed(v):
    """The value `usd` prints, back in US$."""
    return round(v / 1e12, 2) * 1e12 if abs(v) >= 1e12 else round(v / 1e9, 1) * 1e9


def label_usd(t):
    return f"US${t / 1e12:g} trillion" if t >= 1e12 else f"US${t / 1e9:g} billion"


def gdp_milestone(series, year):
    """Largest threshold first reached in `year` on printed values (previous year must exist)."""
    now, before = series.get(year), series.get(year - 1)
    earlier = [v for y, v in series.items() if y < year]
    if now is None or before is None or not earlier:
        return None
    top = max(printed(v) for v in earlier)
    hit = [t for t in THRESHOLDS if printed(now) >= t > top]
    return max(hit) if hit else None


def point_move(now, before):
    """Change in percentage points between the printed (1-decimal) levels."""
    return round(round(now, 1) - round(before, 1), 1)


def gdp_rank(wdi, iso2, year, real):
    vals = sorted(((wdi.get(GDP_USD, c, year), c) for c in real if wdi.get(GDP_USD, c, year)), reverse=True)
    return next((i for i, (_, c) in enumerate(vals, 1) if c == iso2), None), len(vals)


def income_history():
    """iso3 -> {fiscal year: group code} from OGHIST, or {} when the file or its CC BY licence is unreachable."""
    try:
        page, _, _ = fetch(OGHIST_PAGE, retries=1)
        if not re.search(r"CC[ -]?BY[ -]?4\.0|Creative Commons Attribution 4\.0", page, re.I):
            print("income-group: OGHIST licence page does not state CC BY 4.0, nothing derived")
            return {}
        blob, sha, retrieved = fetch(OGHIST, binary=True, retries=1)
        OGHIST_META[:] = [sha, retrieved]
        import openpyxl
        sheet = openpyxl.load_workbook(io.BytesIO(blob), read_only=True)["Country Analytical History"]
    except Exception as error:  # unreachable or unreadable: derive nothing
        print(f"income-group: OGHIST unavailable ({error}), nothing derived")
        return {}
    rows = list(sheet.iter_rows(values_only=True))
    head = next(r for r in rows if r and any(str(c or "").startswith("FY") for c in r))
    years = {i: int("20" + str(c)[2:4]) if int(str(c)[2:4]) < 50 else int("19" + str(c)[2:4])
             for i, c in enumerate(head) if str(c or "").startswith("FY")}
    out = {}
    for r in rows[rows.index(head) + 1:]:
        if r and isinstance(r[0], str) and len(r[0]) == 3:
            out[r[0]] = {years[i]: str(r[i]).strip() for i in years if str(r[i] or "").strip() in GROUPS}
    return out


# ---------------------------------------------------------------- builder
def build_country(wdi, info, start, end, ids=frozenset(), high_income=False, real=(), history=None):
    iso2, name = info["iso2"], info["name"]
    the, pos = with_article(name), possessive(name)
    g = lambda ind, y: wdi.get(ind, iso2, y)  # noqa: E731
    s = {ind: {y: v for y in range(1990, 2026) if (v := g(ind, y)) is not None} for ind in EXTRA if ind in wdi.meta}
    typ = {ind: typical_move(v) for ind, v in s.items()}
    found = {}

    def add(family, year, etype, theme, ind, lead, head, ctx, score, imp=1, flags=()):
        if year < BORN.get(iso2, 0) or any(f"{p}{iso2}-{year}" in ids for p in COVERED.get(family, ())):
            return
        found.setdefault(family, []).append(dict(year=year, type=etype, theme=theme, lead=(ind, lead), head=head,
                                                 ctx=list(ctx), score=score, imp=imp, flags=list(flags)))

    for year in range(start, end + 1):
        if GDP_USD in s and (t := gdp_milestone(s[GDP_USD], year)):
            now, before = g(GDP_USD, year), g(GDP_USD, year - 1)
            lead = (f"World Bank data show that {pos} GDP in current US dollars reached {usd(now)} in {year}, the "
                    f"first year in the series at or above {label_usd(t)}.")
            ctx = [(GDP_USD, f"{pos[0].upper() + pos[1:]} GDP in current US dollars had been {usd(before)} in {year - 1}.")]
            rank, n = gdp_rank(wdi, iso2, year, real)
            if rank:
                ctx.append((GDP_USD, f"On World Bank GDP figures in current US dollars, {the} ranked {ordinal(rank)} of {n} "
                                     f"economies with data in {year}."))
            add("gdp-milestone", year, "gdp-milestone", "markets", GDP_USD, lead,
                f"{pos} economy passes {label_usd(t)} in {year}", ctx, THRESHOLDS.index(t) + 2,
                2 if t >= 1e12 else 1)

        for ind, family, floor, word, theme in ((GCF, "investment-swing", 5, "gross capital formation", "markets"),
                                                (GNS, "savings-swing", 6, "gross savings", "markets")):
            if ind not in s or g(ind, year) is None or g(ind, year - 1) is None:
                continue
            now, before = g(ind, year), g(ind, year - 1)
            move = point_move(now, before)
            if not unusual(move, typ[ind], floor) or move == 0:
                continue
            way = "up" if move > 0 else "down"
            verb = "were" if ind == GNS else "was"
            lead = (f"World Bank data show that {pos} {word} {verb} equal to {now:.1f}% of GDP in {year}, {way} "
                    f"{abs(move):.1f} percentage points from {before:.1f}% in {year - 1}.")
            if ind == GCF:
                head = f"Investment in {the} {'jumps' if move > 0 else 'drops'} to {now:.1f}% of GDP in {year}"
            else:
                head = f"Gross savings in {the} {'jump' if move > 0 else 'drop'} to {now:.1f}% of GDP in {year}"
            ctx = []
            if g(ind, year - 2) is not None and round(g(ind, year - 2), 1) not in (round(now, 1), round(before, 1)):
                ctx.append((ind, f"{word[0].upper() + word[1:]} had been {g(ind, year - 2):.1f}% of GDP in {year - 2}."))
            other, oword = (GNS, "gross savings") if ind == GCF else (GCF, "gross capital formation")
            if other in s and g(other, year) is not None:
                ctx.append((other, f"World Bank data put {pos} {oword} at {g(other, year):.1f}% of GDP in {year}."))
            flags = ["move of 20 points or more: check for a series break or rebasing"] if abs(move) >= 20 else []
            add(family, year, f"{family}-{way}", theme, ind, lead, head, ctx, abs(move) / (typ[ind] or 1),
                2 if abs(move) >= 10 else 1, flags)

        for ind, family, floor, base, word in ((EXP_USD, "exports-value", 30, 5e9, "exports of goods and services"),
                                               (TECH, "hightech-exports", 40, 1e9, "high-technology exports")):
            if ind not in s or g(ind, year) is None or g(ind, year - 1) is None:
                continue
            now, before = g(ind, year), g(ind, year - 1)
            c = pct(now, before)
            if c is None or abs(c) < floor or (now if c > 0 else before) < base:
                continue
            if not unusual(c, typical_move({y: v for y, v in s[ind].items() if y < year}, relative=True), floor):
                continue
            if usd(now) == usd(before):
                continue
            lead = (f"World Bank data show that {pos} {word} were {usd(now)} in current US dollars in {year}, "
                    f"{'up' if c > 0 else 'down'} {abs(c):.1f}% from {usd(before)} in {year - 1}.")
            head = f"{pos} {word} {'rise' if c > 0 else 'fall'} {abs(c):.1f}% to {usd(now)} in {year}"
            ctx = []
            if g(ind, year - 2) is not None and usd(g(ind, year - 2)) not in (usd(now), usd(before)):
                ctx.append((ind, f"{word[0].upper() + word[1:]} had been {usd(g(ind, year - 2))} in {year - 2}."))
            if ind == EXP_USD and EXP_GDP in s and g(EXP_GDP, year) is not None:
                ctx.append((EXP_GDP, f"World Bank data put {pos} exports of goods and services at "
                                     f"{g(EXP_GDP, year):.1f}% of GDP in {year}."))
            flags = ["change of more than 300%: check for a series break"] if abs(c) > 300 else []
            add(family, year, f"{family}-{'up' if c > 0 else 'down'}", "markets", ind, lead, head, ctx,
                abs(c) / 10, 2 if abs(c) >= 50 else 1, flags)

    out = []
    for family, events in found.items():
        for c in sorted(cap_events(events, CAP_HIC if high_income else CAP), key=lambda e: e["year"]):
            rec = _record(wdi, info, family, c, high_income)
            if rec:
                out.append(rec)
    out += income_events(wdi, info, start, end, history or {}, high_income)
    return out


def income_events(wdi, info, start, end, history, high_income):
    """Income-group transitions (fiscal year t classification differs from t-1); empty without OGHIST."""
    groups = history.get(info["iso3"], {})
    out = []
    for fy in range(start, end + 1):
        now, before = groups.get(fy), groups.get(fy - 1)
        if not now or not before or now == before or fy < BORN.get(info["iso2"], 0):
            continue
        up = list(GROUPS).index(now) > list(GROUPS).index(before)
        lead = (f"The World Bank's historical income classification places {with_article(info['name'])} in the "
                f"{GROUPS[now]} group for fiscal year {fy}, after {GROUPS[before]} in fiscal year {fy - 1}.")
        ev = dict(year=fy, type=f"income-group-{'up' if up else 'down'}", theme="markets", lead=("OGHIST", lead),
                  head=f"The World Bank {'moves' if up else 'reclassifies'} {with_article(info['name'])} to "
                       f"{GROUPS[now]} for fiscal {fy}", ctx=[], score=1, imp=2, flags=[])
        rec = _record(wdi, info, "income-group", ev, high_income)
        if rec:
            out.append(rec)
    return out


def _record(wdi, info, family, c, high_income):
    iso2, name, year = info["iso2"], info["name"], c["year"]
    sources, sids = [], {}

    def cite(indicator):
        if indicator not in sids:
            sids[indicator] = f"S{len(sids) + 1}"
            if indicator == "OGHIST":
                sources.append(source(sids[indicator], "World Bank historical income classification (OGHIST)",
                                      OGHIST, "A", "CC BY 4.0", "The World Bank (CC BY 4.0)", *OGHIST_META))
            else:
                sources.append(wdi.source(sids[indicator], indicator, iso2))
        return sids[indicator]

    ind, lead = c["lead"]
    if has_zero(lead):
        return None
    facts, seen = [fact("F1", lead, cite(ind))], {lead}
    for cind, text in c["ctx"]:
        if text in seen or has_zero(text) or sum(f["kind"] == "context" for f in facts) >= 3:
            continue
        seen.add(text)
        facts.append(fact(f"F{len(facts) + 1}", text, cite(cind), "context"))
    macro = wdi.growth_fact(f"F{len(facts) + 1}", "SX", iso2, name, year)
    if macro and not re.search(r"(?<![\d.])-?0\.0%", macro["text"]) and macro["text"] not in seen:
        macro["source"] = cite("NY.GDP.MKTP.KD.ZG")
        facts.append(macro)
    if sum(f["kind"] == "context" for f in facts) < 2 or len(c["head"]) > 120:
        return None
    head = c["head"][0].upper() + c["head"][1:]
    rec = record(event_id=f"wdi-{family}-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                 theme=c["theme"], event_type=c["type"], country=iso2, facts=facts, sources=sources,
                 headline=head, assets=[f"macro:{iso2}:gdp"], dedupe_terms=[name, family], confidence="high",
                 importance=max(1, c["imp"] - (1 if high_income else 0)))
    rec["dedup_keys"] = [f"markets|{family}|{iso2}|{year}"]
    rec["related_keys"] = []
    if c["flags"]:
        rec["review_flags"] = sorted(set(c["flags"]))
    return rec


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/markets-2000-2025.jsonl.gz")
    args = parser.parse_args()
    wdi = MarketWDI()
    print("Licence check:")
    for ind, row in LICENCE.items():
        print(f"  {'keep   ' if row['ok'] else 'EXCLUDE'} {ind}: {row['reason']}")
    ids, keys = existing_keys(skip=("markets-",))
    income = income_levels()
    history = income_history()
    table = {k: v for k, v in countries().items()
             if v["region"] and k not in {"TW", "XM"} and income.get(k) not in {None, "NA"}}
    rows = []
    for iso2, info in sorted(table.items()):
        rows += build_country(wdi, info, args.start, args.end, ids, income.get(iso2) == "HIC", table, history)
    rows = [r for r in rows if r["event_id"] not in ids and not set(r["dedup_keys"]) & keys]
    assert len({r["event_id"] for r in rows}) == len(rows)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")
    print("by family:", dict(Counter(r["event_id"][4:].rsplit("-", 2)[0] for r in rows).most_common()))
    print("by region:", dict(Counter(r["location"]["region"] for r in rows).most_common()))
    print("by year:", dict(sorted(Counter(r["date"][:4] for r in rows).items())))
    print("flagged:", sum("review_flags" in r for r in rows))
    print(f"excluded: {wdi.excluded or 'none'}; unavailable: {wdi.missing or 'none'}")


if __name__ == "__main__":
    main()
