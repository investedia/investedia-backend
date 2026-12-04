"""National agricultural production shocks from official FAOSTAT observations."""
from __future__ import annotations

import argparse
import csv
import io
import math
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass

from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, write_jsonl
from historical_v3_economy import typical_move
from historical_v3_queue import existing_event_ids

BULK = "https://bulks-faostat.fao.org/production/Production_Crops_Livestock_E_All_Data_%28Normalized%29.zip"
PAGE = "https://www.fao.org/faostat/en/#data/QCL"
FORESTRY_BULK = "https://bulks-faostat.fao.org/production/Forestry_E_All_Data_%28Normalized%29.zip"
FORESTRY_PAGE = "https://www.fao.org/faostat/en/#data/FO"
TRADE_BULK = "https://bulks-faostat.fao.org/production/Trade_CropsLivestock_E_All_Data_%28Normalized%29.zip"
TRADE_PAGE = "https://www.fao.org/faostat/en/#data/TCL"
TERMS = "https://www.fao.org/contact-us/terms/db-terms-of-use/en"
# Material absolute changes are in metric tonnes and vary with the scale of the market.
PRODUCTS = {
    "15": ("wheat", 100_000), "27": ("rice", 100_000), "44": ("barley", 80_000),
    "56": ("maize", 100_000), "71": ("rye", 25_000), "75": ("oats", 40_000),
    "79": ("millet", 25_000), "83": ("sorghum", 30_000),
    "116": ("potatoes", 60_000), "122": ("sweet potatoes", 35_000), "125": ("cassava", 80_000),
    "137": ("yams", 40_000), "156": ("sugar cane", 200_000), "157": ("sugar beet", 120_000),
    "176": ("dry beans", 20_000), "191": ("chickpeas", 20_000), "201": ("lentils", 15_000),
    "236": ("soybeans", 70_000), "242": ("groundnuts in shell", 20_000),
    "249": ("coconuts in shell", 25_000), "254": ("oil palm fruit", 50_000), "267": ("sunflower seed", 40_000),
    "260": ("olives", 30_000), "270": ("rapeseed", 30_000), "289": ("sesame seed", 12_000),
    "328": ("seed cotton", 20_000), "388": ("tomatoes", 60_000), "403": ("dry onions and shallots", 50_000),
    "486": ("bananas", 40_000), "489": ("plantains and cooking bananas", 35_000), "490": ("oranges", 50_000),
    "515": ("apples", 50_000), "560": ("grapes", 45_000), "571": ("mangoes, guavas and mangosteens", 40_000),
    "572": ("avocados", 20_000), "574": ("pineapples", 35_000), "656": ("green coffee", 8_000),
    "661": ("cocoa beans", 8_000), "667": ("tea leaves", 8_000), "826": ("unmanufactured tobacco", 15_000),
    "836": ("natural rubber", 10_000), "867": ("fresh or chilled bone-in beef", 35_000),
    "882": ("raw cow milk", 100_000), "951": ("raw buffalo milk", 60_000),
    "977": ("fresh or chilled sheep meat", 15_000), "1035": ("fresh or chilled bone-in pork", 35_000),
    "1058": ("fresh or chilled chicken meat", 35_000), "1062": ("fresh hen eggs in shell", 25_000),
}
FORESTRY_PRODUCTS = {
    "1865": ("industrial roundwood", 100_000), "1872": ("sawnwood", 30_000),
    "1873": ("wood-based panels", 30_000), "1875": ("wood pulp", 25_000),
    "1876": ("paper and paperboard", 30_000), "1669": ("recovered paper", 20_000),
    "1630": ("wood charcoal", 8_000), "1693": ("wood pellets", 15_000),
}
CUBIC_METRES = {"1865", "1872", "1873"}
TRADE_ELEMENTS = {"Import quantity", "Export quantity"}


@dataclass(frozen=True)
class Dataset:
    bulk: str
    page: str
    title: str
    products: dict
    elements: frozenset
    cubic_metres: frozenset = frozenset()


DATASETS = {
    "production": Dataset(BULK, PAGE, "Crops and livestock products", PRODUCTS, frozenset({"Production"})),
    "forestry": Dataset(FORESTRY_BULK, FORESTRY_PAGE, "Forestry production and trade", FORESTRY_PRODUCTS,
                        frozenset(TRADE_ELEMENTS | {"Production"}), frozenset(CUBIC_METRES)),
    "trade": Dataset(TRADE_BULK, TRADE_PAGE, "Crops and livestock products trade", PRODUCTS,
                     frozenset(TRADE_ELEMENTS)),
}
ALIASES = {
    "Bahamas": "BS", "Bolivia (Plurinational State of)": "BO", "Brunei Darussalam": "BN",
    "Cabo Verde": "CV", "China; Hong Kong SAR": "HK", "China; Macao SAR": "MO", "China; mainland": "CN",
    "China; Taiwan Province of": "TW", "Congo": "CG", "Côte d'Ivoire": "CI", "Czechia": "CZ",
    "Democratic People's Republic of Korea": "KP", "Gambia": "GM", "Iran (Islamic Republic of)": "IR",
    "Lao People's Democratic Republic": "LA", "Micronesia (Federated States of)": "FM",
    "Netherlands (Kingdom of the)": "NL", "Palestine": "PS", "Republic of Korea": "KR",
    "Republic of Moldova": "MD", "Russian Federation": "RU", "Syrian Arab Republic": "SY",
    "Türkiye": "TR", "United Kingdom of Great Britain and Northern Ireland": "GB",
    "United Republic of Tanzania": "TZ", "United States of America": "US",
    "Venezuela (Bolivarian Republic of)": "VE", "Viet Nam": "VN",
}


def load(geographies, dataset):
    blob, sha, retrieved = fetch(dataset.bulk, binary=True)
    names = {info["name"]: iso for iso, info in geographies.items()}
    names.update(ALIASES)
    result = defaultdict(dict)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        filename, = [name for name in archive.namelist() if name.endswith("(Normalized).csv")]
        with archive.open(filename) as handle:
            reader = csv.DictReader(io.TextIOWrapper(handle, encoding="latin-1"))
            required = {"Area", "Item Code", "Element", "Year", "Unit", "Value", "Flag", "Note"}
            if required - set(reader.fieldnames or ()):
                raise ValueError("FAOSTAT production schema changed")
            for row in reader:
                code, element = row["Item Code"], row["Element"]
                unit = "m3" if code in dataset.cubic_metres else "t"
                if (code not in dataset.products or element not in dataset.elements or row["Unit"] != unit
                        or row["Flag"] != "A" or row["Note"] or not row["Value"]):
                    continue
                iso = names.get(row["Area"])
                if not iso or iso not in geographies or not geographies[iso]["region"]:
                    continue
                year, value = int(row["Year"]), float(row["Value"])
                if not 1990 <= year <= 2025 or value <= 0 or not math.isfinite(value):
                    continue
                points = result[(iso, code, element)]
                if year in points and points[year] != value:
                    raise ValueError(f"{iso}: conflicting FAOSTAT {row['Item Code']} observations for {year}")
                points[year] = value
    return result, sha, retrieved


def build(info, code, series, sha, retrieved, existing, *, mode="production", element="Production"):
    dataset = DATASETS[mode]
    product, floor = dataset.products[code]
    measure = {"Production": "production", "Import quantity": "import volume", "Export quantity": "export volume"}[element]
    unit = "cubic metres" if code in dataset.cubic_metres else "metric tonnes"
    iso = info["iso2"]
    country = possessive(info["name"])
    shown = []
    for year, value in sorted(series.items()):
        previous, earlier = series.get(year - 1), series.get(year - 2)
        if not 2000 <= year <= 2025 or previous is None or earlier is None:
            continue
        if (mode == "production" and code in {"15", "27", "44", "56", "71", "75", "79", "83"}
                and f"wdi-cereal-output-{iso}-{year}" in existing):
            continue
        if abs(value - previous) < floor:
            continue
        movement = (value / previous - 1) * 100
        typical = typical_move({y: v for y, v in series.items() if y < year}, relative=True) or 0
        if abs(movement) < max(22, 1.8 * typical):
            continue
        shown.append((abs(movement), year, value, previous, earlier, movement > 0))

    for movement, year, value, previous, earlier, rising in shown:
        headline = f"{country} {product} {measure} {'rises' if rising else 'falls'} in {year}"
        if len(headline) > 120:
            continue
        cite = source("S1", f"FAOSTAT, {dataset.title}", dataset.page, "A", "CC BY 4.0",
                      f"FAO. FAOSTAT: {dataset.title}. Accessed {retrieved}. Licence: CC BY 4.0.",
                      sha, retrieved, api=dataset.bulk, terms=TERMS)
        subject = f"{country} {product} {measure}"
        facts = [
            fact("F1", f"FAOSTAT reports that {subject} {'rose' if rising else 'fell'} "
                 f"{movement:.1f}% to {value:,.1f} {unit} in {year}.", "S1"),
            fact("F2", f"{subject} was {previous:,.1f} {unit} in {year - 1}.", "S1", "context"),
            fact("F3", f"{subject} was {earlier:,.1f} {unit} in {year - 2}.", "S1", "context"),
        ]
        family = f"{mode}-{measure.replace(' ', '-')}" if mode != "production" else mode
        identity = f"{code}|{iso}|{year}"
        event = record(event_id=f"faostat-{family}-{code}-{iso}-{year}", day=f"{year}-12-31", precision="year",
                       event_type=f"faostat-{family}-{code}", theme="commodities", country=iso,
                       headline=headline, facts=facts, sources=[cite], dedupe_terms=[info["name"], product, measure])
        event["dedup_keys"] = [f"faostat-{family}|{identity}"]
        if movement >= 100:
            event["review_flags"] = ["verify unusually large increase in reported volume"]
        yield event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out")
    parser.add_argument("--dataset", choices=DATASETS, default="production")
    args = parser.parse_args()
    geo = countries()
    series, sha, retrieved = load(geo, DATASETS[args.dataset])
    existing = existing_event_ids(ROOT / "data/historical/v3")
    rows = [r for (iso, code, element), years in sorted(series.items())
            for r in build(geo[iso], code, years, sha, retrieved, existing, mode=args.dataset, element=element)]
    name = "faostat" if args.dataset == "production" else f"faostat-{args.dataset}"
    write_jsonl(args.out or f"data/historical/v3/candidates/{name}-2000-2025.jsonl.gz", rows, deterministic=True)
    print(f"{len(rows)} candidates: {dict(Counter(r['location']['region'] for r in rows))}")


if __name__ == "__main__":
    main()
