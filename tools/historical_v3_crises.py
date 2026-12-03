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

GDP, CPI, FX = "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG", "PA.NUS.FCRF"
# Countries that use another country's currency: an FX "episode" there is not national.
SHARED_CURRENCY_FX = {"EC", "SV", "PA", "ZW", "ME", "XK", "TL", "FM", "MH", "PW"}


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
        kinds = []
        if gdp is not None and gdp <= -3:
            kinds.append("recession")
        if cpi is not None and cpi >= 20:
            kinds.append("inflation")
        if depreciation is not None and depreciation >= 0.30:
            kinds.append("currency")
        if not kinds:
            continue
        facts, sources, used = [], [], set()

        def cite(indicator):
            sid = {GDP: "S1", CPI: "S2", FX: "S3"}[indicator]
            if sid not in used:
                used.add(sid)
                sources.append(wdi.source(sid, indicator, iso2))
            return sid

        lead = kinds[0]
        if lead == "recession":
            facts.append(fact("F1", f"World Bank annual data show that {possessive(name)} real GDP contracted by "
                                    f"{abs(gdp):.1f}% in {year}.", cite(GDP)))
        elif lead == "inflation":
            facts.append(fact("F1", f"World Bank annual data show that consumer prices in {with_article(name)} "
                                    f"rose {cpi:.1f}% in {year}.", cite(CPI)))
        else:
            facts.append(fact("F1", f"World Bank annual data show that {possessive(name)} official exchange rate "
                                    f"averaged {fx:,.2f} units of local currency per US dollar in {year}, against "
                                    f"{fx_prev:,.2f} in {year - 1}, {a_an(depreciation * 100)} {depreciation * 100:.0f}% weakening of the "
                                    f"local currency.", cite(FX)))
        if lead != "recession" and gdp is not None:
            facts.append(fact("FG", f"Real GDP {'contracted' if gdp < 0 else 'grew'} by {abs(gdp):.1f}% in {year}.",
                              cite(GDP), "context"))
        if lead != "inflation" and cpi is not None:
            facts.append(fact("FC", f"Consumer prices rose {cpi:.1f}% in {year}.", cite(CPI), "context"))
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
            facts.append(fact(f"F{n}", f"Consumer-price inflation had been {cpi_prior:.1f}% in {year - 1}.",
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
        else:
            headline = f"{possessive(name)} currency weakens {depreciation * 100:.0f}% against the dollar in {year}"
        headline = headline[0].upper() + headline[1:]
        if len(headline) > 120:
            continue
        out.append(record(event_id=f"wdi-stress-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                          theme="economic-crisis", event_type="macro-stress-" + "-".join(kinds), country=iso2,
                          facts=facts, sources=sources, headline=headline,
                          assets=[f"macro:{iso2}:gdp", f"macro:{iso2}:cpi"], dedupe_terms=[name, "economy"],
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
