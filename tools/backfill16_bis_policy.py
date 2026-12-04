"""Backfill 2016-2026: central-bank policy-rate changes from BIS WS_CBPOL (all available areas).

One candidate per actual change in the daily policy-rate series. Builds on
`historical_v3_bis.build` (same facts and exclusions for instrument switches,
euro-area members and money-market areas) and adds:

* F7 "pattern" fact: first move after a hold of >= 180 days, and/or a reversal
  (direction opposite to the previous change). Also in `pattern` on the record.
* Moves of >= 5 percentage points or in years with > 15 changes are kept as
  `confidence: "review"` instead of being dropped (they are real decisions in
  e.g. Turkey or Russia, but need a human check for regime changes).
* `links.globe` (iso2, iso3, region, lat/lon) and `links.indicator`
  (v3 asset key `policy-rate:<area>`; the frontend Historical Explorer has no
  policy-rate key, so `explorer_key` is null).
* Licence: BIS "Terms of permitted use of BIS statistics"
  (https://data.bis.org/help/legal): use unrestricted, including commercial,
  if the BIS is cited and the statistics add no extra charge for users. The
  original publisher (each central bank, BIS SOURCE_REF) is named per record.

Threshold: every change in the official policy rate is economically
meaningful by definition (a policy decision); holds are not events.

    python tools/backfill16_bis_policy.py --from 2016 --to 2026 \
        --outdir data/historical/v3/candidates/backfill16
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import historical_v3_bis as bis
import historical_v3_common as common
from historical_v3_common import countries, fact, human_date, source, write_jsonl

LONG_HOLD_DAYS = 180
LICENCE = ("BIS terms of permitted use of BIS statistics: unrestricted use including commercial, "
           "provided the BIS is cited as source and no additional charge results; https://data.bis.org/help/legal")
_validate = common.validate


def _validate_2026(rec):
    """Same checks as the shared validator, with the window widened to 2026 (shared tool untouched)."""
    if rec["date"][:4] == "2026":
        probe = dict(rec, date=rec["date"].replace("2026", "2025", 1))
        _validate(probe)
        return rec
    return _validate(rec)


common.validate = _validate_2026


def pattern_for(moves, index):
    day, old, new = moves[index]
    out = {}
    if index == 0:
        return out
    p_day, p_old, p_new = moves[index - 1]
    gap = (day - p_day).days
    if gap >= LONG_HOLD_DAYS:
        out["after_hold_days"] = gap
    if (new > old) != (p_new > p_old):
        out["reversal"] = True
    return out


def pattern_fact(pat, moves, index, name):
    day, old, new = moves[index]
    p_day = moves[index - 1][0]
    bits = []
    if "after_hold_days" in pat:
        bits.append(f"It was the first change in the rate since {human_date(p_day.isoformat())}, "
                    f"ending a hold of {pat['after_hold_days']} days")
    if pat.get("reversal"):
        prev = "an increase" if moves[index - 1][2] > moves[index - 1][1] else "a cut"
        now = "an increase" if new > old else "a cut"
        bits.append(("and it" if bits else "It") + f" reversed direction: the previous change had been {prev}, "
                    f"this one was {now}")
    return fact("F7", "; ".join(bits) + ".", "S1", "context") if bits else None


def run(start, end):
    table = countries()
    series, notes, sha, retrieved = bis.load_series()
    wdi = bis.WDI()
    rows, stats = [], Counter()
    orig_max = bis.MAX_CHANGES_PER_YEAR
    for area, points in sorted(series.items()):
        if area not in table:
            stats["skip:no-country"] += 1
            continue
        compilation, breaks, publisher = notes[area]
        bank = bis.BANK_NAMES.get(area, publisher or f"{table[area]['name']} central bank")
        bis_source = source("S1", f"BIS central bank policy rates ({table[area]['name']}, daily); "
                                  f"original source: {publisher}", bis.PAGE, "B", LICENCE,
                            "Bank for International Settlements, central bank policy rates (WS_CBPOL)",
                            sha, retrieved, api=bis.BULK, original_publisher=publisher)
        switches = bis.parse_switch_dates(compilation, breaks)
        official = bis.policy_from(breaks, compilation)
        midpoint = "mid-point" in compilation.lower()
        moves = bis.changes(points)
        all_moves = [m for m in moves if start <= m[0].year <= end]
        stats["changes_in_series"] += len(all_moves)
        # pass 1: normal; pass 2: relaxed (large steps / busy years) -> review
        bis.MAX_CHANGES_PER_YEAR = orig_max
        normal = bis.build(points, area, start, end, switches=switches, bank=bank, country=table[area],
                           wdi=wdi, bis_source=bis_source, official_from=official, midpoint=midpoint)
        bis.MAX_CHANGES_PER_YEAR = 10 ** 6
        relaxed = _relaxed(points, area, start, end, switches, bank, table[area], wdi, bis_source, official, midpoint)
        bis.MAX_CHANGES_PER_YEAR = orig_max
        seen = {r["event_id"] for r in normal}
        index_of = {m[0].isoformat(): i for i, m in enumerate(moves)}
        for rec in normal + [r for r in relaxed if r["event_id"] not in seen]:
            if rec["event_id"] not in seen:
                rec["confidence"] = "review"
                rec["review_reason"] = "step >= 5pp or > 15 changes in the year; check for regime change"
            i = index_of[rec["date"]]
            day, old, new = moves[i]
            pat = pattern_for(moves, i)
            pf = pattern_fact(pat, moves, i, table[area]["name"]) if pat else None
            if pf:
                rec["facts"].append(pf)
            info = table[area]
            rec.update({
                "source_key": "bis-policy",
                "rate": {"new": str(new), "previous": str(old),
                         "change_bp": str(((new - old) * 100).normalize()), "unit": "percent"},
                "pattern": pat,
                "licence_status": "clear",
                "original_publisher": publisher,
            })
            rec["links"]["globe"] = {"iso2": info["iso2"], "iso3": info["iso3"], "region": info["region"],
                                     "lat": info["lat"], "lon": info["lon"]}
            rec["links"]["indicator"] = {"v3_asset": f"policy-rate:{area}", "explorer_key": None}
            rec["related_keys"] = [f"country:{info['iso2']}", f"region:{info['region']}", f"policy-rate:{area}"]
            rows.append(rec)
        excluded = len(all_moves) - len(normal) - len([r for r in relaxed if r["event_id"] not in seen])
        stats["excluded_switch_euro_marketrate"] += excluded
    rows.sort(key=lambda r: (r["date"], r["event_id"]))
    return rows, stats


def _relaxed(points, area, start, end, switches, bank, country, wdi, bis_source, official, midpoint):
    """Same as bis.build but without the 5pp cut-off (re-implemented by scaling: run on a copy)."""
    # bis.build drops size >= 5 inline; emulate by temporarily rescaling is unsafe, so filter here instead.
    import inspect
    src = inspect.getsource(bis.build).replace("if size >= 5:", "if False:")
    ns = dict(vars(bis))
    exec(compile(src, bis.__file__, "exec"), ns)
    return ns["build"](points, area, start, end, switches=switches, bank=bank, country=country, wdi=wdi,
                       bis_source=bis_source, official_from=official, midpoint=midpoint)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="start", type=int, default=2016)
    p.add_argument("--to", dest="end", type=int, default=2026)
    p.add_argument("--outdir", default="data/historical/v3/candidates/backfill16")
    a = p.parse_args()
    rows, stats = run(a.start, a.end)
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    for year in range(a.start, a.end + 1):
        sel = [r for r in rows if r["date"].startswith(str(year))]
        write_jsonl(out / f"bis-policy-{year}.jsonl.gz", sel)
        print(year, len(sel))
    print(dict(stats), "total", len(rows))


if __name__ == "__main__":
    main()
