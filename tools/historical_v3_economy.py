"""Country-year investment, fiscal, productivity, industry, tourism, resource and demographic events from
World Bank WDI (2000-2025).

Families (event_id ``wdi-<family>-<ISO2>-YYYY``):

* fdi-swing          - net FDI inflows (BX.KLT.DINV.WD.GD.ZS, % of GDP) move by max(5 points, 2.5x the country's
                       own typical yearly move) with a US$ change (BX.KLT.DINV.CD.WD) of US$500m or more, or turn
                       negative (disinvestment) at -1% of GDP or worse and US$500m or more;
* government-debt    - central government debt (GC.DOD.TOTL.GD.ZS) first reaches 60/90/100% of GDP, or rises by
                       max(8 points, 2.5x own typical move) (jumps of 15+ points already in ``wdi-debt-*`` skipped);
* fiscal-size-shift  - government revenue (GC.REV.XGRT.GD.ZS) or expense (GC.XPN.TOTL.GD.ZS) moves by max(5 points,
                       2.5x own typical move); cash balance (GC.BAL.CASH.GD.ZS) is context only (its swings are
                       the development adapter's fiscal-balance-swing family);
* productivity-shift - GDP per person employed (SL.GDP.PCAP.EM.KD) changes -6% or worse / +8% or more and at
                       least 2.5x the country's own typical yearly change;
* per-capita-income  - GDP per capita growth (NY.GDP.PCAP.KD.ZG) of -5% or worse / +8% or more, 2x own typical,
                       only where headline GDP growth is not itself a recession (-3%) or boom (10%) already covered;
* industry-shock     - manufacturing value added growth (NV.IND.MANF.KD.ZG) of -10%/+20% or industry growth
                       (NV.IND.TOTL.KD.ZG) of -12%/+25%, 2.5x own typical;
* tourism-arrivals   - international arrivals (ST.INT.ARVL) +/-40% at 500k or more (only if licence-cleared);
* resource-rents     - total natural resources rents (NY.GDP.TOTL.RT.ZS) move by max(8 points, 2.5x own typical);
* energy-shift       - energy use per capita / renewable electricity share (only if licence-cleared);
* demographic-milestone - first population decline after five years of growth (1m+ people), fertility first
                       below 2.1, urban share first above 50%, working-age share first reaching 65/70%.

Every indicator's World Bank metadata is checked at start-up (``LICENCE``): only CC BY 4.0 series with no
third-party publisher restriction are used. Events are capped per country and family (3, high-income 2), ranked
by how unusual they are for the country. Facts state only the figures; unusual moves carry review_flags.

    python tools/historical_v3_economy.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import statistics
from collections import Counter

from historical_v3_common import (ROOT, countries, fact, fetch, possessive, read_jsonl, record, source,
                                  with_article, write_jsonl)
from historical_v3_wdi import ATTRIBUTION, WDI

GDP, CPI = "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG"
FDI_GDP, FDI_USD = "BX.KLT.DINV.WD.GD.ZS", "BX.KLT.DINV.CD.WD"
DEBT, FISC, REV, EXPN = "GC.DOD.TOTL.GD.ZS", "GC.BAL.CASH.GD.ZS", "GC.REV.XGRT.GD.ZS", "GC.XPN.TOTL.GD.ZS"
PROD, PCAP = "SL.GDP.PCAP.EM.KD", "NY.GDP.PCAP.KD.ZG"
MANF, MANF_SH, IND = "NV.IND.MANF.KD.ZG", "NV.IND.MANF.ZS", "NV.IND.TOTL.KD.ZG"
ARVL, RCPT = "ST.INT.ARVL", "ST.INT.RCPT.CD"
RENT, OIL, ENERGY, RENEW = "NY.GDP.TOTL.RT.ZS", "NY.GDP.PETR.RT.ZS", "EG.USE.PCAP.KG.OE", "EG.ELC.RNEW.ZS"
POP, WORK, URB, TFR = "SP.POP.TOTL", "SP.POP.1564.TO.ZS", "SP.URB.TOTL.IN.ZS", "SP.DYN.TFRT.IN"
EXTRA = {FDI_GDP: "FDI net inflows (% of GDP)", FDI_USD: "FDI net inflows (US$)",
         DEBT: "central government debt (% of GDP)", FISC: "cash surplus/deficit (% of GDP)",
         REV: "revenue excluding grants (% of GDP)", EXPN: "expense (% of GDP)",
         PROD: "GDP per person employed (constant 2021 PPP $)", PCAP: "GDP per capita growth",
         MANF: "manufacturing value added growth", MANF_SH: "manufacturing value added (% of GDP)",
         IND: "industry value added growth", ARVL: "international tourism arrivals",
         RCPT: "international tourism receipts (US$)", RENT: "total natural resources rents (% of GDP)",
         OIL: "oil rents (% of GDP)", ENERGY: "energy use (kg of oil equivalent per capita)",
         RENEW: "renewable electricity output (% of total)", POP: "population, total",
         WORK: "population ages 15-64 (% of total)", URB: "urban population (% of total)",
         TFR: "fertility rate (births per woman)"}
# publishers whose own terms restrict redistribution even where the WDI page shows CC BY 4.0
RESTRICTED = re.compile(r"International Energy Agency|\bIEA\b|UN Tourism|World Tourism Organization|UNWTO", re.I)
LICENCE = {}  # indicator -> {"licence", "source", "ok", "reason"}; filled by check_licence()
CAP, CAP_HIC = 3, 2
# families already produced by other adapters for the same country-year (event_id prefixes)
COVERED = {
    "fdi-swing": ("wdi-fdi-",),
    "government-debt": ("wdi-debt-",),
    "fiscal-size-shift": ("wdi-fiscal-balance-swing-",),
    "productivity-shift": ("wdi-stress-", "wdi-growth-"),
    "per-capita-income": ("wdi-stress-", "wdi-growth-"),
    "tourism-arrivals": ("wdi-tourism-",),
}


def _url(indicator, page=1):
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?format=json&date=1990:2025&per_page=4000&page={page}")


def check_licence(indicator):
    """Read the indicator's WDI metadata; keep it only if CC BY 4.0 and not from a restricted publisher."""
    try:
        text, _, _ = fetch(f"https://api.worldbank.org/v2/sources/2/series/{indicator}/metadata?format=json")
        meta = {v["id"]: v["value"] for v in json.loads(text)["source"][0]["concept"][0]["variable"][0]["metatype"]}
        text, _, _ = fetch(f"https://api.worldbank.org/v2/indicator/{indicator}?format=json")
        org = (json.loads(text)[1][0].get("sourceOrganization") or "")
    except Exception as error:  # metadata unavailable: cannot verify the licence, so exclude
        LICENCE[indicator] = {"licence": None, "source": None, "ok": False, "reason": f"metadata unavailable ({error})"}
        return False
    licence, src = meta.get("License_Type", ""), " ".join([meta.get("Source", ""), org])
    ok, reason = True, "CC BY 4.0, no third-party restriction noted"
    if licence.replace("-", " ").replace("  ", " ").upper() not in {"CC BY 4.0", "CC BY 4.0 "}:
        ok, reason = False, f"licence is {licence or 'not stated'}"
    elif RESTRICTED.search(src):
        ok, reason = False, f"third-party publisher with own terms: {RESTRICTED.search(src).group(0)}"
    LICENCE[indicator] = {"licence": licence, "source": src.strip()[:160], "ok": ok, "reason": reason}
    return ok


class EconWDI(WDI):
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
            except Exception as error:  # unavailable indicator: report, carry on
                self.missing.append(f"{indicator} ({error})")
                continue
            self.meta[indicator] = first
            for row in rows:
                # values that print as 0.0 cannot be told apart from gaps, so they are treated as missing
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
def typical_move(series, relative=False):
    """Median absolute yearly change (points, or % if relative) over the country's own history; None if < 8 obs."""
    moves = []
    for y, v in series.items():
        p = series.get(y - 1)
        if p is None:
            continue
        if relative:
            if p > 0:
                moves.append(abs((v / p - 1) * 100))
        else:
            moves.append(abs(v - p))
    return statistics.median(moves) if len(moves) >= 8 else None


def unusual(move, typical, floor, factor=2.5):
    """A move is significant if it clears the absolute floor and is `factor` times the country's typical move."""
    if move is None or abs(move) < floor:
        return False
    return typical is None or typical == 0 or abs(move) >= factor * typical


def pct(now, before, decimals=1):
    """Percentage change from unrounded values; None if the base prints as zero at `decimals`."""
    if now is None or before is None or before <= 0 or round(before, decimals) == 0:
        return None
    return (now / before - 1) * 100


def first_crossing(series, year, thresholds, below=False):
    now = series.get(year)
    earlier = [v for y, v in series.items() if y < year]
    if now is None or not earlier:
        return None
    if below:
        hit = [t for t in thresholds if now < t and min(earlier) >= t and round(now, 1) < t]
        return min(hit) if hit else None
    hit = [t for t in thresholds if now >= t and max(earlier) < t and round(max(earlier), 1) < t]
    return max(hit) if hit else None


def first_decline(series, year, run=5):
    """Population falls in `year` after `run` years of growth."""
    vals = [series.get(y) for y in range(year - run - 1, year + 1)]
    if any(v is None for v in vals):
        return False
    growing = all(vals[i + 1] > vals[i] for i in range(run))
    return growing and vals[-1] < vals[-2]


def money(v):
    a = abs(v)
    s = f"US${a / 1e9:,.2f} billion" if a >= 1e9 else f"US${a / 1e6:,.0f} million"
    return ("minus " if v < 0 else "") + s


def count(v, unit):
    if v >= 1e9:
        return f"{v / 1e9:,.2f} billion {unit}"
    if v >= 1e6:
        return f"{v / 1e6:,.1f} million {unit}"
    return f"{v:,.0f} {unit}"


def cap_events(events, cap):
    """Keep the `cap` most unusual events (highest score) of one country-family."""
    return sorted(events, key=lambda e: (-e["score"], e["year"]))[:cap]


def covered(family, iso2, year, existing):
    return any(f"{p}{iso2}-{year}" in existing for p in COVERED.get(family, ()))


def existing_ids(skip=("economy-",)):
    ids = set()
    for path in glob.glob(str(ROOT / "data/historical/v3/candidates/*.jsonl.gz")):
        if any(s in path for s in skip):
            continue
        ids |= {r["event_id"] for r in read_jsonl(path)}
    pool = ROOT / "data/historical/v3/pool.jsonl.gz"
    if pool.exists():
        # the pool also holds this adapter's own earlier output; only other datasets count as clashes
        ids |= {r["event_id"] for r in read_jsonl(pool) if not any(k.startswith("economy|") for k in r.get("dedup_keys", []))}
    return ids


def has_zero(text):
    """True if a fact prints a zero level or change (0.0%, 0.0 points, US$0 million)."""
    return bool(re.search(r"(?<![\d.,])-?0(?:\.0+)?(?:%| percentage| points| per| million| billion)", text))


# ---------------------------------------------------------------- builder
def pp(v):
    return f"{abs(v):.1f}"


def build_country(wdi, info, start, end, existing=frozenset(), high_income=False):
    iso2, name = info["iso2"], info["name"]
    the, pos = with_article(name), possessive(name)
    g = lambda ind, y: wdi.get(ind, iso2, y)  # noqa: E731
    series = lambda ind: {y: v for y in range(1990, 2026) if (v := g(ind, y)) is not None}  # noqa: E731
    have = lambda ind: ind in wdi.meta  # noqa: E731
    found = {}  # family -> [event]

    def add(family, year, etype, theme, ind, lead, head, ctx, score, imp=1, flags=()):
        if covered(family, iso2, year, existing):
            return
        ev = dict(year=year, type=etype, theme=theme, lead=(ind, lead), head=head,
                                                 ctx=list(ctx), score=score, imp=imp, flags=list(flags))
        bucket = found.setdefault(family, [])
        same = next((e for e in bucket if e["year"] == year), None)
        if same is None:
            bucket.append(ev)
            return
        # one record per family-country-year: the more unusual trigger leads, the other becomes context
        lead_ev, other = (ev, same) if score > same["score"] else (same, ev)
        lead_ev["ctx"] = [other["lead"]] + lead_ev["ctx"]
        lead_ev["flags"] += other["flags"]
        lead_ev["imp"] = max(lead_ev["imp"], other["imp"])
        bucket[bucket.index(same)] = lead_ev

    s = {ind: series(ind) for ind in EXTRA if have(ind)}
    typ = {ind: typical_move(v) for ind, v in s.items()}
    typ_rel = {ind: typical_move(s[ind], relative=True) for ind in (PROD, ARVL, ENERGY) if ind in s}
    for year in range(start, end + 1):
        # fdi-swing
        if FDI_GDP in s and FDI_USD in s:
            now, before = g(FDI_GDP, year), g(FDI_GDP, year - 1)
            usd, usd_b = g(FDI_USD, year), g(FDI_USD, year - 1)
            if None not in (now, before, usd, usd_b):
                move = now - before
                reversal = before > 0 and now <= -1 and abs(usd) >= 5e8
                if reversal or (unusual(move, typ[FDI_GDP], 5) and abs(usd - usd_b) >= 5e8):
                    kind = "negative" if reversal else ("up" if move > 0 else "down")
                    lead = (f"World Bank data show that net foreign direct investment inflows into {the} were "
                            f"equal to {now:.1f}% of GDP in {year}, against {before:.1f}% in {year - 1}.")
                    head = {"negative": f"Foreign investors pull money out of {the} on a net basis in {year}",
                            "up": f"Net FDI inflows into {the} jump to {now:.1f}% of GDP in {year}",
                            "down": f"Net FDI inflows into {the} drop to {now:.1f}% of GDP in {year}"}[kind]
                    ctx = [(FDI_USD, f"In US dollar terms, net inflows were {money(usd)} in {year}, compared "
                                     f"with {money(usd_b)} in {year - 1}.")]
                    if g(FDI_GDP, year - 2) is not None:
                        ctx.append((FDI_GDP, f"Inflows had been {g(FDI_GDP, year - 2):.1f}% of GDP in {year - 2}."))
                    flags = []
                    if abs(move) >= 20:
                        flags.append("very large FDI move: check for one-off transactions or series break")
                    c = pct(usd, usd_b)
                    if c is not None and abs(c) > 300:
                        flags.append("US$ inflows changed by more than 300%")
                    add("fdi-swing", year, f"fdi-swing-{kind}", "markets", FDI_GDP, lead, head, ctx,
                        abs(move) / (typ[FDI_GDP] or 1), 2 if abs(move) >= 10 or reversal else 1, flags)

        # government-debt
        if DEBT in s:
            now, before = g(DEBT, year), g(DEBT, year - 1)
            t = first_crossing(s[DEBT], year, (60, 90, 100))
            move = None if now is None or before is None else now - before
            rise = move is not None and move > 0 and unusual(move, typ[DEBT], 8) and move < 15
            if t or rise:
                lead = (f"World Bank data show that {pos} central government debt reached {now:.1f}% of GDP in "
                        f"{year}" + (f", the first year in the series at or above {t}%." if t else
                                     f", up {pp(move)} percentage points from {before:.1f}% in {year - 1}."))
                head = (f"{pos} government debt passes {t}% of GDP in {year}" if t else
                        f"{pos} government debt rises {pp(move)} points to {now:.1f}% of GDP in {year}")
                ctx = []
                if t and before is not None:
                    ctx.append((DEBT, f"Debt had been {before:.1f}% of GDP in {year - 1}."))
                if g(DEBT, year - 3) is not None:
                    ctx.append((DEBT, f"Three years earlier, in {year - 3}, debt stood at {g(DEBT, year - 3):.1f}% of GDP."))
                if g(FISC, year) is not None:
                    v = g(FISC, year)
                    ctx.append((FISC, f"The government cash balance was a {'surplus' if v > 0 else 'deficit'} of "
                                      f"{abs(v):.1f}% of GDP in {year}."))
                flags = ["debt change of 40 points or more: possible series break"] if move and abs(move) >= 40 else []
                add("government-debt", year, f"gov-debt-{'milestone' if t else 'rise'}", "economic-crisis", DEBT,
                    lead, head, ctx, (t or 0) / 20 + (move or 0) / (typ[DEBT] or 1), 2 if t == 100 else 1, flags)

        # fiscal-size-shift
        fired = {i for i in (REV, EXPN) if i in s and g(i, year) is not None and g(i, year - 1) is not None
                 and unusual(g(i, year) - g(i, year - 1), typ[i], 5)}
        for ind, label in ((REV, "revenue (excluding grants)"), (EXPN, "expense")):
            if ind not in s:
                continue
            now, before = g(ind, year), g(ind, year - 1)
            if now is None or before is None or not unusual(now - before, typ[ind], 5):
                continue
            move = now - before
            lead = (f"World Bank data show that {pos} government {label} was equal to {now:.1f}% of GDP in {year}, "
                    f"{'up' if move > 0 else 'down'} {pp(move)} percentage points from {before:.1f}% in {year - 1}.")
            word = "Revenue" if ind == REV else "Spending"
            head = f"{word} of {pos} government {'rises' if move > 0 else 'falls'} to {now:.1f}% of GDP in {year}"
            other = EXPN if ind == REV else REV
            ctx = []
            if g(ind, year - 2) is not None:
                ctx.append((ind, f"Government {label} had been {g(ind, year - 2):.1f}% of GDP in {year - 2}."))
            if g(other, year) is not None and other not in fired:  # a fired twin already states it in its lead
                ctx.append((other, f"Government {'expense' if other == EXPN else 'revenue (excluding grants)'} was "
                                   f"{g(other, year):.1f}% of GDP in {year}."))
            if g(FISC, year) is not None:
                v = g(FISC, year)
                ctx.append((FISC, f"The cash balance was a {'surplus' if v > 0 else 'deficit'} of {abs(v):.1f}% of GDP."))
            flags = ["fiscal ratio moved 15 points or more: possible series break"] if abs(move) >= 15 else []
            add("fiscal-size-shift", year, f"fiscal-{'revenue' if ind == REV else 'expense'}-{'up' if move > 0 else 'down'}",
                "economic-crisis" if (ind == EXPN) == (move > 0) else "markets", ind, lead, head, ctx,
                abs(move) / (typ[ind] or 1), 2 if abs(move) >= 10 else 1, flags)

        gdp = g(GDP, year)
        # productivity-shift
        if PROD in s:
            now, before = g(PROD, year), g(PROD, year - 1)
            c = pct(now, before, 0)
            if c is not None and (c <= -6 or c >= 8) and unusual(c, typ_rel.get(PROD), 6):
                lead = (f"World Bank data show that output per employed person in {the} "
                        f"{'rose' if c > 0 else 'fell'} {abs(c):.1f}% in {year}, to ${now:,.0f} "
                        f"(constant 2021 PPP dollars) from ${before:,.0f} in {year - 1}.")
                head = f"Labour productivity in {the} {'jumps' if c > 0 else 'drops'} {abs(c):.1f}% in {year}"
                ctx = []
                if g(PROD, year - 5) is not None and pct(now, g(PROD, year - 5), 0) is not None:
                    ctx.append((PROD, f"Five years earlier, in {year - 5}, output per worker was ${g(PROD, year - 5):,.0f}."))
                if g(UNEMP := "SL.UEM.TOTL.ZS", year) is not None:
                    ctx.append((UNEMP, f"Unemployment was {g(UNEMP, year):.1f}% of the labour force in {year}."))
                flags = ["productivity change of 20% or more: possible series break"] if abs(c) >= 20 else []
                add("productivity-shift", year, f"productivity-{'up' if c > 0 else 'down'}", "markets", PROD,
                    lead, head, ctx, abs(c) / (typ_rel.get(PROD) or 1), 1, flags)

        # per-capita-income
        if PCAP in s:
            v = g(PCAP, year)
            if v is not None and (v <= -5 or v >= 8) and unusual(v, typ[PCAP], 5, 2) and \
                    (gdp is None or -3 < gdp < 10):
                lead = (f"World Bank data show that {pos} real GDP per person "
                        f"{'grew' if v > 0 else 'fell'} {abs(v):.1f}% in {year}.")
                head = f"Income per person in {the} {'grows' if v > 0 else 'falls'} {abs(v):.1f}% in {year}"
                ctx = []
                for y in (year - 1, year + 1):
                    w = g(PCAP, y)
                    if w is not None:
                        ctx.append((PCAP, f"Real GDP per person {'grew' if w > 0 else 'fell'} {abs(w):.1f}% in {y}."))
                p, p0 = g(POP, year), g(POP, year - 1)
                pc = pct(p, p0, 0)
                if pc is not None and round(pc, 1) != 0:
                    ctx.append((POP, f"The population {'grew' if pc > 0 else 'shrank'} {abs(pc):.1f}% in {year}, "
                                     f"to {count(p, 'people')}."))
                add("per-capita-income", year, f"per-capita-{'boom' if v > 0 else 'fall'}",
                    "markets" if v > 0 else "economic-crisis", PCAP, lead, head, ctx,
                    abs(v) / (typ[PCAP] or 1), 1)

        # industry-shock
        for ind, lo, hi, label in ((MANF, -10, 20, "manufacturing"), (IND, -12, 25, "industrial")):
            v = g(ind, year) if ind in s else None
            if v is None or not (v <= lo or v >= hi) or not unusual(v, typ[ind], min(abs(lo), hi)):
                continue
            share = g(MANF_SH, year) or g(MANF_SH, year - 1)
            if ind == MANF and (share is None or share < 5):
                continue  # manufacturing under 5% of GDP: a swing is not economically significant
            noun = "Manufacturing output" if ind == MANF else "Industrial output (including construction and mining)"
            lead = (f"World Bank data show that {pos} {label} value added {'grew' if v > 0 else 'fell'} "
                    f"{abs(v):.1f}% in real terms in {year}.")
            head = f"{noun.split(' (')[0]} in {the} {'surges' if v > 0 else 'falls'} {abs(v):.1f}% in {year}"
            ctx = []
            if g(ind, year - 1) is not None:
                w = g(ind, year - 1)
                ctx.append((ind, f"It had {'grown' if w > 0 else 'fallen'} {abs(w):.1f}% in {year - 1}."))
            if g(MANF_SH, year) is not None:
                ctx.append((MANF_SH, f"Manufacturing accounted for {g(MANF_SH, year):.1f}% of GDP in {year}."))
            flags = ["output change of 50% or more: possible series break"] if abs(v) >= 50 else []
            add("industry-shock", year, f"{label[:5]}-{'surge' if v > 0 else 'fall'}",
                "markets" if v > 0 else "economic-crisis", ind, lead, head, ctx,
                abs(v) / (typ[ind] or 1), 2 if abs(v) >= 30 else 1, flags)
            break  # one industry trigger per year

        # tourism-arrivals
        if ARVL in s:
            now, before = g(ARVL, year), g(ARVL, year - 1)
            c = pct(now, before, 0)
            if c is not None and max(now, before) >= 5e5 and abs(c) >= 40 and unusual(c, typ_rel.get(ARVL), 40):
                lead = (f"World Bank data show that international tourist arrivals in {the} "
                        f"{'rose' if c > 0 else 'fell'} {abs(c):.0f}% in {year}, from {count(before, '')}".rstrip()
                        + f" in {year - 1} to {count(now, 'arrivals')}.")
                head = f"Foreign tourist arrivals in {the} {'rise' if c > 0 else 'fall'} {abs(c):.0f}% in {year}"
                ctx = [(ARVL, f"Arrivals had been {count(g(ARVL, year - 2), 'arrivals')} in {year - 2}.")] \
                    if g(ARVL, year - 2) else []
                if g(RCPT, year) is not None:
                    ctx.append((RCPT, f"International tourism receipts were {money(g(RCPT, year))} in {year}."))
                flags = ["arrivals changed by more than 300%"] if abs(c) > 300 else []
                add("tourism-arrivals", year, f"arrivals-{'up' if c > 0 else 'down'}", "markets", ARVL, lead, head,
                    ctx, abs(c) / (typ_rel.get(ARVL) or 1), 1, flags)

        # resource-rents
        if RENT in s:
            now, before = g(RENT, year), g(RENT, year - 1)
            if now is not None and before is not None and unusual(now - before, typ[RENT], 8):
                move = now - before
                lead = (f"World Bank data show that {pos} natural resource rents were equal to {now:.1f}% of GDP in "
                        f"{year}, against {before:.1f}% in {year - 1}, a change of {pp(move)} percentage points.")
                head = f"Natural resource rents in {the} {'rise' if move > 0 else 'fall'} to {now:.1f}% of GDP in {year}"
                ctx = []
                if g(OIL, year) is not None:
                    ctx.append((OIL, f"Oil rents alone were {g(OIL, year):.1f}% of GDP in {year}."))
                if g(RENT, year - 2) is not None:
                    ctx.append((RENT, f"Total rents had been {g(RENT, year - 2):.1f}% of GDP in {year - 2}."))
                flags = ["rents moved 25 points or more: check for series break"] if abs(move) >= 25 else []
                add("resource-rents", year, f"rents-{'up' if move > 0 else 'down'}", "commodities", RENT, lead, head,
                    ctx, abs(move) / (typ[RENT] or 1), 2 if abs(move) >= 15 else 1, flags)

        # energy-shift (only if licence-cleared)
        if ENERGY in s:
            now, before = g(ENERGY, year), g(ENERGY, year - 1)
            c = pct(now, before, 0)
            if c is not None and abs(c) >= 15 and unusual(c, typ_rel.get(ENERGY), 15):
                lead = (f"World Bank data show that energy use per person in {the} {'rose' if c > 0 else 'fell'} "
                        f"{abs(c):.1f}% in {year}, to {now:,.0f} kg of oil equivalent.")
                ctx = [(ENERGY, f"It had been {before:,.0f} kg of oil equivalent in {year - 1}.")]
                if RENEW in s and g(RENEW, year) is not None:
                    ctx.append((RENEW, f"Renewables supplied {g(RENEW, year):.1f}% of electricity output in {year}."))
                add("energy-shift", year, f"energy-{'up' if c > 0 else 'down'}", "commodities", ENERGY, lead,
                    f"Energy use per person in {the} {'rises' if c > 0 else 'falls'} {abs(c):.1f}% in {year}", ctx,
                    abs(c) / (typ_rel.get(ENERGY) or 1), 1)

        # demographic-milestone (one record per country-year; the first trigger leads, others become context)
        demo = []
        if POP in s and (g(POP, year - 1) or 0) >= 1e6 and first_decline(s[POP], year):
            c = pct(g(POP, year), g(POP, year - 1), 0)
            if c is not None and round(c, 1) != 0:
                demo.append((POP, f"World Bank data show that {pos} population fell {abs(c):.1f}% in {year}, to "
                                  f"{count(g(POP, year), 'people')}, after at least five years of growth.",
                             f"{pos} population falls in {year}", 3))
        if TFR in s and (t := first_crossing(s[TFR], year, (2.1,), below=True)):
            demo.append((TFR, f"World Bank data show that {pos} fertility rate fell to {g(TFR, year):.2f} births per "
                              f"woman in {year}, the first year in the series below the replacement level of 2.1.",
                         f"Fertility in {the} drops below replacement level in {year}", 2))
        if URB in s and first_crossing(s[URB], year, (50,)) and round(g(URB, year), 1) > 50.0 and \
                (g(URB, year - 1) is None or round(g(URB, year - 1), 1) < 50.0):  # a printed 50.0% is not a majority
            demo.append((URB, f"World Bank data show that {g(URB, year):.1f}% of {pos} population lived in urban "
                              f"areas in {year}, the first year the share reached 50%.",
                         f"Most people in {the} live in cities by {year}", 2))
        if WORK in s and (t := first_crossing(s[WORK], year, (65, 70))):
            demo.append((WORK, f"World Bank data show that people aged 15-64 made up {g(WORK, year):.1f}% of "
                               f"{pos} population in {year}, the first year the share reached {t}%.",
                         f"Working-age share of {pos} population reaches {t}% in {year}", 1))
        if demo:
            demo.sort(key=lambda d: -d[3])
            ind, lead, head, score = demo[0]
            ctx = [(i, txt) for i, txt, _, _ in demo[1:]]
            prev = {POP: (lambda: g(POP, year - 1) and f"The population had been {count(g(POP, year - 1), 'people')} in {year - 1}."),
                    TFR: (lambda: g(TFR, year - 1) and f"The rate had been {g(TFR, year - 1):.2f} in {year - 1}."),
                    URB: (lambda: g(URB, year - 1) and f"The urban share had been {g(URB, year - 1):.1f}% in {year - 1}."),
                    WORK: (lambda: g(WORK, year - 1) and f"The share had been {g(WORK, year - 1):.1f}% in {year - 1}.")}[ind]()
            # skip a prior-year level that prints the same as the current one (it would read as no change)
            if prev and not (ind == POP and count(g(POP, year - 1), 'people') == count(g(POP, year), 'people')):
                ctx.insert(0, (ind, prev))
            if WORK in s and ind != WORK and g(WORK, year) is not None:
                ctx.append((WORK, f"People aged 15-64 made up {g(WORK, year):.1f}% of the population in {year}."))
            add("demographic-milestone", year, f"demography-{ {POP: 'population-decline', TFR: 'low-fertility', URB: 'urban-majority', WORK: 'working-age'}[ind]}",
                "markets", ind, lead, head, ctx, score, 2 if ind == POP else 1)

    out = []
    for family, events in found.items():
        for c in sorted(cap_events(events, CAP_HIC if high_income else CAP), key=lambda e: e["year"]):
            rec = _record(wdi, info, family, c, high_income)
            if rec:
                out.append(rec)
    return out


def _record(wdi, info, family, c, high_income):
    iso2, name, year = info["iso2"], info["name"], c["year"]
    sources, sids = [], {}

    def cite(indicator):
        if indicator not in sids:
            sids[indicator] = f"S{len(sids) + 1}"
            sources.append(wdi.source(sids[indicator], indicator, iso2))
        return sids[indicator]

    ind, lead = c["lead"]
    if has_zero(lead):
        return None
    facts, seen = [fact("F1", lead, cite(ind))], {lead}
    for cind, text in c["ctx"]:
        if text in seen or has_zero(text) or len([f for f in facts if f["kind"] == "context"]) >= 3:
            continue
        seen.add(text)
        facts.append(fact(f"F{len(facts) + 1}", text, cite(cind), "context"))
    macro = wdi.macro_fact(f"F{len(facts) + 1}", "SX", iso2, name, year)
    if macro and not re.search(r"(?<![\d.])-?0\.0%", macro["text"]) and macro["text"] not in seen:
        macro["source"] = cite(GDP)
        facts.append(macro)
    if sum(f["kind"] == "context" for f in facts) < 2 or len(c["head"]) > 120:
        return None
    head = c["head"][0].upper() + c["head"][1:]
    imp = max(1, c["imp"] - (1 if high_income else 0))
    rec = record(event_id=f"wdi-{family}-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                 theme=c["theme"], event_type=c["type"], country=iso2, facts=facts, sources=sources,
                 headline=head, assets=[f"macro:{iso2}:gdp", f"macro:{iso2}:cpi"],
                 dedupe_terms=[name, family], confidence="high", importance=imp)
    rec["dedup_keys"] = [f"economy|{family}|{iso2}|{year}"]
    rec["related_keys"] = []
    if c["flags"]:
        rec["review_flags"] = sorted(set(c["flags"]))
    return rec


def income_levels():
    rows = json.loads((ROOT / "tools/globe-news/wb-countries.json").read_text())[1]
    return {r["iso2Code"]: r.get("incomeLevel", {}).get("id") for r in rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/economy-2000-2025.jsonl.gz")
    args = parser.parse_args()
    wdi = EconWDI()
    print("Licence check:")
    for ind, row in LICENCE.items():
        print(f"  {'keep   ' if row['ok'] else 'EXCLUDE'} {ind}: {row['reason']}")
    existing = existing_ids()
    income = income_levels()
    rows = []
    for iso2, info in sorted(countries().items()):
        if info["region"] and iso2 not in {"TW", "XM"} and income.get(iso2) not in {None, "NA"}:
            rows += build_country(wdi, info, args.start, args.end, existing, income.get(iso2) == "HIC")
    # South Sudan became independent in July 2011; earlier WDI values are back-cast estimates for a country
    # that did not yet exist, so events before 2011 are left out
    rows = [r for r in rows if not (r["event_id"].split("-")[-2] == "SS" and int(r["event_id"].split("-")[-1]) < 2011)]
    clash = [r["event_id"] for r in rows if r["event_id"] in existing]
    assert not clash, clash[:5]
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")
    print("by family:", dict(Counter(r["event_id"].split("-" + r["countries"][0] + "-")[0][4:] for r in rows).most_common()))
    print("by region:", dict(Counter(r["location"]["region"] for r in rows).most_common()))
    print("by year:", dict(sorted(Counter(r["date"][:4] for r in rows).items())))
    print("flagged:", sum("review_flags" in r for r in rows))
    print(f"excluded: {wdi.excluded or 'none'}; unavailable: {wdi.missing or 'none'}")


if __name__ == "__main__":
    main()
