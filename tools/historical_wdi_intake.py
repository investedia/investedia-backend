"""Screen pinned WDI inflation and dollar GDP snapshots for historical story leads."""
import argparse
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

START_YEAR = 2016
END_YEAR = 2020
TOPIC = re.compile(r"\b(?:inflation|consumer prices|gdp|gross domestic product|recession)\b", re.I)


def load_series(path, column):
    histories = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for record in csv.DictReader(file):
            year = int(record["Year"])
            if not START_YEAR <= year <= END_YEAR or not record[column]:
                continue
            code = record["Country Code"]
            series = histories.setdefault(code, {})
            value = Decimal(record[column])
            if not value.is_finite() or year in series:
                raise ValueError(f"Invalid or duplicate observation for {code} in {year}")
            series[year] = value
    return histories


def archive_rows(directory):
    unique = {}
    for page in directory.glob("page-*.json"):
        for row in json.loads(page.read_bytes()):
            unique[row["id"]] = row
    if not unique:
        raise ValueError("No archive IDs loaded")
    return unique.values()


def search(archive, countries, inflation, gdp):
    results = []
    for code, name in countries.items():
        cpi = inflation.get(code, {})
        output = gdp.get(code, {})
        if set(cpi) != set(range(START_YEAR, END_YEAR + 1)) or set(output) != set(cpi):
            results.append({"country_code": code, "country": name, "status": "incomplete_series"})
            continue
        mentions = re.compile(r"\b" + re.escape(name) + r"\b", re.I)
        matches = [row["id"] for row in archive
                   if str(START_YEAR) <= row.get("t", "")[:4] <= str(END_YEAR + 1)
                   and mentions.search(row.get("h", "")) and TOPIC.search(row.get("h", ""))]
        turning_years = [year for year in range(START_YEAR + 1, END_YEAR)
                         if (cpi[year] - cpi[year - 1]) * (cpi[year + 1] - cpi[year]) < 0]
        results.append({
            "country_code": code, "country": name, "status": "editorial_screen_required",
            "related_archive_ids": sorted(matches),
            "inflation_years_with_turning_points": turning_years,
            "inflation_annual_percent": {year: str(cpi[year]) for year in sorted(cpi)},
            "nominal_gdp_current_usd": {year: str(output[year]) for year in sorted(output)},
        })
    return sorted(results, key=lambda row: (
        row["status"] != "editorial_screen_required", len(row.get("related_archive_ids", [])), row["country_code"]
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inflation", "gdp", "archive", "countries", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    archive = list(archive_rows(args.archive))
    rows = search(archive, json.loads(args.countries.read_bytes()),
                  load_series(args.inflation, "Inflation"), load_series(args.gdp, "Value"))
    result = {
        "archive_ids_screened": len(archive),
        "sources": {
            "inflation": {"indicator": "FP.CPI.TOTL.ZG", "sha256": hashlib.sha256(args.inflation.read_bytes()).hexdigest()},
            "gdp": {"indicator": "NY.GDP.MKTP.CD", "sha256": hashlib.sha256(args.gdp.read_bytes()).hexdigest()},
        },
        "candidates": rows,
    }
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
