"""Annual WDI evidence expansion. Writes candidates only."""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass

from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, write_jsonl
from historical_v3_economy import LICENCE, check_licence, first_crossing, income_levels, typical_move
from historical_v3_wdi import ATTRIBUTION

TERMS = "https://www.worldbank.org/ext/en/legal/terms-conditions/datasets"
SEPARATE_RIGHTS = re.compile(r"International Monetary Fund|\bIMF\b|World Trade Organization|\bWTO\b|"
                             r"S&P Global|SIPRI|International Telecommunication Union|\bITU\b|"
                             r"UNICEF|World Health Organization|all rights reserved|non.commercial|permission required", re.I)


@dataclass(frozen=True)
class Indicator:
    code: str
    family: str
    label: str
    unit: str
    floor: float = 0
    milestones: tuple = ()
    theme: str = "markets"
    covered: tuple = ()
    below: bool = False


# Revenue, expense and industry growth already have an economy adapter.
INDICATORS = (
    Indicator("NY.GDP.PCAP.CD", "nominal-income", "GDP per capita", "usd",
              milestones=(500, 1000, 2500, 5000, 10000, 20000, 50000, 75000, 100000)),
    Indicator("NY.GDP.MKTP.CD", "nominal-gdp", "GDP", "usd",
              milestones=(1e9, 5e9, 1e10, 25e9, 50e9, 100e9, 250e9, 500e9, 1e12, 2e12, 5e12, 10e12)),
    Indicator("NE.GDI.TOTL.ZS", "investment-share", "gross capital formation", "share", 5),
    Indicator("NV.IND.MANF.ZS", "manufacturing-share", "manufacturing value added", "share", 3,
              covered=("industry-shock",)),
    Indicator("GC.TAX.TOTL.GD.ZS", "tax-share", "tax revenue", "share", 3, covered=("fiscal-size-shift",)),
    Indicator("NY.GDS.TOTL.ZS", "savings-share", "gross domestic savings", "share", 6),
    Indicator("NE.CON.PRVT.KD.ZG", "consumption-growth", "real household and NPISH consumption growth", "rate", 10),
    Indicator("NV.AGR.TOTL.KD.ZG", "agriculture-growth", "real agricultural value added growth", "rate", 15),
    Indicator("NV.SRV.TOTL.KD.ZG", "services-growth", "real services value added growth", "rate", 10),
    Indicator("BX.GSR.GNFS.CD", "export-receipts", "exports of goods and services", "usd", 25),
    Indicator("NE.EXP.GNFS.ZS", "export-share", "exports of goods and services", "share", 8,
              covered=("export-receipts",)),
    Indicator("TX.VAL.MRCH.CD.WD", "merchandise-exports", "merchandise exports", "usd", 25,
              covered=("export-receipts",)),
    Indicator("TM.VAL.MRCH.CD.WD", "merchandise-imports", "merchandise imports", "usd", 25,
              covered=("import-shock",)),
    Indicator("NY.GDP.DEFL.KD.ZG", "deflator-growth", "GDP deflator growth", "rate", 20,
              theme="monetary-policy"),
)

# Structural and infrastructure measures with broad developing-economy coverage.
GAP_INDICATORS = (
    Indicator("NE.GDI.FTOT.KD.ZG", "fixed-investment-growth", "real gross fixed capital formation growth",
              "rate", 15, theme="infrastructure", covered=("investment-share",)),
    Indicator("NE.CON.GOVT.KD.ZG", "government-consumption-growth", "real government consumption growth",
              "rate", 12),
    Indicator("NV.AGR.TOTL.ZS", "agriculture-share", "agriculture, forestry and fishing value added",
              "share", 5, covered=("agriculture-growth",)),
    Indicator("NV.SRV.TOTL.ZS", "services-share", "services value added", "share", 5,
              covered=("services-growth",)),
    Indicator("NE.IMP.GNFS.ZS", "import-share", "imports of goods and services", "share", 10,
              covered=("import-shock", "trade-openness-shift", "export-share")),
    Indicator("IT.NET.BBND.P2", "fixed-broadband", "fixed broadband subscriptions", "per100",
              milestones=(1, 5, 10, 20, 30, 40, 50), theme="technology"),
    Indicator("EG.CFT.ACCS.ZS", "clean-cooking-access", "access to clean cooking fuels and technologies",
              "percent", milestones=(25, 50, 75, 90, 95), theme="infrastructure"),
    Indicator("SH.H2O.BASW.ZS", "basic-water-access", "population using at least basic drinking water services",
              "percent", milestones=(50, 75, 90, 95, 99), theme="infrastructure"),
    Indicator("SH.STA.BASS.ZS", "basic-sanitation-access", "population using at least basic sanitation services",
              "percent", milestones=(25, 50, 75, 90, 95), theme="infrastructure"),
    Indicator("EG.ELC.ACCS.RU.ZS", "rural-electricity-access", "rural population with access to electricity",
              "percent", milestones=(25, 50, 75, 90, 95), theme="infrastructure", covered=("electricity-access",)),
    Indicator("SI.POV.DDAY", "extreme-poverty", "share of people living below the World Bank international poverty line",
              "percent", milestones=(5, 10, 20, 30, 50, 75), below=True),
    Indicator("SI.POV.GINI", "income-inequality", "Gini index", "index", 5),
    Indicator("DT.DOD.MLAT.CD", "multilateral-debt", "public and publicly guaranteed multilateral debt",
              "usd", 35, theme="economic-crisis", covered=("external-debt-jump",)),
    Indicator("DT.DOD.BLAT.CD", "bilateral-debt", "public and publicly guaranteed bilateral debt",
              "usd", 35, theme="economic-crisis", covered=("external-debt-jump",)),
)


def display(value, unit):
    if unit == "usd":
        for scale, suffix in ((1e12, " trillion"), (1e9, " billion"), (1e6, " million")):
            if value >= scale:
                return f"US${value / scale:,.2f}{suffix}"
        return f"US${value:,.2f}"
    if unit == "per100":
        return f"{value:.2f} per 100 people"
    if unit == "index":
        return f"{value:.2f} index points"
    return f"{value:.2f}%" + (" of GDP" if unit == "share" else "")


def load_indicator(spec):
    if not check_licence(spec.code):
        return None
    metadata, _, _ = fetch(f"https://api.worldbank.org/v2/indicator/{spec.code}?format=json")
    provider = json.loads(metadata)[1][0].get("sourceOrganization") or ""
    if SEPARATE_RIGHTS.search(provider):
        LICENCE[spec.code]["reason"] = "third-party provider requires a separate reuse review"
        return None
    # More than the maximum number of economy-year rows for this window.
    api = (f"https://api.worldbank.org/v2/country/all/indicator/{spec.code}"
           "?source=2&format=json&date=1990:2025&per_page=20000")
    body, sha, retrieved = fetch(api)
    response = json.loads(body)
    if (not isinstance(response, list) or len(response) != 2 or not isinstance(response[1], list)
            or int(response[0]["pages"]) != 1 or len(response[1]) != int(response[0]["total"])):
        LICENCE[spec.code]["reason"] = "incomplete World Bank response"
        return None
    _, rows = response
    points = defaultdict(dict)
    for row in rows:
        if row["value"] is None:
            continue
        value = float(row["value"])
        if math.isfinite(value) and (spec.unit != "usd" or value > 0):
            points[row["country"]["id"]][int(row["date"])] = value
    return points, sha, retrieved, api, " ".join(provider.split())


def trigger(spec, series, year, typical):
    now, previous = series.get(year), series.get(year - 1)
    if now is None or previous is None:
        return None
    if spec.milestones:
        hit = first_crossing(series, year, spec.milestones, below=spec.below)
        return ("milestone", hit) if hit else None
    if spec.unit == "usd":
        if max(now, previous) < 500e6:
            return None
        magnitude = (now / previous - 1) * 100
    else:
        magnitude = now - previous if spec.unit in {"share", "index"} else now
    if abs(magnitude) < max(spec.floor, 2 * (typical or 0)):
        return None
    return ("rise" if magnitude > 0 else "fall", abs(magnitude))


def build(spec, info, series, start, end, provenance, existing):
    iso2 = info["iso2"]
    country = possessive(info["name"])
    sha, retrieved, api, *providers = provenance
    attribution = "; ".join([ATTRIBUTION, *filter(None, providers)])
    if spec.unit == "rate":
        samples = sorted(abs(value) for value in series.values())
        typical = statistics.median(samples) if len(samples) >= 8 else None
    else:
        typical = typical_move(series, relative=spec.unit == "usd")
    for year in range(start, end + 1):
        ids = {f"wdi-{family}-{iso2}-{year}" for family in (spec.family, *spec.covered)}
        if ids & existing:
            continue
        hit = trigger(spec, series, year, typical)
        previous_years = sorted((y for y in series if year - 5 <= y < year), reverse=True)[:2]
        if hit is None or len(previous_years) < 2:
            continue
        direction, magnitude = hit
        level = display(series[year], spec.unit)
        label = f"{country} {spec.label}"
        if direction == "milestone":
            marker = display(magnitude, spec.unit)
            action = "falls below" if spec.below else "reaches"
            headline = f"{label} {action} {marker} in {year}"
            basis = " in current US dollars" if spec.unit == "usd" else ""
            side = "below" if spec.below else "at or above"
            lead = f"{label} stood at {level}{basis} in {year}, its first observed year {side} {marker} since 1990."
        elif spec.unit == "rate":
            headline = f"{label} registers {level} in {year}"
            lead = f"World Bank data put {label} at {level} in {year}."
        else:
            suffix = {"usd": "%", "index": " index points", "share": " percentage points"}[spec.unit]
            amount = f"{magnitude:.2f}{suffix}"
            verb = "rose" if direction == "rise" else "fell"
            headline = f"{label} {'rises' if direction == 'rise' else 'falls'} in {year}"
            lead = f"{label} {verb} by {amount} to {level} in {year}."
        if len(headline) > 120:
            continue
        facts = [fact("F1", lead, "S1")]
        for y in previous_years:
            facts.append(fact(f"F{len(facts) + 1}", f"{label} was {display(series[y], spec.unit)} in {y}.",
                              "S1", "context"))
        citation = source("S1", f"World Bank, World Development Indicators ({spec.code})",
                          f"https://data.worldbank.org/indicator/{spec.code}?locations={iso2}",
                          "A", "CC BY 4.0", attribution, sha, retrieved, api=api, terms=TERMS)
        event_id = f"wdi-{spec.family}-{iso2}-{year}"
        row = record(event_id=event_id, day=f"{year}-12-31", precision="year", theme=spec.theme,
                     event_type=f"{spec.family}-{direction}", country=iso2, facts=facts,
                     sources=[citation], headline=headline, dedupe_terms=[info["name"], spec.label])
        row["dedup_keys"] = [f"wdi-more|{spec.family}|{iso2}|{year}"]
        if direction != "milestone" and magnitude >= (30 if spec.unit == "share" else 100):
            row["review_flags"] = ["check unusually large movement for a source series break"]
        existing.add(event_id)
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out")
    parser.add_argument("--coverage-gaps", action="store_true", help="use the structural and infrastructure series")
    args = parser.parse_args()
    from historical_v3_queue import existing_event_ids

    existing = existing_event_ids(ROOT / "data/historical/v3")
    geographies, income = countries(), income_levels()
    rows = []
    for spec in GAP_INDICATORS if args.coverage_gaps else INDICATORS:
        loaded = load_indicator(spec)
        if loaded is None:
            print(f"Excluded {spec.code}: {LICENCE[spec.code]['reason']}")
            continue
        points, *provenance = loaded
        for iso2, info in sorted(geographies.items()):
            if info["region"] and income.get(iso2) not in (None, "NA"):
                rows.extend(build(spec, info, points[iso2], 2000, 2025, provenance, existing))
    name = "wdi-coverage-gaps" if args.coverage_gaps else "wdi-more"
    write_jsonl(args.out or f"data/historical/v3/candidates/{name}-2000-2025.jsonl.gz", rows, deterministic=True)
    print(f"{len(rows)} candidates: {dict(Counter(r['event_type'] for r in rows))}")


if __name__ == "__main__":
    main()
