"""Country-year external and macro "shock" events from World Bank WDI (2000-2025).

Families (event_id ``wdi-<family>-<ISO2>-YYYY``):

* export-shock     - real exports of goods and services (NE.EXP.GNFS.KD.ZG) fell 15% or more, or grew 25% or more;
* fdi-shift        - net FDI inflows (BX.KLT.DINV.CD.WD) at a 10-year high (20% or more above the
                     previous ten-year high) or turning negative, at least US$1bn in absolute terms;
* reserves-shift   - total reserves (FI.RES.TOTL.CD) down 25% or more (at least US$1bn lost), or a record
                     high after growth of 30% or more;
* tourism-shock    - international tourism receipts (ST.INT.RCPT.CD) up or down 30% or more, change >= US$500m;
* remittance-shift - remittances >= 10% of GDP with a change of 3 points or more (BX.TRF.PWKR.DT.GD.ZS), or
                     receipts in US$ (BX.TRF.PWKR.CD.DT) up or down 25% or more with a change >= US$1bn;
* debt-jump        - central government debt (GC.DOD.TOTL.GD.ZS) up 15 points of GDP or more in one year;
* growth-boom      - real GDP growth of 10% or more; after a contraction of 5% or more in the previous year
                     the record is classified as a rebound (event_type ``growth-rebound``).

Facts state only the figures. Causes are left to enrichment. Precision is "year"; the date is
31 December of that year. Records that would repeat the lead fact of an existing economic-stress
record (``wdi-stress-<ISO2>-YYYY`` in the pool) are skipped; otherwise the stress is context.

    python tools/historical_v3_shocks.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import re
import json
from pathlib import Path

from historical_v3_common import (ROOT, countries, fact, fetch, possessive, read_jsonl, record, source,
                                  with_article, write_jsonl)
from historical_v3_crises import EURO_CHANGEOVER
from historical_v3_wdi import ATTRIBUTION, WDI

GDP, CPI = "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG"
EXP, FDI, RES, TOUR = "NE.EXP.GNFS.KD.ZG", "BX.KLT.DINV.CD.WD", "FI.RES.TOTL.CD", "ST.INT.RCPT.CD"
REM_GDP, REM_USD, DEBT = "BX.TRF.PWKR.DT.GD.ZS", "BX.TRF.PWKR.CD.DT", "GC.DOD.TOTL.GD.ZS"
EXTRA = {EXP: "real exports growth", FDI: "net FDI inflows", RES: "total reserves incl. gold",
         TOUR: "international tourism receipts", REM_GDP: "personal remittances (% of GDP)",
         REM_USD: "personal remittances (US$)", DEBT: "central government debt (% of GDP)"}
BN = 1e9
STRESS_WORDS = {"recession": "a real GDP contraction of 3% or more",
                "inflation": "consumer-price inflation of 20% or more",
                "currency": "a currency weakening of 30% or more against the US dollar",
                "unemployment": "a rise in unemployment of 3 percentage points or more"}
POOL = ROOT / "data/historical/v3/pool.jsonl.gz"


def _url(indicator):
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?format=json&date=1988:2025&per_page=30000")


class ShockWDI(WDI):
    """WDI plus the external-sector indicators, with history from 1988 for lookbacks."""

    def __init__(self):
        super().__init__()
        for indicator in EXTRA:
            text, sha, retrieved = fetch(_url(indicator))
            self.meta[indicator] = (sha, retrieved)
            for row in json.loads(text)[1]:
                if row["value"] is not None and row["country"]["id"]:
                    self.values[(indicator, row["country"]["id"], int(row["date"]))] = float(row["value"])

    def source(self, sid, indicator, iso2):
        if indicator not in EXTRA:
            return super().source(sid, indicator, iso2)
        sha, retrieved = self.meta[indicator]
        return source(sid, f"World Bank, World Development Indicators ({indicator})",
                      f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
                      "A", "CC BY 4.0", ATTRIBUTION, sha, retrieved, api=_url(indicator))


# ---------------------------------------------------------------- pure helpers
def money(value):
    """Raw US$ -> 'US$12.3 billion' (or 'US$640 million' below US$1bn)."""
    value = abs(value)
    if value >= BN:
        return f"US${value / BN:,.1f} billion"
    if value >= 0.5e6:
        return f"US${value / 1e6:,.0f} million"
    return f"US${value / 1e3:,.0f} thousand"


def pct_change(now, before):
    if now is None or before is None or before <= 0:
        return None
    return (now / before - 1) * 100


def export_kind(growth):
    if growth is None:
        return None
    return "fall" if growth <= -15 else "surge" if growth >= 25 else None


SPE_TRANSIT = {"HU", "LU", "NL", "IE", "CY", "MT", "MU", "BM", "KY", "VG", "BS", "PA", "SG", "HK", "CH", "BE",
               "GI", "IM", "JE", "GG", "LI", "MC", "AW", "CW", "SX", "TC", "BB"}


def fdi_kind(value, prior):
    """prior: values of the previous nine years (None where missing)."""
    if value is None or abs(value) < BN:
        return None
    known = [v for v in prior if v is not None]
    if value < 0 and known and prior[-1] is not None and prior[-1] > 0:
        return "negative"
    if value > 0 and len(known) >= 7 and value >= 1.2 * max(known):
        return "high"
    return None


def reserves_kind(value, before, history):
    change = pct_change(value, before)
    if change is None:
        return None
    if change <= -25 and before - value >= BN:
        return "fall"
    if change >= 30 and value - before >= BN and history and value > max(history):
        return "record"
    return None


def tourism_kind(value, before):
    change = pct_change(value, before)
    if change is None or abs(value - before) < 5e8:
        return None
    return "rise" if change >= 30 else "fall" if change <= -30 else None


def remittance_kind(share, share_before, usd, usd_before):
    if share is not None and share_before is not None and share >= 10 and abs(share - share_before) >= 3:
        return "share-up" if share > share_before else "share-down"
    change = pct_change(usd, usd_before)
    # a base under US$250m is too small to support a percentage headline (series break or coverage change)
    if change is not None and abs(usd - usd_before) >= BN and usd_before >= BN / 4:
        if change >= 25:
            return "usd-up"
        if change <= -25:
            return "usd-down"
    return None


def debt_jump(debt, before):
    return debt is not None and before is not None and debt - before >= 15


def growth_kind(gdp, gdp_before):
    if gdp is None or gdp < 10:
        return None
    return "rebound" if gdp_before is not None and gdp_before <= -5 else "boom"


def stress_keys(path=POOL):
    """event_id -> event_type of existing economic-stress records."""
    if not Path(path).exists():
        return {}
    return {r["event_id"]: r["event_type"] for r in read_jsonl(path) if r["event_id"].startswith("wdi-stress-")}


# ---------------------------------------------------------------- builder
def build_country(wdi, info, start, end, stress=None):
    stress = stress or {}
    iso2, name = info["iso2"], info["name"]
    the = with_article(name)
    pos = possessive(name)
    g = lambda ind, y: wdi.get(ind, iso2, y)  # noqa: E731
    out = []
    for year in range(start, end + 1):
        stress_type = stress.get(f"wdi-stress-{iso2}-{year}")
        candidates = []  # (family, event_type, theme, lead_indicator, lead_text, headline, context, importance)

        # export-shock
        growth = g(EXP, year)
        kind = export_kind(growth)
        if kind:
            ctx = []
            for y in (year - 2, year - 1):
                if g(EXP, y) is not None:
                    v = g(EXP, y)
                    ctx.append((EXP, f"Real exports were unchanged, at 0.0% growth, in {y}." if round(v, 1) == 0 else
                                f"Real exports had {'grown' if v > 0 else 'fallen'} {abs(v):.1f}% in {y}."))
            verb = "fell" if kind == "fall" else "grew"
            head = (f"{pos} real exports {'fall' if kind == 'fall' else 'grow'} {abs(growth):.1f}% in {year}")
            candidates.append(("export-shock", f"export-{kind}", "economic-crisis" if kind == "fall" else "markets",
                               EXP, f"World Bank data show that {pos} exports of goods and services {verb} "
                                    f"{abs(growth):.1f}% in real terms in {year}.", head, ctx,
                               2 if abs(growth) >= 30 else 1))

        # fdi-shift (skipped for financial-centre economies whose FDI is dominated by
        # special-purpose-entity transit flows, e.g. Hungary's US$74.7bn in 2008)
        value = g(FDI, year)
        prior = [g(FDI, y) for y in range(year - 9, year)]
        kind = fdi_kind(value, prior) if iso2 not in SPE_TRANSIT else None
        if kind:
            before = prior[-1]
            if kind == "high":
                known = [(y, v) for y, v in zip(range(year - 9, year), prior) if v is not None]
                top_year, top = max(known, key=lambda item: item[1])
                lead = (f"World Bank data show that net foreign direct investment inflows into {the} reached "
                        f"{money(value)} in {year}, the highest annual figure in the ten years from {year - 9} "
                        f"to {year}.")
                ctx = [(FDI, f"The previous ten-year high had been {money(top)} in {top_year}.")]
                head = f"Net FDI inflows into {the} reach {money(value)} in {year}"
                theme, imp = "markets", 1
            else:
                lead = (f"World Bank data show that net foreign direct investment inflows into {the} were negative "
                        f"in {year}, at minus {money(value)}, after positive inflows in {year - 1}.")
                ctx = []
                head = f"Net FDI inflows into {the} turn negative in {year}"
                theme, imp = "economic-crisis", 2 if abs(value) >= 5 * BN else 1
            if before is not None:
                ctx.insert(0, (FDI, f"Net inflows had been {'minus ' if before < 0 else ''}{money(before)} in "
                                    f"{year - 1}."))
            candidates.append(("fdi-shift", f"fdi-{kind}", theme, FDI, lead, head, ctx, imp))

        # reserves-shift
        value, before = g(RES, year), g(RES, year - 1)
        history = [(y, v) for y in range(1988, year) if (v := g(RES, y)) is not None]
        first = history[0][0] if history else year
        history = [v for _, v in history]
        kind = reserves_kind(value, before, history)
        if kind and EURO_CHANGEOVER.get(iso2) == year:
            kind = None  # euro adoption moves reserves into the Eurosystem: not a reserves event
        if kind:
            change = pct_change(value, before)
            if kind == "fall":
                lead = (f"World Bank data show that {pos} total reserves, including gold, fell from {money(before)} "
                        f"at the end of {year - 1} to {money(value)} at the end of {year}, a decline of "
                        f"{abs(change):.0f}%.")
                head = f"{pos} foreign reserves fall {abs(change):.0f}% to {money(value)} in {year}"
                theme = "economic-crisis"
            else:
                lead = (f"World Bank data show that {pos} total reserves, including gold, rose {change:.0f}% from "
                        f"{money(before)} at the end of {year - 1} to {money(value)} at the end of {year}, the "
                        f"highest year-end level in the series since {first}.")
                head = f"{pos} reserves reach {money(value)} in {year}, highest year-end level since {first}"
                theme = "markets"
            ctx = []
            if g(RES, year - 2) is not None:
                ctx.append((RES, f"Reserves had stood at {money(g(RES, year - 2))} at the end of {year - 2}."))
            candidates.append(("reserves-shift", f"reserves-{kind}", theme, RES, lead, head, ctx,
                               2 if abs(change) >= 40 else 1))

        # tourism-shock
        value, before = g(TOUR, year), g(TOUR, year - 1)
        kind = tourism_kind(value, before)
        if kind:
            change = pct_change(value, before)
            verb = "rose" if kind == "rise" else "fell"
            lead = (f"World Bank data show that international tourism receipts in {the} {verb} {abs(change):.0f}% "
                    f"in {year}, from {money(before)} in {year - 1} to {money(value)}.")
            head = (f"Tourism receipts in {the} {'rise' if kind == 'rise' else 'fall'} {abs(change):.0f}% in {year}")
            ctx = []
            if g(TOUR, year - 2) is not None:
                ctx.append((TOUR, f"Receipts had been {money(g(TOUR, year - 2))} in {year - 2}."))
            candidates.append(("tourism-shock", f"tourism-{kind}", "markets" if kind == "rise" else "economic-crisis",
                               TOUR, lead, head, ctx, 2 if abs(change) >= 50 else 1))

        # remittance-shift
        share, share_before = g(REM_GDP, year), g(REM_GDP, year - 1)
        usd, usd_before = g(REM_USD, year), g(REM_USD, year - 1)
        kind = remittance_kind(share, share_before, usd, usd_before)
        if kind:
            ctx = []
            if kind.startswith("share"):
                lead = (f"World Bank data show that personal remittances received by {the} were equal to "
                        f"{share:.1f}% of GDP in {year}, against {share_before:.1f}% in {year - 1}.")
                head = (f"Remittances to {the} {'rise' if share > share_before else 'fall'} to {share:.1f}% of GDP "
                        f"in {year}")
                ind = REM_GDP
                if usd is not None:
                    ctx.append((REM_USD, f"Remittance receipts totalled {money(usd)} in {year}."))
            else:
                change = pct_change(usd, usd_before)
                verb = "rose" if kind == "usd-up" else "fell"
                lead = (f"World Bank data show that personal remittances received by {the} {verb} "
                        f"{abs(change):.0f}% in {year}, from {money(usd_before)} in {year - 1} to {money(usd)}.")
                head = (f"Remittances to {the} {'rise' if kind == 'usd-up' else 'fall'} {abs(change):.0f}% "
                        f"to {money(usd)} in {year}")
                ind = REM_USD
                if share is not None:
                    ctx.append((REM_GDP, f"Remittances were equal to {share:.1f}% of GDP in {year}."))
            candidates.append(("remittance-shift", f"remittance-{kind}", "markets", ind, lead, head, ctx, 1))

        # debt-jump
        debt, before = g(DEBT, year), g(DEBT, year - 1)
        if debt_jump(debt, before):
            lead = (f"World Bank data show that {pos} central government debt rose from {before:.1f}% of GDP in "
                    f"{year - 1} to {debt:.1f}% in {year}, an increase of {debt - before:.1f} percentage points.")
            head = f"{pos} central government debt rises to {debt:.1f}% of GDP in {year}"
            ctx = []
            if g(DEBT, year - 2) is not None:
                ctx.append((DEBT, f"Debt had been {g(DEBT, year - 2):.1f}% of GDP in {year - 2}."))
            candidates.append(("debt-jump", "debt-jump", "economic-crisis", DEBT, lead, head, ctx,
                               2 if debt - before >= 30 else 1))

        # growth-boom
        gdp, gdp_before = g(GDP, year), g(GDP, year - 1)
        kind = growth_kind(gdp, gdp_before)
        if kind:
            if kind == "rebound":
                lead = (f"World Bank data show that {pos} real GDP grew {gdp:.1f}% in {year}, a rebound after a "
                        f"contraction of {abs(gdp_before):.1f}% in {year - 1}.")
                head = f"{pos} economy rebounds with {gdp:.1f}% growth in {year}"
                ctx = []
            else:
                lead = f"World Bank data show that {pos} real GDP grew {gdp:.1f}% in {year}."
                head = f"{pos} real GDP grows {gdp:.1f}% in {year}"
                ctx = ([(GDP, f"Growth had been {g(GDP, year - 2):.1f}% in {year - 2} and {gdp_before:.1f}% in "
                              f"{year - 1}.")] if gdp_before is not None and g(GDP, year - 2) is not None else [])
            candidates.append(("growth-boom", f"growth-{kind}", "markets", GDP, lead, head, ctx,
                               2 if gdp >= 20 else 1))

        for family, etype, theme, ind, lead, head, ctx, imp in candidates:
            # Same lead as a stress record: stress leads are GDP contraction, CPI, FX or unemployment.
            if stress_type and ind == GDP and "recession" in stress_type:
                continue
            sources, sids = [], {}

            def cite(indicator):
                if indicator not in sids:
                    sids[indicator] = f"S{len(sids) + 1}"
                    sources.append(wdi.source(sids[indicator], indicator, iso2))
                return sids[indicator]

            facts = [fact("F1", lead, cite(ind))]
            for cind, text in ctx[:2]:
                facts.append(fact(f"F{len(facts) + 1}", text, cite(cind), "context"))
            if ind != GDP:
                macro = wdi.macro_fact(f"F{len(facts) + 1}", "SX", iso2, name, year)
                if macro:
                    macro["source"] = cite(GDP)
                    facts.append(macro)
            elif g(CPI, year) is not None:
                cpi = g(CPI, year)
                facts.append(fact(f"F{len(facts) + 1}", f"World Bank data show that consumer prices "
                                  f"{'rose' if cpi >= 0 else 'fell'} {abs(cpi):.1f}% in {year}.", cite(CPI), "context"))
            if stress_type and len(facts) < 5:
                kinds = [STRESS_WORDS[k] for k in stress_type.split("-")[2:] if k in STRESS_WORDS]
                facts.append(fact(f"F{len(facts) + 1}", f"In the same World Bank series, {year} also shows "
                                  f"{' and '.join(kinds)} for {the}.", cite(GDP), "context"))
            if len(facts) < 3 or len(head) > 120:
                continue
            head = head[0].upper() + head[1:]
            rec = record(event_id=f"wdi-{family}-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                         theme=theme, event_type=etype, country=iso2, facts=facts, sources=sources,
                         headline=head, assets=[f"macro:{iso2}:gdp", f"macro:{iso2}:cpi"],
                         dedupe_terms=[name, family.split("-")[0]], confidence="high", importance=imp)
            rec["dedup_keys"] = [f"{family}|{iso2}|{year}"]
            rec["related_keys"] = []
            if family == "remittance-shift" and "% in" in rec["facts"][0]["text"]:
                m = re.search(r"(\d[\d,]*)%", rec["facts"][0]["text"])
                if m and int(m.group(1).replace(",", "")) > 300:
                    rec["review_flags"] = ["remittances more than quadrupled in one year"]
            out.append(rec)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/shocks-2000-2025.jsonl.gz")
    args = parser.parse_args()
    wdi = ShockWDI()
    stress = stress_keys()
    rows = []
    for iso2, info in sorted(countries().items()):
        if info["region"] and iso2 not in {"TW", "XM"}:
            rows += build_country(wdi, info, args.start, args.end, stress)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")


if __name__ == "__main__":
    main()
