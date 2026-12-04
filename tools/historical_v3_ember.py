"""Extract significant electricity demand and generation mix changes from Ember's global releases."""
from __future__ import annotations

import argparse
import calendar
import csv
import io
import math
import statistics
from collections import Counter, defaultdict

from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, write_jsonl
from historical_v3_queue import existing_event_ids

TERMS = "https://creativecommons.org/licenses/by/4.0/"
FUELS = {"Coal", "Gas", "Hydro", "Nuclear", "Other fossil", "Wind and solar"}
TOTAL = "Total generation"
DEMAND = "Demand"


def load(frequency):
    api = ("https://files.ember-energy.org/public-downloads/generation/outputs/"
           f"release_generation_{frequency}_global.csv")
    body, sha, retrieved = fetch(api)
    series = defaultdict(dict)
    periods = "Year" if frequency == "yearly" else "Date"
    reader = csv.DictReader(io.StringIO(body.removeprefix("\ufeff")))
    required = {periods, "ISO 3 code", "Area type", "Electricity source", "Generation (TWh)"}
    if required - set(reader.fieldnames or ()):
        raise ValueError(f"{frequency}: Ember release schema changed")
    for row in reader:
        if row["Area type"] != "Country or economy" or row["Electricity source"] not in FUELS | {TOTAL, DEMAND}:
            continue
        if not row["ISO 3 code"] or not row["Generation (TWh)"]:
            continue
        value = float(row["Generation (TWh)"])
        if not math.isfinite(value) or value < 0:
            continue
        period = row[periods][:7]
        values = series[(row["ISO 3 code"], row["Electricity source"])]
        if period in values and values[period] != value:
            raise ValueError(f"{frequency}: conflicting Ember values for {row['ISO 3 code']} / {period}")
        values[period] = value
    return series, (api, sha, retrieved)


def label(period):
    if len(period) == 4:
        return period
    year, month = period.split("-")
    return f"{calendar.month_name[int(month)]} {year}"


def build(info, series, frequency, provenance, existing=frozenset()):
    monthly = frequency == "monthly"
    api, sha, retrieved = provenance
    iso = info["iso2"]
    country = possessive(info["name"])
    total, demand = series.get(TOTAL, {}), series.get(DEMAND, {})
    candidates = defaultdict(list)

    def prior(period, years):
        return f"{int(period[:4]) - years:04d}{period[4:]}"

    def stage(family, period, metric, headline, facts, movement, flags=()):
        y = int(period[:4])
        month = int(period[5:7]) if monthly else 12
        date = f"{y}-{month:02d}-{calendar.monthrange(y, month)[1]:02d}"
        event_id = f"ember-{family}-{iso}-{period}"
        citation = source("S1", f"Ember, {frequency} electricity data",
                          f"https://ember-energy.org/data/{frequency}-electricity-data/",
                          "A", "CC BY 4.0", "Ember, Electricity Data", sha, retrieved,
                          api=api, terms=TERMS)
        if len(headline) > 120:
            return
        row = record(event_id=event_id, day=date, precision="month" if monthly else "year",
                     event_type=f"electricity-{family}-{frequency}", theme="infrastructure",
                     country=iso, headline=headline, facts=facts, sources=[citation],
                     dedupe_terms=[info["name"], metric])
        row["dedup_keys"] = [f"ember|{family}|{iso}|{period}"]
        if flags:
            row["review_flags"] = flags
        candidates[(family, y)].append((abs(movement), period, row))

    for period, current_total in sorted(total.items()):
        if not "2000" <= period[:4] <= "2025" or current_total <= 0:
            continue
        previous = prior(period, 1)
        comparison = prior(period, 2)
        previous_total = total.get(previous, 0)
        if previous_total <= 0:
            continue
        when, before = label(period), label(previous)
        if period in demand and demand.get(previous, 0) > 0 and comparison in demand:
            now, old = demand[period], demand[previous]
            growth = (now / old - 1) * 100
            past = [abs((demand[prior(period, lag)] / demand[prior(period, lag + 1)] - 1) * 100)
                    for lag in (1, 2, 3) if prior(period, lag) in demand
                    and demand.get(prior(period, lag + 1), 0) > 0]
            threshold = max(10, 2 * statistics.median(past)) if past else 10
            if abs(growth) >= threshold and abs(now - old) >= (0.10 if monthly else 0.3):
                verb = "rose" if growth > 0 else "fell"
                stage("demand", period, "electricity demand",
                      f"{country} electricity demand {'rises' if growth > 0 else 'falls'} in {when}",
                      [fact("F1", f"{country} electricity demand {verb} {abs(growth):.1f}% to {now:,.3f} TWh in {when}.", "S1"),
                       fact("F2", f"Electricity demand in {before} was {old:,.3f} TWh.", "S1", "context"),
                       fact("F3", f"Electricity demand in {label(comparison)} was {demand[comparison]:,.3f} TWh.", "S1", "context")],
                      growth, ["verify unusually large demand change"] if abs(growth) >= 50 else [])
        changes = []
        for fuel in sorted(FUELS):
            points = series.get(fuel, {})
            if period not in points or previous not in points:
                continue
            eia_fuels = {"Nuclear": ("nuclear",), "Wind and solar": ("wind", "solar", "nonhydro")}
            if not monthly and any(f"eia-{name}-generation-{iso}-{period}" in existing
                                   for name in eia_fuels.get(fuel, ())):
                continue
            now, old = points[period], points[previous]
            share, old_share = now / current_total * 100, old / previous_total * 100
            movement = share - old_share
            if 0 <= share <= 100 and 0 <= old_share <= 100 and abs(movement) >= (10 if monthly else 8) and abs(now - old) >= (0.15 if monthly else 0.4):
                changes.append((abs(movement), fuel, movement, now, old, share, old_share))
        if changes:
            _, fuel, movement, now, old, share, old_share = max(changes)
            word = fuel.lower()
            stage("mix", period, word,
                  f"{country} {word} share of electricity generation {'rises' if movement > 0 else 'falls'} in {when}",
                  [fact("F1", f"{fuel} supplied {share:.1f}% of {country} electricity generation in {when}, "
                        f"versus {old_share:.1f}% in {before}.", "S1"),
                   fact("F2", f"{fuel} generation was {now:,.3f} TWh in {when} and {old:,.3f} TWh in {before}.", "S1", "context"),
                   fact("F3", f"Total generation was {current_total:,.3f} TWh in {when} and "
                        f"{previous_total:,.3f} TWh in {before}.", "S1", "context")],
                  movement, ["verify unusually large change in generation mix"] if abs(movement) >= 30 else [])

    for _, events in sorted(candidates.items()):
        yield from (row for _, _, row in sorted(events, key=lambda x: (-x[0], x[1]))[:2])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/historical/v3/candidates/ember-2000-2025.jsonl.gz")
    args = parser.parse_args()
    existing = existing_event_ids(ROOT / "data/historical/v3")
    rows = []
    for frequency in ("yearly", "monthly"):
        data, provenance = load(frequency)
        for _, info in sorted(countries().items()):
            if info["region"] and info["iso2"] != "XM":
                series = {key: data.get((info["iso3"], key), {}) for key in FUELS | {TOTAL, DEMAND}}
                rows.extend(build(info, series, frequency, provenance, existing))
    write_jsonl(args.out, rows, deterministic=True)
    print(f"{len(rows)} candidates: {dict(Counter(r['event_type'] for r in rows))}")


if __name__ == "__main__":
    main()
