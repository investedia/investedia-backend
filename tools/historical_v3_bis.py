"""SUPERSEDED for acquisition by investedia-frontend PR #370 batch-7 (BIS rates); kept for tests and reference.

Central-bank policy-rate changes from the BIS policy-rate dataset (2000-2025).

One evidence record per change in the daily official policy rate. Holds are
skipped. Dates are the day the new level took effect in the BIS series, and
the facts say so. Context comes only from the same series and from World Bank
annual data. Dates on which the BIS metadata records a change of instrument
are excluded, and so are euro-area members after they adopted the euro (the
euro-area series carries ECB decisions).

    python tools/historical_v3_bis.py --from 2000 --to 2015 \
        --out data/historical/v3/candidates/bis.jsonl.gz
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from historical_v3_common import countries, fact, fetch, human_date, record, source, with_article, write_jsonl
from historical_v3_wdi import WDI

BULK = "https://data.bis.org/static/bulk/WS_CBPOL_csv_flat.zip"
PAGE = "https://data.bis.org/topics/CBPOL"
EURO_ADOPTION = {"AT": 1999, "BE": 1999, "DE": 1999, "ES": 1999, "FI": 1999, "FR": 1999, "IE": 1999,
                 "IT": 1999, "LU": 1999, "NL": 1999, "PT": 1999, "GR": 2001, "SI": 2007, "CY": 2008,
                 "MT": 2008, "SK": 2009, "EE": 2011, "LV": 2014, "LT": 2015, "HR": 2023}
BANK_NAMES = {"XM": "European Central Bank", "US": "Federal Reserve", "GB": "Bank of England",
              "JP": "Bank of Japan", "CN": "People's Bank of China", "IN": "Reserve Bank of India",
              "BR": "Central Bank of Brazil", "RU": "Bank of Russia", "TR": "Central Bank of the Republic of Türkiye",
              "ZA": "South African Reserve Bank", "MX": "Bank of Mexico", "KR": "Bank of Korea",
              "AU": "Reserve Bank of Australia", "NZ": "Reserve Bank of New Zealand", "CA": "Bank of Canada",
              "CH": "Swiss National Bank", "SE": "Sveriges Riksbank", "NO": "Norges Bank",
              "DK": "Danmarks Nationalbank", "IS": "Central Bank of Iceland", "PL": "National Bank of Poland",
              "CZ": "Czech National Bank", "HU": "Magyar Nemzeti Bank", "RO": "National Bank of Romania",
              "RS": "National Bank of Serbia", "MK": "National Bank of North Macedonia", "HR": "Croatian National Bank",
              "IL": "Bank of Israel", "SA": "Saudi Central Bank", "KW": "Central Bank of Kuwait",
              "MA": "Bank Al-Maghrib", "ID": "Bank Indonesia", "MY": "Bank Negara Malaysia",
              "TH": "Bank of Thailand", "PH": "Bangko Sentral ng Pilipinas", "HK": "Hong Kong Monetary Authority",
              "AR": "Central Bank of Argentina", "CL": "Central Bank of Chile", "CO": "Central Bank of Colombia",
              "PE": "Central Reserve Bank of Peru"}
POLICY_FROM = re.compile(r"official policy rate as from (\d{1,2} [A-Z][a-z]{2,8} \d{4}|\d{4})", re.I)
NO_ARTICLE = {"Bank Indonesia", "Bank Negara Malaysia", "Bank Al-Maghrib", "Bangko Sentral ng Pilipinas",
              "Danmarks Nationalbank", "Sveriges Riksbank", "Norges Bank", "Magyar Nemzeti Bank"}
MARKET_RATE_AREAS = {"HR", "AR"}  # BIS records money-market or securities yields here, not decisions
MAX_CHANGES_PER_YEAR = 15


def policy_from(*texts):
    for text in texts:
        match = POLICY_FROM.search(text or "")
        if match:
            raw = match.group(1)
            if len(raw) == 4:
                return date(int(raw), 1, 1)
            for fmt in ("%d %b %Y", "%d %B %Y"):
                try:
                    return datetime.strptime(raw, fmt).date()
                except ValueError:
                    pass
    return None


SWITCH_DATE = re.compile(r"\b(?:from|since|as from|as of|to|till|until)\s+(\d{1,2}\s+[A-Z][a-z]{2,8}\.?\s+\d{4})", re.I)


def parse_switch_dates(*texts):
    found = set()
    for text in texts:
        for raw in SWITCH_DATE.findall(text or ""):
            raw = re.sub(r"\s+", " ", raw.replace(".", "")).replace("Sept ", "Sep ")
            for fmt in ("%d %b %Y", "%d %B %Y"):
                try:
                    found.add(datetime.strptime(raw, fmt).date())
                    break
                except ValueError:
                    pass
    return found


def load_series():
    blob, sha, retrieved = fetch(BULK, binary=True)
    archive = zipfile.ZipFile(io.BytesIO(blob))
    name = next(n for n in archive.namelist() if n.endswith(".csv"))
    csv.field_size_limit(10 ** 8)
    series, notes = {}, {}
    with archive.open(name) as handle:
        for row in csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8")):
            if not row["FREQ:Frequency"].startswith("D") or not row["OBS_VALUE:Observation Value"]:
                continue
            area = row["REF_AREA:Reference area"].split(":")[0]
            value = Decimal(row["OBS_VALUE:Observation Value"])
            if not value.is_finite():
                continue
            series.setdefault(area, []).append((date.fromisoformat(row["TIME_PERIOD:Time period or range"]), value))
            notes.setdefault(area, (row["COMPILATION:Compilation"], row["SUPP_INFO_BREAKS:Supplemental information and breaks"],
                                    row["SOURCE_REF:Publication Source"]))
    for area in series:
        series[area].sort()
    return series, notes, sha, retrieved


def changes(points):
    """(day, old, new) for each change in a daily step series."""
    out, previous = [], None
    for day, value in points:
        if previous is not None and value != previous:
            out.append((day, previous, value))
        previous = value
    return out


def pct(value):
    text = format(value.normalize(), "f")
    return text + "%"


def build(series_points, area, start, end, *, switches, bank, country, wdi, bis_source,
          official_from=None, midpoint=False):
    if area in MARKET_RATE_AREAS:
        return []
    moves = changes(series_points)
    per_year = {}
    for move in moves:
        per_year[move[0].year] = per_year.get(move[0].year, 0) + 1
    first_day = series_points[0][0]
    out = []
    for index, (day, old, new) in enumerate(moves):
        if not start <= day.year <= end or per_year[day.year] > MAX_CHANGES_PER_YEAR:
            continue
        if official_from and day <= official_from:
            continue
        if any(abs((day - s).days) <= 3 for s in switches):
            continue
        if area in EURO_ADOPTION and day.year >= EURO_ADOPTION[area]:
            continue
        floor = max([s for s in switches if s <= day] + ([official_from] if official_from else []), default=None)
        if floor:
            floor = floor + timedelta(days=4)
        size = abs(new - old)
        if size >= 5:  # very large steps are usually instrument or regime changes: keep out
            continue
        verb, noun = ("raised", "increase") if new > old else ("cut", "cut")
        iso = day.isoformat()
        name = country["name"]
        the_bank = bank if bank in NO_ARTICLE else "the " + bank
        if midpoint:
            first = (f"{the_bank[0].upper() + the_bank[1:]} {verb} its target for the federal funds rate, moving the "
                     f"midpoint of the target from {pct(old)} to {pct(new)} with effect from {human_date(iso)}, "
                     f"according to the BIS central bank policy rate series, which records that midpoint.")
        else:
            first = (f"{the_bank[0].upper() + the_bank[1:]} {verb} its policy rate from {pct(old)} to {pct(new)}, "
                     f"with the new rate taking effect on {human_date(iso)}, according to the BIS central bank "
                     f"policy rate series for {with_article(name)}.")
        facts = [fact("F1", first, "S1")]
        facts.append(fact("F2", f"The move was a{'n' if noun == 'increase' else ''} {noun} of "
                                f"{format((size * 100).normalize(), 'f')} basis points.", "S1", "context"))
        if index > 0 and (floor is None or moves[index - 1][0] >= floor):
            p_day, p_old, p_new = moves[index - 1]
            gap = (day - p_day).days
            facts.append(fact("F3", f"The previous change had taken effect on {human_date(p_day.isoformat())}, "
                                    f"when the rate moved from {pct(p_old)} to {pct(p_new)}, {gap} days earlier.",
                              "S1", "context"))
        # lowest/highest level since ...
        earlier = [(d, v) for d, v in series_points if d < day and (floor is None or d >= floor)]
        first_day = earlier[0][0] if earlier else day
        if new < old:
            match = [d for d, v in earlier if v <= new]
            label = "lowest"
        else:
            match = [d for d, v in earlier if v >= new]
            label = "highest"
        if match:
            since = match[-1]
            if (day - since).days > 365:
                facts.append(fact("F4", f"The new rate was the {label} level in the series since "
                                        f"{human_date(since.isoformat(), 'month')}.", "S1", "context"))
        elif (day - first_day).days > 5 * 365:
            facts.append(fact("F4", f"The new rate was the {label} level for this instrument in the BIS series for "
                                    f"{with_article(name)}, which covers it from {first_day.year}.", "S1", "context"))
        same_year = [m for m in moves if m[0].year == day.year and m[0] <= day]
        year_open = next((v for d, v in reversed(earlier) if d.year < day.year), None)
        same_year = [m for m in same_year if floor is None or m[0] >= floor]
        if year_open is not None:
            facts.append(fact("F5", f"It was change number {len(same_year)} in {day.year}; the rate had "
                                    f"started the year at {pct(year_open)}.", "S1", "context"))
        sources = [bis_source]
        # Real GDP growth only: WDI FP.CPI.TOTL.ZG originates with the IMF (IFS) and is on the licence-hold list
        # (historical_v3_audit.LICENCE_HOLD), so inflation is no longer used as context (4 Dec 2026).
        macro = wdi.growth_fact("F6", "S2", country["iso2"] if area != "XM" else "XC", name, day.year)
        if macro:
            facts.append(macro)
            sources.append(wdi.source("S2", "NY.GDP.MKTP.KD.ZG", country["iso2"] if area != "XM" else "XC"))
        month = human_date(iso, "month")
        if midpoint:
            headline = f"{bank} {'raises' if new > old else 'cuts'} its rate target by {format((size * 100).normalize(), 'f')} basis points ({month})"
        else:
            headline = f"{bank} {'raises' if new > old else 'cuts'} policy rate to {pct(new)} ({month})"
        if len(headline) > 120:
            headline = f"{name} central bank {'raises' if new > old else 'cuts'} policy rate to {pct(new)} ({month})"
        out.append(record(
            event_id=f"bis-cbpol-{area}-{iso}", day=iso, precision="day", theme="monetary-policy",
            event_type="policy-rate-change", country=area, facts=facts, sources=sources, headline=headline,
            assets=[f"policy-rate:{area}"], dedupe_terms=[bank, "rate", "interest"],
            importance=2 if size >= Decimal("0.5") or area in {"US", "XM", "GB", "JP", "CN"} else 1))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2015)
    parser.add_argument("--out", default="data/historical/v3/candidates/bis.jsonl.gz")
    args = parser.parse_args()
    table = countries()
    series, notes, sha, retrieved = load_series()
    wdi = WDI()
    rows, skipped = [], {}
    for area, points in sorted(series.items()):
        if area not in table:
            skipped[area] = "no country"
            continue
        compilation, breaks, publisher = notes[area]
        bank = BANK_NAMES.get(area, publisher or f"{table[area]['name']} central bank")
        bis_source = source("S1", f"BIS central bank policy rates ({table[area]['name']}, daily); "
                                  f"original source: {publisher}", PAGE, "B",
                            "BIS terms of use: reproduction with attribution",
                            "Bank for International Settlements, central bank policy rates (WS_CBPOL)",
                            sha, retrieved, api=BULK)
        rows += build(points, area, args.start, args.end, switches=parse_switch_dates(compilation, breaks),
                      bank=bank, country=table[area], wdi=wdi, bis_source=bis_source,
                      official_from=policy_from(breaks, compilation), midpoint="mid-point" in compilation.lower())
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}; skipped {skipped}")


if __name__ == "__main__":
    main()
