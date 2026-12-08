"""BIS exchange-rate and consumer-price events (2000-2015), experiment 7.

Datasets (stats.bis.org/api/v1, SDMX CSV; BIS terms of permitted use):
* WS_XRU       US dollar exchange rates, monthly (events) and annual (context).
* WS_EER       effective exchange rates, nominal broad (events), real broad (context).
* WS_LONG_CPI  consumer prices, year-on-year % (unit 771) and index (unit 628).

Event rules (fixed thresholds; every rule also uses the series' own history):
* fx-depreciation   the currency loses >= 20% of its US dollar value over 12 months
                    (1 - rate[t-12] / rate[t]) and the move is >= 3x the median absolute
                    12-month change of the same series. One event per episode (contiguous
                    months above the threshold), dated at the episode's largest loss.
* fx-peg-break      >= 24 consecutive months with every value within 0.5% of the run's
                    median, then a month >= 2% away from that median that is still >= 2%
                    away, on the same side, three months later.
* fx-milestone      first month in the BIS series at or above a round level (1, 2 or 5 x 10^k
                    local units per US dollar), with >= 60 earlier months of data and a
                    12-month currency loss >= 10% at the time (moves, not slow drift).
* eer-move          nominal broad effective rate changes >= 15% over 12 months and >= 3x the
                    series' median absolute 12-month change; one event per episode.
* inflation-threshold  CPI inflation first above 10, 20, 50 or 100% after >= 36 months at or
                    below that level (or with >= 36 months of earlier data, never above it).
* inflation-high    an episode peak (highest within +/-6 months) of at least 5% that is the highest
                    inflation in >= 120 earlier months and >= 3 points above its level 12 months earlier.
* inflation-low     an episode trough at or below -1% (deflation) that is the lowest in >= 240 months.
* fx-milestone events dated before a country's latest redenomination go to the review file:
  BIS states earlier values in the later currency unit.

Data rules: changes use unrounded BIS values; missing observations are skipped, never zero.
A month-on-month ratio >= 10 or <= 0.1 in an exchange-rate series, or OBS_STATUS B, is a
series break or redenomination: the break goes to the review file with a reason and no move
window may span it. Any 12-month change >= 75% (local units per USD, EER index, or CPI
inflation >= 75%) goes to the review file for an editor. Euro area, euro-area member
EERs, regional aggregates, shared-union currencies (EUR, XOF, XAF, XCD), dollarised
series (USD) and the United States as the subject of dollar-rate moves are excluded.
Cap: one currency and one inflation event per country and year (two in all); extra
events of the same subject go to the near-duplicates file.

    HISTORICAL_V3_CACHE=/path/to/cache python tools/historical_v3_bisfx_xp7.py --pub pub.json
"""
from __future__ import annotations

import argparse
import calendar
import csv
import glob
import gzip
import io
import json
import re
import statistics
import subprocess
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal

from historical_v3_common import (MONTHS, ROOT, countries, fact, fetch, possessive, record, source,
                                  with_article, write_jsonl)

TERMS = "https://www.bis.org/about/legal/permitted-use-statistics"
API = "https://stats.bis.org/api/v1/data"
FIRST, LAST = 2000, 2015
OUT = "data/historical/v3/candidates/bisfx-xp7-2000-2015.jsonl.gz"
V3 = ROOT / "data/historical/v3"
EXCLUDED_AREAS = {"XM", "XW", "WA", "US"}
UNION_CURRENCIES = {"EUR", "XOF", "XAF", "XCD", "USD",
                    "LSL", "NAD", "SZL", "BTN"}  # 1:1 pegs to the rand / rupee: moves are the anchor's
# Latest redenomination (new currency unit) per country. BIS back-converts earlier values
# into the current unit, so a "round level" before this month never existed in practice.
REDENOMINATED = {"TR": "2005-01", "RO": "2005-07", "GH": "2007-07", "AZ": "2006-01", "MZ": "2006-07",
                 "TM": "2009-01", "SD": "2007-01", "ZM": "2013-01", "BY": "2016-07", "MR": "2018-01",
                 "ST": "2018-01", "VE": "2008-01", "SL": "2022-07", "AF": "2002-10", "TJ": "2000-10",
                 "MG": "2005-01", "SR": "2004-01", "ZW": "2006-08"}  # ZW: values from Aug 2008 are in a later unit (held as a break)
EURO_JOIN = {"AT": 1999, "BE": 1999, "DE": 1999, "ES": 1999, "FI": 1999, "FR": 1999, "IE": 1999, "IT": 1999,
             "LU": 1999, "NL": 1999, "PT": 1999, "GR": 2001, "SI": 2007, "CY": 2008, "MT": 2008, "SK": 2009,
             "EE": 2011, "LV": 2014, "LT": 2015}
PAGES = {"WS_XRU": "XRU", "WS_EER": "EER", "WS_LONG_CPI": "CPI"}
REVIEW_PCT = 75.0


# ------------------------------------------------------------------ helpers
def mi(period):
    y, m = period.split("-")
    return int(y) * 12 + int(m) - 1


def mlabel(i):
    return f"{MONTHS[i % 12]} {i // 12}"


def mday(i):
    y, m = i // 12, i % 12 + 1
    return f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"


def pct(x, places=0):
    """Round half up (not banker's rounding)."""
    q = Decimal(1) if places == 0 else Decimal(1).scaleb(-places)
    return str(Decimal(repr(abs(x))).quantize(q, rounding=ROUND_HALF_UP))


def rate(v):
    if v >= 100:
        return f"{v:,.2f}"
    if v >= 1:
        return f"{v:,.4f}"
    return f"{v:.6f}".rstrip("0")


def cap(s):
    return s[0].upper() + s[1:]


def citation(sid, flow, url, sha, retrieved, key):
    name = f"Bank for International Settlements, {flow}"
    return source(sid, name, f"https://data.bis.org/topics/{PAGES[flow]}", "B", "BIS terms of permitted use",
                  name, sha, retrieved, api=url, series_key=f"{flow}/{key}", terms=TERMS,
                  reuse_conditions="No additional charge attributable to BIS statistics")


def load(flow, key, window):
    url = f"{API}/{flow}/{key}?{window}&format=csv"
    text, sha, retrieved = fetch(url)
    return list(csv.DictReader(io.StringIO(text))), (url, sha, retrieved)


# ------------------------------------------------------------------ series
def xru_series(geo):
    rows, prov = load("WS_XRU", "M...", "endPeriod=2016-12")
    arows, aprov = load("WS_XRU", "A...", "endPeriod=2016")
    series, meta, breaks = defaultdict(dict), {}, defaultdict(dict)
    for r in rows:
        a = r["REF_AREA"]
        if a in EXCLUDED_AREAS or r["CURRENCY"] in UNION_CURRENCIES or a not in geo or not geo[a]["region"]:
            continue
        if r["OBS_VALUE"] in ("", "NaN") or r["OBS_STATUS"] == "M":
            continue  # missing, not zero
        i = mi(r["TIME_PERIOD"])
        series[a][i] = float(r["OBS_VALUE"])
        title = r["TITLE"].strip()
        meta[a] = {"currency": r["CURRENCY"], "collection": r["COLLECTION"],
                   "cname": title.split(" - ")[1] if " - " in title else r["CURRENCY"], "title": title,
                   "key": f"M.{a}.{r['CURRENCY']}.{r['COLLECTION']}"}
        if r["OBS_STATUS"] == "B":
            breaks[a][i] = "BIS marks a series break (OBS_STATUS B)"
    annual = defaultdict(dict)
    for r in arows:
        a = r["REF_AREA"]
        if a in meta and r["CURRENCY"] == meta[a]["currency"] and r["COLLECTION"] == meta[a]["collection"] \
                and r["OBS_VALUE"] not in ("", "NaN") and r["OBS_STATUS"] != "M":
            annual[a][int(r["TIME_PERIOD"])] = float(r["OBS_VALUE"])
    for a, pts in series.items():
        for i in sorted(pts):
            p = pts.get(i - 1)
            if p and (pts[i] / p >= 10 or pts[i] / p <= 0.1):
                why = ("possible redenomination: the rate fell to a tenth or less in one month"
                       if pts[i] / p <= 0.1 else "possible series break or official-rate regime change: "
                       "the rate rose tenfold or more in one month")
                breaks[a][i] = f"{why} ({rate(p)} in {mlabel(i - 1)} to {rate(pts[i])} in {mlabel(i)})"
    return series, meta, breaks, annual, prov, aprov


def eer_series(geo):
    rows, prov = load("WS_EER", "M.N+R.B.", "endPeriod=2016-12")
    s = {"N": defaultdict(dict), "R": defaultdict(dict)}
    for r in rows:
        a = r["REF_AREA"]
        if a in {"XM", "XW"} or a not in geo or not geo[a]["region"] or r["OBS_VALUE"] in ("", "NaN"):
            continue
        if r["OBS_STATUS"] == "M":
            continue
        s[r["EER_TYPE"]][a][mi(r["TIME_PERIOD"])] = float(r["OBS_VALUE"])
    return s, prov


def cpi_series(geo):
    rows, prov = load("WS_LONG_CPI", "M..", "endPeriod=2016-12")
    s = {"771": defaultdict(dict), "628": defaultdict(dict)}
    for r in rows:
        a = r["REF_AREA"]
        if a in {"XM", "XW"} or a not in geo or not geo[a]["region"] or r["OBS_VALUE"] in ("", "NaN"):
            continue
        if r["OBS_STATUS"] == "M":
            continue
        s[r["UNIT_MEASURE"]][a][mi(r["TIME_PERIOD"])] = float(r["OBS_VALUE"])
    return s, prov


def in_window(i):
    return FIRST <= i // 12 <= LAST


def spans_break(i, n, brk):
    return any(j in brk for j in range(i - n + 1, i + 1))


def yoy(pts, brk=()):
    return {i: v / pts[i - 12] - 1 for i, v in pts.items() if pts.get(i - 12) and not spans_break(i, 12, brk)}


def episodes(i_vals, test):
    """Contiguous runs of months where test(value) holds -> list of lists of months."""
    runs, cur = [], []
    for i in sorted(i_vals):
        if test(i_vals[i]) and (not cur or i == cur[-1] + 1):
            cur.append(i)
        elif test(i_vals[i]):
            runs.append(cur)
            cur = [i]
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


# ------------------------------------------------------------------ detectors
def fx_depreciation(pts, brk):
    ch = yoy(pts, brk)
    loss = {i: (1 - 1 / (1 + c)) * 100 for i, c in ch.items()}  # % of USD value lost
    hist = [abs(c) * 100 for c in ch.values()]
    if len(hist) < 36:
        return
    typical = statistics.median(hist)
    for run in episodes(loss, lambda v: v >= 20):
        peak = max(run, key=lambda i: loss[i])
        if not in_window(peak) or abs(ch[peak]) * 100 < 3 * typical:
            continue
        earlier = [j for j in loss if j < peak - 12 and loss[j] >= loss[peak]]
        yield peak, {"loss": loss[peak], "up": ch[peak] * 100, "typical": typical, "cur": pts[peak],
                     "prev": pts[peak - 12], "since": max(earlier) if earlier else None, "start": min(pts),
                     "score": abs(ch[peak]) * 100 / max(typical, 0.1)}


def fx_peg_break(pts, brk):
    ks = sorted(pts)
    i = 0
    while i < len(ks):
        j = i
        while j + 1 < len(ks) and ks[j + 1] == ks[j] + 1:
            seg = [pts[k] for k in ks[i:j + 2]]
            med = statistics.median(seg)
            if max(abs(v / med - 1) for v in seg) > 0.005:
                break
            j += 1
        run = ks[i:j + 1]
        if len(run) >= 24 and j + 1 < len(ks) and ks[j + 1] == ks[j] + 1:
            med = statistics.median(pts[k] for k in run)
            b = ks[j + 1]
            move = pts[b] / med - 1
            later = pts.get(b + 3)
            if (abs(move) >= 0.02 and later is not None and (later / med - 1) * move > 0
                    and abs(later / med - 1) >= 0.02 and in_window(b) and b not in brk and (b + 3) not in brk):
                yield b, {"move": move * 100, "later": later, "later_move": (later / med - 1) * 100,
                          "level": med, "lo": min(pts[k] for k in run), "hi": max(pts[k] for k in run),
                          "run": len(run), "run_start": run[0], "cur": pts[b], "prev": pts[run[-1]],
                          "score": 50 + abs(move) * 100}
        i = j + 1


def fx_milestone(pts, brk):
    ks = sorted(pts)
    ch = yoy(pts, brk)
    levels = [m * 10 ** k for k in range(-3, 12) for m in (1, 2, 5)]
    for n, i in enumerate(ks):
        if n < 60 or not in_window(i) or i in brk:
            continue
        before = max(pts[k] for k in ks[:n])
        crossed = [lv for lv in levels if before < lv <= pts[i]]
        c = ch.get(i)
        if not crossed or c is None or (1 - 1 / (1 + c)) * 100 < 10:
            continue
        yield i, {"level": max(crossed), "cur": pts[i], "before": before, "prev": pts.get(i - 1),
                  "loss": (1 - 1 / (1 + c)) * 100, "y12": pts[i - 12], "start": ks[0], "score": 10}


def eer_move(pts):
    ch = {i: c * 100 for i, c in yoy(pts).items()}
    if len(ch) < 36:
        return
    typical = statistics.median(abs(c) for c in ch.values())
    for run in episodes(ch, lambda v: abs(v) >= 15) or []:
        for sign in (1, -1):
            sub = [i for i in run if ch[i] * sign > 0]
            if not sub:
                continue
            peak = max(sub, key=lambda i: abs(ch[i]))
            if not in_window(peak) or abs(ch[peak]) < 3 * typical:
                continue
            yield peak, {"move": ch[peak], "cur": pts[peak], "prev": pts[peak - 12], "typical": typical,
                         "score": abs(ch[peak]) / max(typical, 0.1)}


def infl_events(pts):
    ks = sorted(pts)
    for n, i in enumerate(ks):
        if not in_window(i):
            continue
        v = pts[i]
        prior = [pts[k] for k in ks[:n]]
        # threshold crossing
        for lv in (100, 50, 20, 10):
            if v > lv and pts.get(i - 1) is not None and pts[i - 1] <= lv:
                calm = [pts.get(i - k) for k in range(1, 37)]
                if any(c is None or c > lv for c in calm):
                    continue
                above = [k for k in ks[:n] if pts[k] > lv]
                yield i, "threshold", {"level": lv, "v": v, "prev": pts[i - 1], "last": max(above) if above else None,
                                       "start": ks[0], "score": 1000 + lv}
                break
        window = [pts.get(k) for k in range(i - 6, i + 7) if pts.get(k) is not None]
        lookback = [pts.get(i - k) for k in range(1, 121)]
        if None in lookback:
            continue
        if v >= 5 and v == max(window) and v > max(lookback) and pts.get(i - 12) is not None and v - pts[i - 12] >= 3:
            higher = [k for k in ks[:n] if pts[k] >= v]
            yield i, "high", {"v": v, "y12": pts[i - 12], "since": max(higher) if higher else None,
                              "start": ks[0], "score": 500 + v}
        deep = [pts.get(i - k) for k in range(1, 241)]
        if v <= -1 and v == min(window) and None not in deep and v < min(deep) and pts.get(i - 12) is not None:
            lower = [k for k in ks[:n] if pts[k] <= v]
            yield i, "low", {"v": v, "y12": pts[i - 12], "since": max(lower) if lower else None,
                             "start": ks[0], "score": 400 - v}
        del prior


# ------------------------------------------------------------------ builders
def mk(event_id, i, event_type, iso2, facts, sources, headline, subject, family, score, terms):
    headline = cap(headline)
    rec = record(event_id=event_id, day=mday(i), precision="month", theme="economic-crisis",
                 event_type=event_type, country=iso2, facts=facts, sources=sources, headline=headline,
                 dedupe_terms=terms)
    rec["dedup_keys"] = [f"bisfx-xp7|{family}|{iso2}|{mday(i)[:7]}", f"fx-infl|{subject}|{iso2}|{mday(i)[:4]}"]
    rec["series_family"] = subject
    rec["subject"] = subject
    rec["_score"] = score
    return rec


def since_text(k, start):
    return f"since {mlabel(k)}" if k is not None else f"in the BIS series, which begins in {mlabel(start)}"


def build_fx(kind, info, meta, i, ev, src, asrc, annual):
    iso2, name = info["iso2"], info["name"]
    cn, P = meta["cname"], possessive(name)
    obs = "averaged" if meta["collection"] == "A" else "ended the month at"
    sources = [src]
    facts = []
    if kind == "fx-depreciation":
        facts.append(fact("F1", f"BIS data show that {P} currency, the {cn}, {obs} {rate(ev['cur'])} per US dollar in "
                          f"{mlabel(i)}, against {rate(ev['prev'])} in {mlabel(i - 12)}, a {pct(ev['up'], 1)}% "
                          f"rise in the number of {cn} units per dollar.", "S1"))
        facts.append(fact("F2", f"That means the {cn} lost {pct(ev['loss'], 1)}% of its US dollar value over the "
                          f"12 months to {mlabel(i)}, the largest 12-month loss "
                          f"{since_text(ev['since'], ev['start'])}.", "S1", "context"))
        facts.append(fact("F3", f"The median 12-month change in the BIS {cn} series is {pct(ev['typical'], 1)}%.",
                          "S1", "context"))
        headline = f"{P} currency loses {pct(ev['loss'])}% against the US dollar in year to {mlabel(i)}"
        et = "fx-depreciation"
    elif kind == "fx-peg-break":
        d = "weakened" if ev["move"] > 0 else "strengthened"
        facts.append(fact("F1", f"BIS data show that {P} currency, the {cn}, {obs} {rate(ev['cur'])} per US dollar in {mlabel(i)}, "
                          f"{pct(ev['move'], 1)}% {'above' if ev['move'] > 0 else 'below'} the {rate(ev['level'])} "
                          f"around which it had held, so the {cn} {d} against the dollar.", "S1"))
        facts.append(fact("F2", f"For {ev['run']} months from {mlabel(ev['run_start'])} to {mlabel(i - 1)}, the "
                          f"rate stayed between {rate(ev['lo'])} and {rate(ev['hi'])} per US dollar.", "S1",
                          "context"))
        facts.append(fact("F3", f"In {mlabel(i + 3)} the rate was {rate(ev['later'])} per US dollar.", "S1",
                          "context"))
        headline = f"{P} dollar exchange rate ends {ev['run']}-month flat run in {mlabel(i)}"
        et = "fx-peg-break-" + ("depreciation" if ev["move"] > 0 else "appreciation")
    else:
        lv = f"{ev['level']:,g}" if ev["level"] < 1e6 else f"{ev['level']:,.0f}"
        facts.append(fact("F1", f"BIS data show that {P} currency, the {cn}, {obs} {rate(ev['cur'])} per US dollar in "
                          f"{mlabel(i)}, the first month at or above {lv} per dollar in the BIS series, which "
                          f"begins in {mlabel(ev['start'])}.", "S1"))
        facts.append(fact("F2", f"The rate was {rate(ev['y12'])} per US dollar in {mlabel(i - 12)}, so the {cn} "
                          f"lost {pct(ev['loss'], 1)}% of its US dollar value over the year.", "S1", "context"))
        headline = f"{P} currency weakens past {lv} per US dollar for first time in {mlabel(i)}"
        et = "fx-milestone"
    y = i // 12
    if y in annual:
        sources.append(asrc)
        kindtxt = "annual average" if meta["collection"] == "A" else "end-of-year rate"
        facts.append(fact("F4", f"The BIS {kindtxt} for the {cn} was {rate(annual[y])} per US dollar in {y}"
                          + (f", against {rate(annual[y - 1])} in {y - 1}." if y - 1 in annual else "."),
                          "S2", "context"))
    return mk(f"bisfx-xp7-{kind}-{iso2}-{mday(i)[:7]}", i, et, iso2, facts, sources, headline, "currency",
              kind, ev["score"], [name, cn, "exchange rate", "US dollar"])


def build_eer(info, i, ev, src, real):
    iso2, name, P = info["iso2"], info["name"], possessive(info["name"])
    up = ev["move"] > 0
    facts = [fact("F1", f"BIS data show that {P} nominal broad effective exchange rate "
                  f"{'rose' if up else 'fell'} {pct(ev['move'], 1)}% over the 12 months to {mlabel(i)}, to "
                  f"{ev['cur']:.2f} from {ev['prev']:.2f} (index, 2020 = 100).", "S1"),
             fact("F2", f"The median 12-month change in the series is {pct(ev['typical'], 1)}%, so the move "
                  f"was about {ev['score']:.0f} times the usual size.", "S1", "context")]
    r, rp = real.get(i), real.get(i - 12)
    if r and rp:
        facts.append(fact("F3", f"The real broad effective exchange rate, which adjusts for relative consumer "
                          f"prices, was {r:.2f} in {mlabel(i)}, against {rp:.2f} a year earlier, a "
                          f"{'rise' if r > rp else 'fall'} of {pct((r / rp - 1) * 100, 1)}%.", "S1", "context"))
    headline = (f"{P} trade-weighted exchange rate {'rises' if up else 'falls'} {pct(ev['move'])}% in year to "
                f"{mlabel(i)}")
    return mk(f"bisfx-xp7-eer-move-{iso2}-{mday(i)[:7]}", i, "eer-" + ("rise" if up else "fall"), iso2, facts,
              [src], headline, "currency", "eer-move", ev["score"], [name, "effective exchange rate"])


def build_infl(info, i, kind, ev, src, index):
    iso2, name, P = info["iso2"], info["name"], possessive(info["name"])
    v = ev["v"]
    facts = []
    if kind == "threshold":
        lv = ev["level"]
        facts.append(fact("F1", f"BIS data show that {P} consumer price inflation was {pct(v, 1)}% year on year in "
                          f"{mlabel(i)}, above {lv}% after at least 36 months at or below that level.", "S1"))
        facts.append(fact("F2", f"Inflation was {pct(ev['prev'], 1)}% in {mlabel(i - 1)}.", "S1", "context"))
        facts.append(fact("F3", (f"It was last above {lv}% in {mlabel(ev['last'])}." if ev["last"] is not None else
                                 f"It was the first month above {lv}% in the BIS series, which begins in "
                                 f"{mlabel(ev['start'])}."), "S1", "context"))
        when = f"since {ev['last'] // 12}" if ev["last"] is not None else "in BIS series"
        headline = f"{P} inflation exceeds {lv}% in {mlabel(i)}, first time {when}"
        et = f"inflation-above-{lv}"
    elif kind == "high":
        facts.append(fact("F1", f"BIS data show that {P} consumer price inflation reached {pct(v, 1)}% year on year "
                          f"in {mlabel(i)}, the highest rate {since_text(ev['since'], ev['start'])}.", "S1"))
        facts.append(fact("F2", f"Inflation was {pct(ev['y12'], 1)}% in {mlabel(i - 12)}.", "S1", "context"))
        when = f"since {ev['since'] // 12}" if ev["since"] is not None else "in BIS series"
        headline = f"{P} inflation reaches {pct(v, 1)}% in {mlabel(i)}, highest {when}"
        et = "inflation-multi-year-high"
    else:
        facts.append(fact("F1", f"BIS data show that {P} consumer prices fell {pct(v, 1)}% year on year in "
                          f"{mlabel(i)}, the lowest inflation rate {since_text(ev['since'], ev['start'])}.", "S1"))
        facts.append(fact("F2", f"Inflation was {pct(ev['y12'], 1)}% in {mlabel(i - 12)}"
                          if ev["y12"] >= 0 else f"Consumer prices were {pct(ev['y12'], 1)}% lower year on year "
                          f"in {mlabel(i - 12)}", "S1", "context"))
        facts[-1]["text"] += "."
        when = f"since {ev['since'] // 12}" if ev["since"] is not None else "in BIS series"
        headline = f"{P} consumer prices fall {pct(v, 1)}% in {mlabel(i)}, lowest inflation {when}"
        et = "inflation-multi-year-low"
    ix, ixp = index.get(i), index.get(i - 12)
    if ix and ixp:
        facts.append(fact("F4", f"The BIS consumer price index for {name} was {ix:,.2f} in {mlabel(i)}, against "
                          f"{ixp:,.2f} a year earlier.", "S1", "context"))
    return mk(f"bisfx-xp7-inflation-{kind}-{iso2}-{mday(i)[:7]}", i, et, iso2, facts, [src], headline, "inflation",
              f"inflation-{kind}", ev["score"], [name, "inflation", "consumer prices"])


# ------------------------------------------------------------------ existing records
FX_RE = re.compile(r"fx|currency|exchange|devalu|depreci|peg|redenom")
INFL_RE = re.compile(r"inflation|consumer-prices|cpi|deflation")


def subjects_of(et):
    et = et or ""
    out = set()
    if FX_RE.search(et):
        out.add("currency")
    if INFL_RE.search(et):
        out.add("inflation")
    return out


def existing_index(pub_path):
    ids, keys, cys, recs = set(), set(), defaultdict(set), []
    files = []
    for pat in ("candidates/**/*.jsonl.gz", "packets/**/*.jsonl.gz", "holds/**/*.jsonl.gz",
                "backfill16/holds/**/*.jsonl.gz", "articles/**/*.jsonl.gz"):
        files += [f for f in glob.glob(str(V3 / pat), recursive=True) if "bisfx-xp7" not in f]
    for f in sorted(set(files)):
        with gzip.open(f, "rt") as h:
            recs += [(f, json.loads(x)) for x in h if x.strip()]
    names = subprocess.run(["git", "ls-tree", "-r", "--name-only", "origin/codex-exp", "data/historical/v3"],
                           capture_output=True, text=True, cwd=ROOT).stdout.split()
    for n in names:
        if n.endswith(".jsonl.gz") and ("candidates/" in n or "holds/" in n or "packets/" in n):
            blob = subprocess.run(["git", "show", f"origin/codex-exp:{n}"], capture_output=True, cwd=ROOT).stdout
            recs += [("codex-exp:" + n, json.loads(x)) for x in gzip.decompress(blob).decode().splitlines()
                     if x.strip()]
    pub = json.loads(open(pub_path).read())["articles"]
    recs += [("pub", a) for a in pub]
    for f, r in recs:
        if not isinstance(r, dict):
            continue
        ids.add(r.get("event_id") or r.get("draft_id"))
        if f == "pub":
            ids.add(r.get("draft_id"))
        keys.update(r.get("dedup_keys") or [])
        for s in subjects_of(r.get("event_type")):
            for c in r.get("countries") or []:
                cys[(c, str(r.get("date", ""))[:4], s)].add(r.get("event_id") or r.get("draft_id"))
    ids.discard(None)
    art = Counter(c for a in pub for c in a.get("countries") or [])
    return ids, keys, cys, art


# ------------------------------------------------------------------ main
def review_row(base, reason, **extra):
    return {"review_reason": reason, **base, **extra}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pub", required=True, help="published library export (key 'articles')")
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--stats", default=None)
    args = ap.parse_args()
    geo = countries()
    ids, keys, cys, art = existing_index(args.pub)
    stats = Counter()
    rows, review = [], []

    series, meta, breaks, annual, prov, aprov = xru_series(geo)
    for a, brk in breaks.items():
        for i, why in sorted(brk.items()):
            if FIRST <= i // 12 <= LAST:
                review.append(review_row({"country": a, "name": geo[a]["name"], "date": mday(i), "flow": "WS_XRU",
                                          "series_key": meta[a]["key"], "value": series[a].get(i),
                                          "previous": series[a].get(i - 1)}, "series break: " + why,
                                         kind="series-break"))
    for a in sorted(series):
        pts, brk = series[a], breaks[a]
        src = citation("S1", "WS_XRU", f"{API}/WS_XRU/{meta[a]['key']}?endPeriod=2016-12&format=csv",
                       prov[1], prov[2], meta[a]["key"])
        akey = "A" + meta[a]["key"][1:]
        asrc = citation("S2", "WS_XRU", f"{API}/WS_XRU/{akey}?endPeriod=2016&format=csv", aprov[1], aprov[2], akey)
        for kind, finder in (("fx-depreciation", fx_depreciation), ("fx-peg-break", fx_peg_break),
                             ("fx-milestone", fx_milestone)):
            for i, ev in finder(pts, brk):
                rec = build_fx(kind, geo[a], meta[a], i, ev, src, asrc, annual[a])
                red = REDENOMINATED.get(a)
                if red and mday(i)[:7] < red:
                    if kind == "fx-milestone":
                        rec.pop("_score")
                        review.append(review_row(rec, f"round level stated in the {meta[a]['cname']} unit introduced "
                                                 f"in {red}; BIS back-converts earlier values, so the level did not "
                                                 f"exist at the time", kind="redenomination"))
                        continue
                    rec["facts"][0]["text"] += (f" BIS states the series in the current {meta[a]['cname']} unit, "
                                                f"introduced in {mlabel(mi(red))}, including earlier values.")
                big = ev.get("up", ev.get("move", 0))
                if kind == "fx-milestone":
                    big = (ev["cur"] / ev["y12"] - 1) * 100
                if abs(big) >= REVIEW_PCT:
                    rec.pop("_score")
                    review.append(review_row(rec, f"one-year change of {pct(big, 1)}% in local units per US dollar "
                                             f"(>= 75%): possible source break, editor to confirm", kind="large-move"))
                    continue
                rows.append(rec)

    eer, eprov = eer_series(geo)
    for a in sorted(eer["N"]):
        if a in EURO_JOIN or a == "US":
            continue  # US: the dollar is excluded as a subject  # euro-area members: moves are the euro's
        key = f"M.N.B.{a}"
        src = citation("S1", "WS_EER", f"{API}/WS_EER/M.N+R.B.{a}?endPeriod=2016-12&format=csv", eprov[1],
                       eprov[2], f"M.N+R.B.{a}")
        for i, ev in eer_move(eer["N"][a]):
            rec = build_eer(geo[a], i, ev, src, eer["R"].get(a, {}))
            if abs(ev["move"]) >= REVIEW_PCT:
                rec.pop("_score")
                review.append(review_row(rec, "one-year change >= 75%: possible source break", kind="large-move"))
                continue
            rows.append(rec)
        del key

    cpi, cprov = cpi_series(geo)
    for a in sorted(cpi["771"]):
        src = citation("S1", "WS_LONG_CPI", f"{API}/WS_LONG_CPI/M.{a}.771+628?endPeriod=2016-12&format=csv",
                       cprov[1], cprov[2], f"M.{a}.771+628")
        for i, kind, ev in infl_events(cpi["771"][a]):
            rec = build_infl(geo[a], i, kind, ev, src, cpi["628"].get(a, {}))
            if ev["v"] >= REVIEW_PCT or abs(ev["v"] - (ev.get("y12") or ev.get("prev") or 0)) >= REVIEW_PCT:
                rec.pop("_score")
                review.append(review_row(rec, "inflation or one-year change >= 75%: editor to confirm",
                                         kind="large-move"))
                continue
            rows.append(rec)

    # dedupe, near-duplicates and the per-country-year cap (one per subject)
    rows.sort(key=lambda r: (art[r["countries"][0]], -r["_score"], r["event_id"]))
    out, near, seen = [], [], set()
    for rec in rows:
        rec.pop("_score")
        c, y, s = rec["countries"][0], rec["date"][:4], rec["subject"]
        if rec["event_id"] in ids or set(rec["dedup_keys"][:1]) & keys:
            stats["exact-duplicate"] += 1
            continue
        if (c, y, s) in seen:
            rec["near_duplicate_reason"] = f"cap: another bisfx-xp7 {s} record for this country and year"
            near.append(rec)
            continue
        seen.add((c, y, s))
        clash = sorted(cys.get((c, y, s), ()))
        if clash:
            rec["near_duplicate_reason"] = (f"existing {s} record for same country and year: "
                                            + ", ".join(clash[:5]) + (" ..." if len(clash) > 5 else ""))
            near.append(rec)
            continue
        out.append(rec)
    for lst in (out, near):
        lst.sort(key=lambda r: (r["date"], r["event_id"]))
        for r in lst:
            if len(r["facts"]) < 2:
                raise ValueError(r["event_id"])
    # one large-move review row per country, year and subject; the rest are listed on it
    kept, by = [], {}
    for r in review:
        if r["kind"] != "large-move":
            kept.append(r)
            continue
        k = (r["countries"][0], r["date"][:4], r["subject"])
        if k in by:
            by[k].setdefault("same_country_year_also", []).append(r["event_id"])
        else:
            by[k] = r
            kept.append(r)
    review = kept
    review.sort(key=lambda r: (r.get("date", ""), r.get("event_id", r.get("country", ""))))
    base = ROOT / args.out
    write_jsonl(base, out)
    write_jsonl(str(base).replace(".jsonl.gz", "-near-duplicates.jsonl.gz"), near)
    write_jsonl(str(base).replace(".jsonl.gz", "-review.jsonl.gz"), review)
    summary = {"candidates": len(out), "near_duplicates": len(near), "review": len(review), **stats,
               "by_type": Counter(r["event_type"] for r in out),
               "by_year": dict(sorted(Counter(r["date"][:4] for r in out).items())),
               "by_country": dict(Counter(r["countries"][0] for r in out).most_common()),
               "articles_per_country": {c: art[c] for c in sorted({r["countries"][0] for r in out})}}
    if args.stats:
        open(args.stats, "w").write(json.dumps(summary, indent=1, default=dict))
    print(json.dumps({k: summary[k] for k in ("candidates", "near_duplicates", "review", "by_type", "by_year")},
                     indent=1, default=dict))


if __name__ == "__main__":
    main()
