"""Country-year economic stress episodes from World Bank WDI (2000-2025).

An episode is a country-year in which real GDP contracted by 3% or more,
consumer-price inflation reached 20% or more, or the official exchange rate
weakened by 30% or more against the US dollar (annual averages). Each record
states the annual figures and compares them with the two previous years. It
does not name causes: those need dated primary evidence and are left to
enrichment. Precision is "year"; the date is 31 December of that year.

    python tools/historical_v3_crises.py --from 2000 --to 2015
"""
from __future__ import annotations

import argparse

from historical_v3_common import countries, fact, possessive, record, with_article, write_jsonl
from historical_v3_wdi import WDI

GDP, CPI, FX, UNEMP = "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG", "PA.NUS.FCRF", "SL.UEM.TOTL.ZS"
# Countries that use another country's currency: an FX "episode" there is not national.
SHARED_CURRENCY_FX = {"EC", "SV", "PA", "ZW", "ME", "XK", "TL", "FM", "MH", "PW"}
# Euro changeover years: WDI switches the local-currency unit, so the "rate" jumps without a real move.
EURO_CHANGEOVER = {"GR": 2001, "SI": 2007, "CY": 2008, "MT": 2008, "SK": 2009, "EE": 2011, "LV": 2014,
                   "LT": 2015, "HR": 2023}


# Official-rate resets and unifications that WDI records as annual "moves" (editorial review, Dec 2026).
OFFICIAL_RATE_BREAKS = {("EG", 2003), ("VE", 2010), ("LB", 2023), ("LB", 2024)}


def regime_break(iso2, year, depreciation, cpi):
    """True when an annual FX change is a unit or regime change rather than a market move:
    euro changeover years, and moves above 100% with inflation under 25% (e.g. Myanmar 2012)."""
    if EURO_CHANGEOVER.get(iso2) in (year, year + 1) or (iso2, year) in OFFICIAL_RATE_BREAKS:
        return True
    return depreciation is not None and depreciation > 1.0 and (cpi is None or cpi < 25)


def a_an(percent):
    lead = f"{percent:.0f}"
    return "an" if lead.startswith("8") or lead in {"11", "18"} or (len(lead) == 4 and lead.startswith(("11", "18"))) else "a"


def build_country(wdi, info, start, end):
    iso2, name = info["iso2"], info["name"]
    out = []
    for year in range(start, end + 1):
        gdp, cpi = wdi.get(GDP, iso2, year), wdi.get(CPI, iso2, year)
        fx, fx_prev = wdi.get(FX, iso2, year), wdi.get(FX, iso2, year - 1)
        depreciation = (fx / fx_prev - 1) if fx and fx_prev and iso2 not in SHARED_CURRENCY_FX else None
        if regime_break(iso2, year, depreciation, cpi):
            depreciation = None
        kinds = []
        if gdp is not None and gdp <= -3:
            kinds.append("recession")
        if cpi is not None and cpi >= 20:
            kinds.append("inflation")
        if depreciation is not None and depreciation >= 0.30:
            kinds.append("currency")
        unemp, unemp_prev = wdi.get(UNEMP, iso2, year), wdi.get(UNEMP, iso2, year - 1)
        if unemp is not None and unemp_prev is not None and unemp - unemp_prev >= 3:
            kinds.append("unemployment")
        if not kinds:
            continue
        facts, sources, used = [], [], set()

        def cite(indicator):
            sid = {GDP: "S1", CPI: "S2", FX: "S3", UNEMP: "S4"}[indicator]
            if sid not in used:
                used.add(sid)
                sources.append(wdi.source(sid, indicator, iso2))
            return sid

        lead = kinds[0]
        if lead == "recession":
            facts.append(fact("F1", f"World Bank annual data show that {possessive(name)} real GDP contracted by "
                                    f"{abs(gdp):.1f}% in {year}.", cite(GDP)))
        elif lead == "unemployment":
            facts.append(fact("F1", f"World Bank data, based on ILO modelled estimates, show that {possessive(name)} "
                                    f"unemployment rate rose from {unemp_prev:.1f}% of the labour force in {year - 1} "
                                    f"to {unemp:.1f}% in {year}.", cite(UNEMP)))
        elif lead == "inflation":
            facts.append(fact("F1", f"World Bank annual data show that consumer prices in {with_article(name)} "
                                    f"rose {cpi:.1f}% in {year}.", cite(CPI)))
        else:
            facts.append(fact("F1", f"World Bank annual data show that {possessive(name)} official exchange rate "
                                    f"averaged {fx:,.2f} units of local currency per US dollar in {year}, against "
                                    f"{fx_prev:,.2f} in {year - 1}, {a_an(depreciation * 100)} {depreciation * 100:.0f}% weakening of the "
                                    f"local currency.", cite(FX)))
        if lead != "recession" and gdp is not None:
            facts.append(fact("FG", (f"Real GDP growth was 0.0% in {year}." if round(gdp, 1) == 0 else
                               f"Real GDP {'contracted' if gdp < 0 else 'grew'} by {abs(gdp):.1f}% in {year}."),
                              cite(GDP), "context"))
        if lead != "inflation" and cpi is not None:
            facts.append(fact("FC", (f"Consumer prices were unchanged, at 0.0% inflation, in {year}." if round(cpi, 1) == 0 else
                               f"Consumer prices {'rose' if cpi >= 0 else 'fell'} {abs(cpi):.1f}% in {year}."),
                              cite(CPI), "context"))
        n = 2
        prior = [(y, wdi.get(GDP, iso2, y)) for y in (year - 2, year - 1)]
        if gdp is not None and all(v is not None for _, v in prior):
            facts.append(fact(f"F{n}", f"Growth had been {prior[0][1]:.1f}% in {prior[0][0]} and "
                                       f"{prior[1][1]:.1f}% in {prior[1][0]}.", cite(GDP), "context")); n += 1
        after = wdi.get(GDP, iso2, year + 1)
        if gdp is not None and after is not None and year + 1 <= 2025:
            facts.append(fact(f"F{n}", f"In {year + 1}, real GDP growth was {after:.1f}%.", cite(GDP), "context")); n += 1
        cpi_prior = wdi.get(CPI, iso2, year - 1) if cpi is not None else None
        if cpi is not None and cpi_prior is not None:
            facts.append(fact(f"F{n}", (f"Consumer-price inflation had been {cpi_prior:.1f}% in {year - 1}." if cpi_prior >= 0
                                        else f"Consumer prices had fallen {abs(cpi_prior):.1f}% in {year - 1}."),
                              cite(CPI), "context")); n += 1
        if depreciation is not None and fx_prev and lead != "currency" and abs(depreciation) >= 0.10:
            facts.append(fact(f"F{n}", f"The official exchange rate averaged {fx:,.2f} units of local currency per "
                                       f"US dollar in {year}, against {fx_prev:,.2f} in {year - 1}, {a_an(abs(depreciation) * 100)} "
                                       f"{abs(depreciation) * 100:.0f}% {'weakening' if depreciation > 0 else 'strengthening'} "
                                       f"of the local currency.", cite(FX), "context")); n += 1
        for number, item in enumerate(facts, 1):
            item["id"] = f"F{number}"
        if "recession" in kinds:
            headline = f"{possessive(name)} economy contracts {abs(gdp):.1f}% in {year}"
        elif "inflation" in kinds:
            headline = f"Consumer prices in {with_article(name)} rise {cpi:.1f}% in {year}"
        elif "currency" in kinds:
            headline = f"{possessive(name)} currency weakens {depreciation * 100:.0f}% against the dollar in {year}"
        else:
            headline = f"{possessive(name)} unemployment rate rises to {unemp:.1f}% in {year}"
        if "unemployment" in kinds and lead != "unemployment":
            facts.append(fact("FU", f"Unemployment, on ILO modelled estimates, rose from {unemp_prev:.1f}% in "
                                    f"{year - 1} to {unemp:.1f}% in {year}.", cite(UNEMP), "context"))
            for number, item in enumerate(facts, 1):
                item["id"] = f"F{number}"
        headline = headline[0].upper() + headline[1:]
        if len(headline) > 120:
            continue
        out.append(record(event_id=f"wdi-stress-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                          theme="economic-crisis", event_type="macro-stress-" + "-".join(kinds), country=iso2,
                          facts=facts, sources=sources, headline=headline,
                          assets=[f"macro:{iso2}:gdp", f"macro:{iso2}:cpi"], dedupe_terms=[name, "economy"],
                          confidence="medium" if lead == "unemployment" else "high",
                          importance=2 if (gdp is not None and gdp <= -5) or (cpi is not None and cpi >= 40) else 1))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2015)
    parser.add_argument("--out", default="data/historical/v3/candidates/crises.jsonl.gz")
    args = parser.parse_args()
    wdi = WDI()
    rows = []
    for iso2, info in sorted(countries().items()):
        if info["region"] and iso2 not in {"TW", "XM"}:
            rows += build_country(wdi, info, args.start, args.end)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")


if __name__ == "__main__":
    main()
