"""Commodity price episodes from the World Bank Pink Sheet (monthly, nominal USD).

An episode is a month in which a benchmark (a) moved by an unusually large
amount from the previous month, or (b) reached its highest or lowest monthly
average in at least five years. Facts are computed only from the monthly
series. Dates have month precision: the article says "monthly average", never
a day.

    python tools/historical_v3_commodities.py --from 2000 --to 2015
"""
from __future__ import annotations

import argparse
import io
import statistics

from historical_v3_common import MONTHS, fact, fetch, record, source, write_jsonl

PINK = ("https://thedocs.worldbank.org/en/doc/5d903e848db1d1b83e0ec8f744e55570-0350012021/"
        "related/CMO-Historical-Data-Monthly.xlsx")
PAGE = "https://www.worldbank.org/en/research/commodity-markets"
# column header -> (display name, unit phrase, ISO2 of benchmark market, place, asset id, first usable month)
SERIES = {
    "Crude oil, Brent": ("Brent crude oil", "a barrel", "GB", "London", "commodity:brent", None),
    "Crude oil, WTI": ("West Texas Intermediate crude oil", "a barrel", "US", "Cushing, Oklahoma", "commodity:wti", None),
    "Crude oil, Dubai": ("Dubai crude oil", "a barrel", "AE", "Dubai", "commodity:dubai-crude", None),
    "Natural gas, US": ("US natural gas (Henry Hub)", "per million British thermal units", "US", "Erath, Louisiana", "commodity:henry-hub", None),
    "Natural gas, Europe": ("European natural gas", "per million British thermal units", "NL", "Amsterdam", "commodity:eu-gas", None),
    "Liquefied natural gas, Japan": ("Japanese liquefied natural gas imports", "per million British thermal units", "JP", "Tokyo", "commodity:jp-lng", None),
    "Coal, Australian": ("Australian thermal coal", "a tonne", "AU", "Newcastle", "commodity:aus-coal", None),
    "Tea, Colombo": ("tea at the Colombo auction", "a kilogram", "LK", "Colombo", "commodity:tea-colombo", None),
    "Tea, Kolkata": ("tea at the Kolkata auction", "a kilogram", "IN", "Kolkata", "commodity:tea-kolkata", None),
    "Coconut oil": ("coconut oil", "a tonne", "PH", "Manila", "commodity:coconut-oil", None),
    "Soybean oil": ("soybean oil", "a tonne", "NL", "Rotterdam", "commodity:soybean-oil", None),
    "Soybean meal": ("soybean meal", "a tonne", "NL", "Rotterdam", "commodity:soybean-meal", None),
    "Rapeseed oil": ("rapeseed oil", "a tonne", "NL", "Rotterdam", "commodity:rapeseed-oil", None),
    "Sunflower oil": ("sunflower oil", "a tonne", "NL", "Rotterdam", "commodity:sunflower-oil", None),
    "Fish meal": ("fish meal (German, 64% protein)", "a tonne", "DE", "Hamburg", "commodity:fish-meal", None),
    "Sorghum": ("US sorghum", "a tonne", "US", "New Orleans", "commodity:sorghum", None),
    "Rice, Viet Namese 5%": ("Vietnamese 5% broken rice", "a tonne", "VN", "Ho Chi Minh City", "commodity:rice-vn", None),
    "Wheat, US SRW": ("US soft red winter wheat", "a tonne", "US", "Chicago", "commodity:wheat-srw", None),
    "Banana, Europe": ("bananas imported into Europe", "a kilogram", "DE", "Hamburg", "commodity:banana-eu", None),
    "Banana, US": ("bananas imported into the United States", "a kilogram", "US", "Miami", "commodity:banana-us", None),
    "Orange": ("oranges", "a kilogram", "FR", "Paris", "commodity:orange", None),
    "Shrimps, Mexican": ("Gulf of Mexico brown shrimp (US wholesale)", "a kilogram", "US", "Houston", "commodity:shrimp", "2004-01"),
    "Sugar, EU": ("sugar (EU import price)", "a kilogram", "BE", "Brussels", "commodity:sugar-eu", None),
    "Sugar, US": ("sugar (US import price)", "a kilogram", "US", "New York", "commodity:sugar-us", None),
    "Tobacco, US import u.v.": ("tobacco (US import unit value)", "a tonne", "US", "Washington", "commodity:tobacco", None),
    "Logs, Cameroon": ("Cameroon sapele logs", "a cubic metre", "CM", "Douala", "commodity:logs-cm", None),
    "Logs, Malaysian": ("Malaysian meranti logs", "a cubic metre", "MY", "Kuala Lumpur", "commodity:logs-my", None),
    "Sawnwood, Cameroon": ("Cameroon sapele sawnwood", "a cubic metre", "CM", "Douala", "commodity:sawnwood-cm", None),
    "Sawnwood, Malaysian": ("Malaysian dark red meranti sawnwood", "a cubic metre", "MY", "Kuala Lumpur", "commodity:sawnwood-my", None),
    "Phosphate rock": ("phosphate rock", "a tonne", "MA", "Casablanca", "commodity:phosphate", None),
    "DAP": ("diammonium phosphate (DAP) fertiliser", "a tonne", "US", "New Orleans", "commodity:dap", None),
    "TSP": ("triple superphosphate (TSP) fertiliser", "a tonne", "US", "New Orleans", "commodity:tsp", None),
    "Lead": ("lead", "a tonne", "GB", "London", "commodity:lead", None),
    "Tin": ("tin", "a tonne", "GB", "London", "commodity:tin", None),
    "Gold": ("gold", "a troy ounce", "GB", "London", "commodity:gold", None),
    "Silver": ("silver", "a troy ounce", "GB", "London", "commodity:silver", None),
    "Platinum": ("platinum", "a troy ounce", "GB", "London", "commodity:platinum", None),
    "Copper": ("copper", "a tonne", "GB", "London", "commodity:copper", None),
    "Aluminum": ("aluminium", "a tonne", "GB", "London", "commodity:aluminium", None),
    "Nickel": ("nickel", "a tonne", "GB", "London", "commodity:nickel", None),
    "Zinc": ("zinc", "a tonne", "GB", "London", "commodity:zinc", None),
    "Iron ore, cfr spot": ("iron ore (62% Fe, delivered to China)", "a dry tonne", "CN", "Qingdao", "commodity:iron-ore", "2009-01"),
    "Wheat, US HRW": ("US hard red winter wheat", "a tonne", "US", "Kansas City", "commodity:wheat", None),
    "Maize": ("US maize (corn)", "a tonne", "US", "New Orleans", "commodity:corn", None),
    "Rice, Thai 5% ": ("Thai 5% broken white rice", "a tonne", "TH", "Bangkok", "commodity:rice", None),
    "Soybeans": ("soybeans", "a tonne", "US", "Chicago", "commodity:soybeans", None),
    "Sugar, world": ("raw sugar (world)", "a kilogram", "US", "New York", "commodity:sugar", None),
    "Coffee, Arabica": ("Arabica coffee", "a kilogram", "US", "New York", "commodity:coffee", None),
    "Coffee, Robusta": ("Robusta coffee", "a kilogram", "VN", "Ho Chi Minh City", "commodity:robusta", None),
    "Cocoa": ("cocoa", "a kilogram", "CI", "Abidjan", "commodity:cocoa", None),
    "Cotton, A Index": ("cotton (A Index)", "a kilogram", "US", "Memphis", "commodity:cotton", None),
    "Rubber, RSS3": ("natural rubber (RSS3)", "a kilogram", "SG", "Singapore", "commodity:rubber", None),
    "Urea ": ("urea fertiliser", "a tonne", "UA", "Odesa", "commodity:urea", None),
    "Tea, Mombasa": ("tea at the Mombasa auction", "a kilogram", "KE", "Mombasa", "commodity:tea", None),
}
LOOKBACK_YEARS = 5
# Months in which the World Bank changed a series' specification: a move there may be a definition change.
SPEC_BREAKS = {
    "Coconut oil": {"2021-01", "2024-11"}, "Soybean oil": {"2021-01"}, "Fish meal": {"2021-01"},
    "Sunflower oil": {"2011-02", "2020-09", "2024-11"}, "Palm oil": {"2001-12", "2021-01", "2024-11"},
    "Iron ore, cfr spot": {"2008-12"},
}


def load():
    import openpyxl  # imported lazily so the module loads without it
    blob, sha, retrieved = fetch(PINK, binary=True)
    sheet = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)["Monthly Prices"]
    rows = list(sheet.iter_rows(values_only=True))
    header, units = rows[4], rows[5]
    data = {}
    for column, name in enumerate(header):
        if name not in SERIES:
            continue
        points = []
        for row in rows[6:]:
            stamp, value = row[0], row[column]
            if isinstance(stamp, str) and "M" in stamp and isinstance(value, (int, float)):
                year, month = stamp.split("M")
                points.append((f"{year}-{month}", float(value)))
        data[name] = (points, units[column])
    return data, sha, retrieved


def month_label(stamp):
    year, month = stamp.split("-")
    return f"{MONTHS[int(month) - 1]} {year}"


def money(value):
    return f"${value:,.2f}" if value < 100 else f"${value:,.0f}"


def episodes(points, start, end, first_usable=None):
    """Indices of months that qualify, with the reasons."""
    if first_usable:
        points = [p for p in points if p[0] >= first_usable]
    changes = [abs(points[i][1] / points[i - 1][1] - 1) for i in range(1, len(points)) if points[i - 1][1]]
    threshold = max(0.10, 3 * statistics.median(changes)) if changes else 0.10
    found = []
    for i in range(1, len(points)):
        stamp, value = points[i]
        if not start <= int(stamp[:4]) <= end or not points[i - 1][1]:
            continue
        change = value / points[i - 1][1] - 1
        reasons = []
        if abs(change) >= threshold:
            reasons.append("move")
        window = [v for s, v in points[max(0, i - LOOKBACK_YEARS * 12):i]]
        if len(window) == LOOKBACK_YEARS * 12:
            if value > max(window) and points[i - 1][1] <= max(window[:-1] or [0]):
                reasons.append("high")
            if value < min(window) and points[i - 1][1] >= min(window[:-1] or [float("inf")]):
                reasons.append("low")
        if reasons:
            found.append((points, i, change, reasons))
    return found


def shift_month(stamp, months):
    """'2008-06' shifted by n months (stamps may carry a day suffix, which is dropped)."""
    y, m = int(stamp[:4]), int(stamp[5:7])
    total = y * 12 + (m - 1) + months
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def build(name, points, start, end, *, pink_source):
    label, unit, iso2, place, asset, first_usable = SERIES[name]
    out = []
    for series, i, change, reasons in episodes(points, start, end, first_usable):
        stamp, value = series[i]
        if stamp in SPEC_BREAKS.get(name, ()):
            continue
        prev_stamp, prev = series[i - 1]
        if prev_stamp[:7] != shift_month(stamp, -1):
            continue  # gap in the series: the "monthly" change would span several months
        direction = "rose" if change > 0 else "fell"
        facts = [fact("F1", f"The World Bank's monthly commodity price data put the average price of {label} at "
                            f"{money(value)} {unit} in {month_label(stamp)}, compared with {money(prev)} in "
                            f"{month_label(prev_stamp)}, a change of {change * 100:+.1f}%.", "S1")]
        n = 2
        # since when highest / lowest
        if "high" in reasons or "low" in reasons:
            target = [s for s, v in series[:i] if (v >= value if "high" in reasons else v <= value)]
            word = "highest" if "high" in reasons else "lowest"
            text = (f"It was the {word} monthly average since {month_label(target[-1])}." if target
                    else f"It was the {word} monthly average in the series, which starts in {series[0][0][:4]}.")
            facts.append(fact(f"F{n}", text, "S1", "context")); n += 1
        by_month = {st[:7]: (st, v) for st, v in series[:i]}
        if shift_month(stamp, -12) in by_month:
            year_ago_stamp, year_ago = by_month[shift_month(stamp, -12)]
            facts.append(fact(f"F{n}", f"A year earlier, in {month_label(year_ago_stamp)}, the average was "
                                       f"{money(year_ago)}, so prices had moved {(value / year_ago - 1) * 100:+.1f}% "
                                       f"over twelve months.", "S1", "context")); n += 1
        year_points = [(s, v) for s, v in series if s[:4] == stamp[:4]]
        if len(year_points) == 12:
            hi = max(year_points, key=lambda p: p[1]); lo = min(year_points, key=lambda p: p[1])
            facts.append(fact(f"F{n}", f"Across {stamp[:4]}, monthly averages ranged from {money(lo[1])} in "
                                       f"{month_label(lo[0])} to {money(hi[1])} in {month_label(hi[0])}.",
                              "S1", "context")); n += 1
        verb = "rises" if change > 0 else "falls"
        record_level = any("in the series, which starts" in f["text"] for f in facts)
        if "high" in reasons:
            headline = f"{label[0].upper() + label[1:]} averages {money(value)}, {'a record nominal monthly high' if record_level else 'a five-year-plus high'} ({month_label(stamp)})"
        elif "low" in reasons:
            headline = f"{label[0].upper() + label[1:]} averages {money(value)}, {'a record nominal monthly low' if record_level else 'a five-year-plus low'} ({month_label(stamp)})"
        else:
            headline = f"{label[0].upper() + label[1:]} {verb} {abs(change) * 100:.0f}% in a month ({month_label(stamp)})"
        if len(headline) > 120:
            headline = headline.replace(" (62% Fe, delivered to China)", "")
        out.append(record(event_id=f"pink-{asset.split(':')[1]}-{stamp}", day=f"{stamp}-01", precision="month",
                          theme="commodities", event_type="commodity-price-episode", country=iso2, place=place,
                          facts=facts, sources=[pink_source], headline=headline, assets=[asset],
                          dedupe_terms=[label.split(" (")[0], "price"],
                          importance=2 if abs(change) >= 0.2 or "high" in reasons else 1))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2015)
    parser.add_argument("--out", default="data/historical/v3/candidates/commodities.jsonl.gz")
    args = parser.parse_args()
    data, sha, retrieved = load()
    pink = source("S1", "World Bank Commodity Price Data (The Pink Sheet), monthly prices", PAGE, "A",
                  "CC BY 4.0", "World Bank, Commodity Price Data (The Pink Sheet), CC BY 4.0", sha, retrieved,
                  download=PINK)
    rows = []
    for name, (points, _unit) in data.items():
        rows += build(name, points, args.start, args.end, pink_source=pink)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")


if __name__ == "__main__":
    main()
