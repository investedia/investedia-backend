"""BIS currency, consumer price and residential property events (2000–2025)."""
from __future__ import annotations

import argparse
import calendar
import csv
import io
import math
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass

from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, write_jsonl
from historical_v3_queue import existing_event_ids

TERMS = "https://www.bis.org/about/legal/permitted-use-statistics"
TOPIC_PAGES = {"LONG_CPI": "CPI", "SPP": "RPP"}


@dataclass(frozen=True)
class Dataset:
    topic: str
    family: str
    label: str
    filters: dict
    frequency: int
    threshold: float
    relative: bool
    theme: str
    area_field: str = "REF_AREA"
    comparison_months: int = 0
    level_unit: str = ""


DATASETS = (
    Dataset("XRU", "bilateral-fx", "currency units per US dollar", {"FREQ": "M", "COLLECTION": "E"},
            1, 5, True, "markets"),
    Dataset("EER", "effective-fx", "broad nominal effective exchange rate index",
            {"FREQ": "M", "EER_TYPE": "N", "EER_BASKET": "B"}, 1, 4, True, "markets"),
    Dataset("LONG_CPI", "consumer-prices", "year-on-year consumer price inflation",
            {"FREQ": "M", "UNIT_MEASURE": "771"}, 1, 2, False, "monetary-policy"),
    Dataset("SPP", "property-prices", "year-on-year nominal residential property price growth",
            {"FREQ": "Q", "UNIT_MEASURE": "771", "VALUE": "N"}, 3, 5, False, "markets"),
)

CREDIT_FILTERS = {"FREQ": "Q", "TC_LENDERS": "A", "VALUATION": "M", "UNIT_TYPE": "770", "TC_ADJUST": "A"}
CREDIT_DATASETS = (
    Dataset("TC", "household-credit", "household and nonprofit credit", {**CREDIT_FILTERS, "TC_BORROWERS": "H"},
            3, 8, False, "economic-crisis", "BORROWERS_CTY", 12, " of GDP"),
    Dataset("TC", "corporate-credit", "non-financial corporate credit", {**CREDIT_FILTERS, "TC_BORROWERS": "N"},
            3, 8, False, "economic-crisis", "BORROWERS_CTY", 12, " of GDP"),
    Dataset("DSR", "private-debt-service", "private non-financial sector debt service ratio",
            {"FREQ": "Q", "DSR_BORROWERS": "P", "UNIT_MEASURE": "367"},
            3, 2.5, False, "economic-crisis", "BORROWERS_CTY", 12, " of income"),
)


def period_number(period, frequency):
    year, slot = period.split("-")
    if frequency == 3:
        return int(year) * 12 + int(slot.removeprefix("Q")) * 3 - 1
    return int(year) * 12 + int(slot) - 1


def period_label(index, frequency):
    year, month = divmod(index, 12)
    return f"Q{month // 3 + 1} {year}" if frequency == 3 else f"{calendar.month_name[month + 1]} {year}"


def load(dataset, geographies):
    api = f"https://data.bis.org/static/bulk/WS_{dataset.topic}_csv_flat.zip"
    blob, sha, retrieved = fetch(api, binary=True)
    records = defaultdict(dict)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        name, = [name for name in archive.namelist() if name.endswith(".csv")]
        with archive.open(name) as handle:
            reader = csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig"))
            fields = {name.split(":")[0]: name for name in reader.fieldnames}
            required = {dataset.area_field, "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS", "OBS_CONF", *dataset.filters}
            if dataset.topic == "XRU":
                required.add("CURRENCY")
            if required - fields.keys():
                raise ValueError(f"{dataset.topic}: missing BIS columns {required - fields.keys()}")
            for row in reader:
                def code(field):
                    return row[fields[field]].partition(":")[0]
                if any(code(field) != value for field, value in dataset.filters.items()):
                    continue
                iso2 = code(dataset.area_field)
                if iso2 not in geographies or not geographies[iso2]["region"]:
                    continue
                if code("OBS_STATUS") != "A" or code("OBS_CONF") != "F":
                    continue
                currency = code("CURRENCY") if dataset.topic == "XRU" else ""
                if currency in {"USD", "EUR"} and iso2 != "XM":
                    continue
                value = float(row[fields["OBS_VALUE"]])
                if not math.isfinite(value) or (dataset.relative and value <= 0):
                    continue
                points = records[(iso2, currency)]
                index = period_number(row[fields["TIME_PERIOD"]], dataset.frequency)
                if index in points and points[index] != value:
                    raise ValueError(f"{dataset.topic}: conflicting observation at {iso2}/{currency}/{index}")
                points[index] = value
    if not records:
        raise ValueError(f"{dataset.topic}: no observations matched the series filters")
    return records, sha, retrieved, api


def build(dataset, info, currency, points, provenance, existing):
    iso2 = info["iso2"]
    country = possessive(info["name"])
    sha, retrieved, api = provenance
    step = dataset.frequency
    comparison = dataset.comparison_months or step
    label = f"{currency} per US dollar" if currency else dataset.label
    last = -100
    cooldown = max(3, step * 2, comparison)
    for index, value in sorted(points.items()):
        year, month = divmod(index, 12)
        previous, earlier = points.get(index - comparison), points.get(index - comparison - step)
        if not 2000 <= year <= 2025 or previous is None or earlier is None:
            continue
        if dataset.comparison_months and any(index - gap not in points for gap in range(step, comparison, step)):
            continue
        movement = (value / previous - 1) * 100 if dataset.relative else value - previous
        if abs(movement) < dataset.threshold or index - last < cooldown:
            continue
        day = f"{year}-{month + 1:02d}-{calendar.monthrange(year, month + 1)[1]:02d}"
        event_id = f"bis-{dataset.family}-{iso2}-{day[:7]}"
        if event_id in existing:
            continue
        if dataset.topic == "EER" and f"bis-bilateral-fx-{iso2}-{day[:7]}" in existing:
            continue
        direction = "rise" if movement > 0 else "fall"
        magnitude = f"{abs(movement):.2f}" + ("%" if dataset.relative else " percentage points")
        period = period_label(index, step)
        suffix = "" if dataset.relative else "%" + dataset.level_unit
        title = f"{country} {label}"
        if len(headline := f"{title} {'rises' if movement > 0 else 'falls'} in {period}") > 120:
            continue

        def level(x):
            return f"{x:,.6f}".rstrip("0").rstrip(".") + suffix

        facts = [
            fact("F1", f"BIS data show that {title} {'rose' if movement > 0 else 'fell'} by {magnitude} "
                 f"{'over the year ' if dataset.comparison_months else ''}to {level(value)} in {period}.", "S1"),
            fact("F2", f"{title} was {level(previous)} in {period_label(index - comparison, step)}.", "S1", "context"),
            fact("F3", f"{title} was {level(earlier)} in {period_label(index - comparison - step, step)}.", "S1", "context"),
        ]
        citation = source("S1", f"Bank for International Settlements, WS_{dataset.topic}",
                          f"https://data.bis.org/topics/{TOPIC_PAGES.get(dataset.topic, dataset.topic)}",
                          "B", "BIS terms of permitted use",
                          f"Bank for International Settlements, WS_{dataset.topic}", sha, retrieved,
                          api=api, terms=TERMS, reuse_conditions="No additional charge attributable to BIS statistics")
        row = record(event_id=event_id, day=day, precision="month", theme=dataset.theme,
                     event_type=f"{dataset.family}-{direction}", country=iso2, facts=facts,
                     sources=[citation], headline=headline, dedupe_terms=[info["name"], label])
        row["dedup_keys"] = [f"bis-more|{dataset.family}|{iso2}|{day[:7]}"]
        if abs(movement) >= (40 if dataset.relative else 20):
            row["review_flags"] = ["check unusually large movement for a source series break"]
        existing.add(event_id)
        last = index
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out")
    parser.add_argument("--credit", action="store_true", help="use quarterly credit and debt-service data")
    args = parser.parse_args()
    geographies = countries()
    existing = existing_event_ids(ROOT / "data/historical/v3")
    rows = []
    for dataset in CREDIT_DATASETS if args.credit else DATASETS:
        series, *provenance = load(dataset, geographies)
        for (iso2, currency), points in sorted(series.items()):
            rows.extend(build(dataset, geographies[iso2], currency, points, provenance, existing))
    name = "bis-credit" if args.credit else "bis-more"
    write_jsonl(args.out or f"data/historical/v3/candidates/{name}-2000-2025.jsonl.gz", rows, deterministic=True)
    print(f"{len(rows)} candidates: {dict(Counter(r['event_type'] for r in rows))}")


if __name__ == "__main__":
    main()
