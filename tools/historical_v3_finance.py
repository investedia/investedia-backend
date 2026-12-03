"""Country-year financial-sector events from World Bank datasets (2000-2025, CC BY 4.0).

Sources, all through api.worldbank.org:

* Global Financial Development Database (source 32): stock market return (GFDD.OM.02), stock market
  capitalisation to GDP (GFDD.DM.01), bank NPLs to gross loans (GFDD.SI.02, fallback for WDI
  FB.AST.NPER.ZS), banking crisis dummy (GFDD.OI.19);
* World Development Indicators (source 2): domestic credit to the private sector (FS.AST.PRVT.GD.ZS),
  real interest rate (FR.INR.RINR), lending rate (FR.INR.LEND, context only), bank NPLs (FB.AST.NPER.ZS);
* International Debt Statistics (source 6): external debt stocks (DT.DOD.DECT.CD), debt service to
  exports (DT.TDS.DECT.EX.ZS). IDS covers low- and middle-income countries only.

Families (event_id ``wdi-<family>-<ISO2>-YYYY``):

* equity-market-move   - stock market return of +50% or more, or -30% or less;
* market-cap-shift     - market capitalisation up or down 25 points of GDP or more (level >= 20% before or after);
* bank-npl-surge       - NPL ratio above 10% and up 3 points or more;
* banking-crisis-onset - crisis dummy 1 after 0 in the previous year;
* credit-boom          - private credit up 10 points of GDP or more;
* real-rate-extreme    - real interest rate >= 20% or <= -10%;
* external-debt-jump   - external debt stocks up 25% or more and by at least US$2bn;
* debt-service-burden  - total debt service >= 30% of exports, first year at that level after a year below it.

Not covered here (owned elsewhere): policy rates, exchange rates, World Bank projects.

    python tools/historical_v3_finance.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import json
from collections import Counter

from historical_v3_common import countries, fact, fetch, possessive, record, source, with_article, write_jsonl
from historical_v3_wdi import ATTRIBUTION, WDI

GDP = "NY.GDP.MKTP.KD.ZG"
RET, CAP, NPL_G, CRISIS = "GFDD.OM.02", "GFDD.DM.01", "GFDD.SI.02", "GFDD.OI.19"
NPL, CREDIT, LEND, RINR = "FB.AST.NPER.ZS", "FS.AST.PRVT.GD.ZS", "FR.INR.LEND", "FR.INR.RINR"
EXT, DSX = "DT.DOD.DECT.CD", "DT.TDS.DECT.EX.ZS"
# indicator -> (World Bank source id, dataset name)
DATASETS = {
    32: "Global Financial Development",
    2: "World Development Indicators",
    6: "International Debt Statistics",
}
EXTRA = {RET: 32, CAP: 32, NPL_G: 32, CRISIS: 32, NPL: 2, CREDIT: 2, LEND: 2, RINR: 2, EXT: 6, DSX: 6}
BN = 1e9


def _url(indicator):
    if EXTRA[indicator] == 6:  # IDS bulk queries go through the source/series endpoint
        return (f"https://api.worldbank.org/v2/sources/6/country/all/series/{indicator}"
                f"/counterpart-area/WLD/time/all?format=json&per_page=20000")
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?source={EXTRA[indicator]}&format=json&date=1995:2025&per_page=30000")


class FinanceWDI(WDI):
    """WDI context plus GFDD, WDI financial and IDS indicators."""

    def __init__(self):
        super().__init__()
        self.missing = []
        iso3 = {info["iso3"]: iso2 for iso2, info in countries().items()}
        for indicator in EXTRA:
            try:
                text, sha, retrieved = fetch(_url(indicator))
                payload = json.loads(text)
                if EXTRA[indicator] == 6:
                    rows = ids_rows(payload, iso3)
                else:
                    rows = payload[1] if len(payload) > 1 and payload[1] else []
            except Exception:  # unavailable indicator: reported, not fatal
                rows = []
            if not rows:
                self.missing.append(indicator)
                continue
            self.meta[indicator] = (sha, retrieved)
            for row in rows:
                if row["value"] is not None and row["country"]["id"]:
                    self.values[(indicator, row["country"]["id"], int(row["date"]))] = float(row["value"])

    def source(self, sid, indicator, iso2):
        if indicator not in EXTRA:
            return super().source(sid, indicator, iso2)
        sha, retrieved = self.meta[indicator]
        dataset = DATASETS[EXTRA[indicator]]
        attribution = (ATTRIBUTION if EXTRA[indicator] == 2
                       else f"The World Bank: {dataset} (CC BY 4.0)")
        return source(sid, f"World Bank, {dataset} ({indicator})",
                      f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
                      "A", "CC BY 4.0", attribution, sha, retrieved, api=_url(indicator))


def ids_rows(payload, iso3):
    """IDS source-endpoint payload -> rows shaped like the indicator endpoint (countries only)."""
    rows = []
    for item in (payload.get("source") or {}).get("data", []) if isinstance(payload, dict) else []:
        dims = {v["concept"]: v["id"] for v in item["variable"]}
        iso2 = iso3.get(dims.get("Country"))
        if iso2 and dims.get("Time", "").startswith("YR"):
            rows.append({"country": {"id": iso2}, "date": dims["Time"][2:], "value": item["value"]})
    return rows


# ---------------------------------------------------------------- pure helpers
def money(value):
    """Raw US$ -> 'US$12.3 billion' (or 'US$640 million' below US$1bn)."""
    value = abs(value)
    if value >= BN:
        return f"US${value / BN:,.1f} billion"
    return f"US${value / 1e6:,.0f} million"


def pct_change(now, before):
    if now is None or before is None or before <= 0:
        return None
    return (now / before - 1) * 100


def equity_kind(ret):
    if ret is None:
        return None
    return "rally" if ret >= 50 else "slump" if ret <= -30 else None


def cap_kind(cap, before, ret=None):
    if cap is None or before is None or max(cap, before) < 20:
        return None
    return "up" if cap - before >= 25 else "down" if cap - before <= -25 else None


def npl_surge(npl, before):
    return npl is not None and before is not None and npl > 10 and npl - before >= 3


def crisis_onset(now, before):
    return now == 1 and before == 0


def credit_boom(credit, before):
    return credit is not None and before is not None and credit - before >= 10


FLAGS = {}  # event_id -> reasons: unusual moves sent to editorial review instead of being dropped


def flag(event_id, reason):
    FLAGS.setdefault(event_id, []).append(reason)


def real_rate_kind(rate):
    if rate is None:
        return None
    return "high" if rate >= 20 else "negative" if rate <= -10 else None


def debt_jump(debt, before):
    change = pct_change(debt, before)
    return change is not None and change >= 25 and debt - before >= 2 * BN


def service_burden(ratio, before):
    return ratio is not None and ratio >= 30 and (before is None or before < 30)


def pick(options, iso2, year):
    """Deterministic choice among headline templates."""
    return options[(sum(map(ord, iso2)) + year) % len(options)]


# ---------------------------------------------------------------- builder
def build_country(wdi, info, start, end):
    iso2, name = info["iso2"], info["name"]
    the, pos = with_article(name), possessive(name)
    g = lambda ind, y: wdi.get(ind, iso2, y)  # noqa: E731
    out = []
    for year in range(start, end + 1):
        cands = []  # (family, event_type, theme, lead_indicator, lead, headline, [(ind, text)], importance)

        ret = g(RET, year)
        kind = equity_kind(ret)
        cap_now, cap_prev = g(CAP, year), g(CAP, year - 1)
        if kind and cap_now is not None and cap_prev is not None and (cap_now - cap_prev) * ret < 0:
            flag(f"wdi-equity-market-move-{iso2}-{year}", "return and market capitalisation move in opposite directions")
        if kind:
            lead = f"World Bank data show that {pos} stock market return was {ret:+.1f}% in {year}."
            heads = ([f"{pos} stock market returns {ret:.1f}% in {year}", f"Stocks in {the} gain {ret:.0f}% in {year}"]
                     if kind == "rally" else
                     [f"{pos} stock market loses {abs(ret):.1f}% in {year}", f"Equities in {the} fall {abs(ret):.0f}% in {year}"])
            ctx = []
            if g(RET, year - 1) is not None:
                ctx.append((RET, f"The market return had been {g(RET, year - 1):+.1f}% in {year - 1}."))
            if g(CAP, year) is not None:
                ctx.append((CAP, f"Stock market capitalisation was equal to {g(CAP, year):.1f}% of GDP in {year}."))
            cands.append(("equity-market-move", f"equity-{kind}", "markets", RET,
                          lead, pick(heads, iso2, year), ctx,
                          2 if abs(ret) >= 60 else 1))

        cap, before = g(CAP, year), g(CAP, year - 1)
        kind = cap_kind(cap, before, g(RET, year))
        if kind:
            eid = f"wdi-market-cap-shift-{iso2}-{year}"
            if before < 10 or abs(cap - before) > 100:
                flag(eid, "move of more than 100 points of GDP or from a base under 10%")
            if g(RET, year) is not None and (cap - before) * g(RET, year) <= 0:
                flag(eid, "direction differs from that year's stock market return")
        if kind:
            verb = "rose" if kind == "up" else "fell"
            lead = (f"World Bank data show that {pos} stock market capitalisation {verb} from {before:.1f}% of GDP "
                    f"in {year - 1} to {cap:.1f}% in {year}.")
            heads = [f"{pos} market capitalisation {'climbs' if kind == 'up' else 'drops'} to {cap:.0f}% of GDP in {year}",
                     f"Listed shares in {the} worth {cap:.0f}% of GDP in {year}, from {before:.0f}%"]
            ctx = []
            if g(RET, year) is not None:
                ctx.append((RET, f"The stock market return was {g(RET, year):+.1f}% in {year}."))
            if g(CAP, year - 2) is not None:
                ctx.append((CAP, f"Capitalisation had been {g(CAP, year - 2):.1f}% of GDP in {year - 2}."))
            cands.append(("market-cap-shift", f"market-cap-{kind}", "markets", CAP, lead, pick(heads, iso2, year),
                          ctx, 2 if abs(cap - before) >= 50 else 1))

        npl_ind = NPL if g(NPL, year) is not None else NPL_G
        npl, before = g(npl_ind, year), g(npl_ind, year - 1)
        if npl_surge(npl, before):
            lead = (f"World Bank data show that nonperforming loans in {pos} banking system rose from {before:.1f}% "
                    f"of gross loans in {year - 1} to {npl:.1f}% in {year}.")
            heads = [f"Bad loans reach {npl:.1f}% of bank lending in {the} in {year}",
                     f"{pos} nonperforming loan ratio rises to {npl:.1f}% in {year}"]
            ctx = []
            if g(npl_ind, year - 2) is not None:
                ctx.append((npl_ind, f"The ratio had been {g(npl_ind, year - 2):.1f}% in {year - 2}."))
            if g(CREDIT, year) is not None:
                ctx.append((CREDIT, f"Domestic credit to the private sector was {g(CREDIT, year):.1f}% of GDP in {year}."))
            cands.append(("bank-npl-surge", "bank-npl-surge", "economic-crisis", npl_ind, lead,
                          pick(heads, iso2, year), ctx, 2 if npl >= 20 else 1))

        if crisis_onset(g(CRISIS, year), g(CRISIS, year - 1)):
            lead = (f"World Bank Global Financial Development data record {year} as a banking-crisis year for "
                    f"{the}, after no banking crisis in {year - 1}.")
            heads = [f"Banking crisis begins in {the} in {year}, World Bank data show",
                     f"{year} marks the first banking-crisis year for {the} in World Bank data"]
            ctx = []
            for ind, label in ((NPL if g(NPL, year) is not None else NPL_G, "Nonperforming loans were {:.1f}% of gross loans in {}."),
                               (RET, "The stock market return was {:+.1f}% in {}."),
                               (CREDIT, "Domestic credit to the private sector was {:.1f}% of GDP in {}.")):
                if g(ind, year) is not None:
                    ctx.append((ind, label.format(g(ind, year), year)))
            cands.append(("banking-crisis-onset", "banking-crisis-onset", "economic-crisis", CRISIS, lead,
                          pick(heads, iso2, year), ctx, 2))

        credit, before = g(CREDIT, year), g(CREDIT, year - 1)
        if credit_boom(credit, before):
            if credit - before > 50 or credit > 2 * before:
                flag(f"wdi-credit-boom-{iso2}-{year}", "rise of more than 50 points of GDP or a doubling in one year")
            lead = (f"World Bank data show that domestic credit to the private sector in {the} rose from "
                    f"{before:.1f}% of GDP in {year - 1} to {credit:.1f}% in {year}, a rise of "
                    f"{credit - before:.1f} percentage points.")
            heads = [f"Private credit in {the} jumps {credit - before:.1f} points to {credit:.0f}% of GDP in {year}",
                     f"{pos} private-sector credit reaches {credit:.1f}% of GDP in {year}"]
            ctx = []
            if g(CREDIT, year - 2) is not None:
                ctx.append((CREDIT, f"Private credit had been {g(CREDIT, year - 2):.1f}% of GDP in {year - 2}."))
            if g(LEND, year) is not None:
                ctx.append((LEND, f"The average bank lending rate was {g(LEND, year):.1f}% in {year}."))
            cands.append(("credit-boom", "credit-boom", "markets", CREDIT, lead, pick(heads, iso2, year), ctx,
                          2 if credit - before >= 20 else 1))

        rate = g(RINR, year)
        kind = real_rate_kind(rate)
        if kind:
            lead = f"World Bank data show that {pos} real interest rate was {rate:.1f}% in {year}."
            heads = ([f"{pos} real interest rate reaches {rate:.1f}% in {year}",
                      f"Real borrowing costs in {the} hit {rate:.0f}% in {year}"] if kind == "high" else
                     [f"{pos} real interest rate falls to {rate:.1f}% in {year}",
                      f"Real interest rate in {the} stands at {rate:.0f}% in {year}"])
            ctx = []
            if g(LEND, year) is not None:
                ctx.append((LEND, f"The nominal bank lending rate was {g(LEND, year):.1f}% in {year}."))
            if g(RINR, year - 1) is not None:
                ctx.append((RINR, f"The real rate had been {g(RINR, year - 1):.1f}% in {year - 1}."))
            cands.append(("real-rate-extreme", f"real-rate-{kind}", "markets", RINR, lead, pick(heads, iso2, year),
                          ctx, 2 if abs(rate) >= 40 else 1))

        debt, before = g(EXT, year), g(EXT, year - 1)
        if debt_jump(debt, before):
            change = pct_change(debt, before)
            if change > 50:
                flag(f"wdi-external-debt-jump-{iso2}-{year}", "external debt stocks up more than 50% in one year")
            lead = (f"World Bank International Debt Statistics show that {pos} external debt stocks rose "
                    f"{change:.0f}% in {year}, from {money(before)} at the end of {year - 1} to {money(debt)}.")
            heads = [f"{pos} external debt rises {change:.0f}% to {money(debt)} in {year}",
                     f"External debt of {the} reaches {money(debt)} in {year}"]
            ctx = []
            if g(EXT, year - 2) is not None:
                ctx.append((EXT, f"External debt had stood at {money(g(EXT, year - 2))} at the end of {year - 2}."))
            if g(DSX, year) is not None:
                ctx.append((DSX, f"Total debt service was equal to {g(DSX, year):.1f}% of exports in {year}."))
            cands.append(("external-debt-jump", "external-debt-jump", "economic-crisis", EXT, lead,
                          pick(heads, iso2, year), ctx, 2 if change >= 50 else 1))

        ratio, before = g(DSX, year), g(DSX, year - 1)
        if service_burden(ratio, before):
            if before is None or before < 5 or ratio > 3 * before:
                flag(f"wdi-debt-service-burden-{iso2}-{year}", "no prior year, prior year under 5%, or more than a tripling")
            lead = (f"World Bank International Debt Statistics show that {pos} total external debt service was "
                    f"equal to {ratio:.1f}% of exports of goods, services and primary income in {year}.")
            heads = [f"{pos} debt service takes {ratio:.0f}% of export earnings in {year}",
                     f"Debt service in {the} reaches {ratio:.1f}% of exports in {year}"]
            ctx = []
            if before is not None:
                ctx.append((DSX, f"The ratio had been {before:.1f}% in {year - 1}."))
            if g(EXT, year) is not None:
                ctx.append((EXT, f"External debt stocks totalled {money(g(EXT, year))} at the end of {year}."))
            cands.append(("debt-service-burden", "debt-service-burden", "economic-crisis", DSX, lead,
                          pick(heads, iso2, year), ctx, 2 if ratio >= 50 else 1))

        for family, etype, theme, ind, lead, head, ctx, imp in cands:
            sources, sids = [], {}

            def cite(indicator):
                if indicator not in sids:
                    sids[indicator] = f"S{len(sids) + 1}"
                    sources.append(wdi.source(sids[indicator], indicator, iso2))
                return sids[indicator]

            facts = [fact("F1", lead, cite(ind))]
            for cind, text in ctx[:3]:
                facts.append(fact(f"F{len(facts) + 1}", f"World Bank data show that {text[0].lower()}{text[1:]}", cite(cind), "context"))
            macro = wdi.macro_fact(f"F{len(facts) + 1}", "SX", iso2, name, year)
            if macro and len(facts) < 5:
                macro["source"] = cite(GDP)
                facts.append(macro)
            if not 2 <= len(facts) - 1 <= 4 or len(head) > 120:
                continue
            head = head[0].upper() + head[1:]
            rec = record(event_id=f"wdi-{family}-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                         theme=theme, event_type=etype, country=iso2, facts=facts, sources=sources,
                         headline=head, assets=[f"macro:{iso2}:gdp"],
                         dedupe_terms=[name, family.split("-")[0]], confidence="high", importance=imp)
            rec["dedup_keys"] = [f"{family}|{iso2}|{year}"]
            rec["related_keys"] = []
            if rec["event_id"] in FLAGS:
                rec["review_flags"] = FLAGS[rec["event_id"]]
            out.append(rec)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/finance-2000-2025.jsonl.gz")
    args = parser.parse_args()
    wdi = FinanceWDI()
    rows = []
    for iso2, info in sorted(countries().items()):
        if info["region"] and iso2 not in {"TW", "XM"}:
            rows += build_country(wdi, info, args.start, args.end)
    # Real-rate extremes are kept in code but not emitted: WDI's GDP-deflator real rate swings with
    # commodity prices, so many "extremes" are measurement artefacts rather than economic events.
    rows = [r for r in rows if not r["event_id"].startswith("wdi-real-rate-extreme-")]
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")
    if wdi.missing:
        print("unavailable:", ", ".join(wdi.missing))
    print(Counter(r["event_id"].split("-" + r["countries"][0] + "-")[0][4:] for r in rows))


if __name__ == "__main__":
    main()
