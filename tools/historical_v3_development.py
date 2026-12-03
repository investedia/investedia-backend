"""Country-year trade, fiscal, labour, infrastructure and technology events from World Bank WDI (2000-2025).

Families (event_id ``wdi-<family>-<ISO2>-YYYY``):

* current-account-swing - current account balance (BN.CAB.XOKA.GD.ZS, % of GDP) moves 5 points or more,
                          or crosses between surplus and deficit with a level of at least 2% of GDP;
* fiscal-balance-swing  - cash surplus/deficit (GC.BAL.CASH.GD.ZS, % of GDP) moves 4 points or more;
* trade-openness-shift  - trade (NE.TRD.GNFS.ZS, % of GDP) moves 15 points or more;
* import-shock          - real imports growth (NE.IMP.GNFS.KD.ZG) of -15% or less, or +30% or more;
* unemployment-jump     - unemployment (SL.UEM.TOTL.ZS) up 3 points or more (skipped where a
                          ``wdi-stress-<ISO2>-YYYY`` record exists in the pool);
* digital-milestone     - internet users (IT.NET.USER.ZS) first reach 25/50/75% of the population;
                          mobile subscriptions (IT.CEL.SETS.P2) first reach 100 per 100 people;
* electricity-access    - access to electricity (EG.ELC.ACCS.ZS) first reaches 50/90/99%;
* port-traffic          - container port traffic (IS.SHP.GOOD.TU, TEU) +/-20% at 1m TEU or more, or first above 1m/10m;
* air-traffic           - air passengers carried (IS.AIR.PSGR) +/-25% at 1m or more;
* cereal-output         - cereal production (AG.PRD.CREL.MT, tonnes) +/-25% at 1m tonnes or more.

Facts state only the figures; causes are left to enrichment. Unusual moves are kept with review_flags.

    python tools/historical_v3_development.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
import re
import json

from historical_v3_common import countries, fact, fetch, possessive, record, source, with_article, write_jsonl
from historical_v3_shocks import POOL, stress_keys
from historical_v3_wdi import ATTRIBUTION, WDI

GDP, CPI, UNEMP = "NY.GDP.MKTP.KD.ZG", "FP.CPI.TOTL.ZG", "SL.UEM.TOTL.ZS"
CA, FISC, TRADE, IMP = "BN.CAB.XOKA.GD.ZS", "GC.BAL.CASH.GD.ZS", "NE.TRD.GNFS.ZS", "NE.IMP.GNFS.KD.ZG"
NET, MOB, ELEC = "IT.NET.USER.ZS", "IT.CEL.SETS.P2", "EG.ELC.ACCS.ZS"
PORT, AIR, CEREAL = "IS.SHP.GOOD.TU", "IS.AIR.PSGR", "AG.PRD.CREL.MT"
EXTRA = {CA: "current account balance (% of GDP)", FISC: "cash surplus/deficit (% of GDP)",
         TRADE: "trade (% of GDP)", IMP: "real imports growth", NET: "internet users (% of population)",
         MOB: "mobile subscriptions (per 100 people)", ELEC: "access to electricity (% of population)",
         PORT: "container port traffic (TEU)", AIR: "air passengers carried", CEREAL: "cereal production (tonnes)"}


def _url(indicator, page=1):
    # paged: the API returns 502 for some indicators when all rows are requested at once
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?format=json&date=1990:2025&per_page=4000&page={page}")


class DevWDI(WDI):
    def __init__(self):
        super().__init__()
        self.missing = []
        for indicator in EXTRA:
            try:
                rows, page, pages = [], 1, 1
                while page <= pages:
                    text, sha, retrieved = fetch(_url(indicator, page))
                    head, data = json.loads(text)
                    pages = head["pages"]
                    rows += data or []
                    if page == 1:
                        first = (sha, retrieved)
                    page += 1
                sha, retrieved = first
            except Exception:  # unavailable indicator: report, carry on
                self.missing.append(indicator)
                continue
            self.meta[indicator] = (sha, retrieved)
            for row in rows:
                # a published 0, or a value that prints as 0.0 (e.g. trade 0.0% of GDP, 0 air passengers) cannot be told apart from a
                # gap or a reporting change, so zeros are treated as missing data
                if row["value"] is not None and row["country"]["id"] and round(float(row["value"]), 1) != 0:
                    self.values[(indicator, row["country"]["id"], int(row["date"]))] = float(row["value"])

    def source(self, sid, indicator, iso2):
        if indicator not in EXTRA:
            return super().source(sid, indicator, iso2)
        sha, retrieved = self.meta[indicator]
        return source(sid, f"World Bank, World Development Indicators ({indicator})",
                      f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
                      "A", "CC BY 4.0", ATTRIBUTION, sha, retrieved, api=_url(indicator))


# ---------------------------------------------------------------- pure helpers
def count(value, unit):
    """12_300_000 -> '12.3 million <unit>'."""
    if value >= 1e9:
        return f"{value / 1e9:,.2f} billion {unit}"
    if value >= 1e6:
        return f"{value / 1e6:,.1f} million {unit}"
    return f"{value:,.0f} {unit}"


def pct_change(now, before, shown_before=None):
    """Percentage change; None if the base rounds to 0 at display precision or the change exceeds 1,000%."""
    if now is None or before is None or before <= 0:
        return None
    if shown_before is not None and shown_before(before) in {"0", "0.0", "0.0 million"}:
        return None
    change = (now / before - 1) * 100
    return None if abs(change) > 1000 else change


def ca_kind(now, before):
    if now is None or before is None:
        return None
    if abs(now - before) >= 5:
        return "improve" if now > before else "worsen"
    if before > 0 > now and abs(now) >= 2:
        return "to-deficit"
    if before < 0 < now and abs(now) >= 2:
        return "to-surplus"
    return None


def swing(now, before, threshold):
    if now is None or before is None or abs(now - before) < threshold:
        return None
    return "up" if now > before else "down"


def import_kind(growth):
    if growth is None:
        return None
    return "fall" if growth <= -15 else "surge" if growth >= 30 else None


def printed_clash(prev, t):
    """True when the previous year, printed to one decimal, already reads as the threshold (e.g. 49.97 -> 50.0),
    so "the first year the share reached t" would contradict the printed figures."""
    return prev is not None and round(prev, 1) >= t


def first_crossing(series, year, thresholds):
    """Highest threshold first reached in `year`: value>=t now and every earlier known value < t.

    series: {year: value}. Requires a known value for an earlier year (so the crossing is observed)."""
    now = series.get(year)
    earlier = [v for y, v in series.items() if y < year]
    if now is None or not earlier:
        return None
    hit = [t for t in thresholds if now >= t and max(earlier) < t]
    return max(hit) if hit else None


def reverses(now, before, after, threshold):
    """True if next year's move undoes at least half of this year's move of >= threshold."""
    if after is None or now is None or before is None:
        return False
    move, back = now - before, after - now
    return abs(move) >= threshold and move * back < 0 and abs(back) >= abs(move) / 2


# ---------------------------------------------------------------- builder
def pp(v):
    return f"{abs(v):.1f}"


def bal(v):
    return f"a surplus of {v:.1f}% of GDP" if v > 0 else f"a deficit of {abs(v):.1f}% of GDP"


def build_country(wdi, info, start, end, stress=None):
    stress = stress or {}
    iso2, name = info["iso2"], info["name"]
    the, pos = with_article(name), possessive(name)
    g = lambda ind, y: wdi.get(ind, iso2, y)  # noqa: E731
    series = lambda ind: {y: v for y in range(1990, 2026) if (v := g(ind, y)) is not None}  # noqa: E731
    have = lambda ind: ind in wdi.meta  # noqa: E731
    out = []
    for year in range(start, end + 1):
        cands = {}  # family -> dict(type, theme, ind, leads[], head, ctx[], imp, flags[])

        def add(family, etype, theme, ind, lead, head, ctx, imp=1, flags=()):
            if family in cands:  # merge triggers of one family-country-year
                c = cands[family]
                c["leads"].append((ind, lead))
                c["flags"] += list(flags)
                c["imp"] = max(c["imp"], imp)
                return
            cands[family] = dict(type=etype, theme=theme, leads=[(ind, lead)], head=head, ctx=list(ctx),
                                 imp=imp, flags=list(flags))

        # current-account-swing
        now, before = g(CA, year), g(CA, year - 1)
        kind = ca_kind(now, before) if have(CA) else None
        if kind:
            lead = (f"World Bank data show that {pos} current account balance moved from {bal(before)} in "
                    f"{year - 1} to {bal(now)} in {year}, a change of {pp(now - before)} percentage points.")
            head = {"improve": f"{pos} current account balance improves by {pp(now - before)} points of GDP in {year}",
                    "worsen": f"{pos} current account balance weakens by {pp(now - before)} points of GDP in {year}",
                    "to-deficit": f"{the} moves into a current account deficit of {abs(now):.1f}% of GDP in {year}",
                    "to-surplus": f"{the} posts a current account surplus of {now:.1f}% of GDP in {year}"}[kind]
            ctx = [(CA, f"The balance had been {bal(g(CA, year - 2))} in {year - 2}.")] if g(CA, year - 2) is not None else []
            if g(TRADE, year) is not None:
                ctx.append((TRADE, f"Trade in goods and services was equal to {g(TRADE, year):.1f}% of GDP in {year}."))
            flags = ["move reverses the following year"] if reverses(now, before, g(CA, year + 1), 5) else []
            add("current-account-swing", f"current-account-{kind}", "markets", CA, lead, head, ctx,
                2 if abs(now - before) >= 10 else 1, flags)

        # fiscal-balance-swing
        now, before = g(FISC, year), g(FISC, year - 1)
        kind = swing(now, before, 4) if have(FISC) else None
        if kind:
            lead = (f"World Bank data show that {pos} government cash balance moved from {bal(before)} in "
                    f"{year - 1} to {bal(now)} in {year}, a shift of {pp(now - before)} percentage points.")
            head = (f"{pos} budget balance {'improves' if kind == 'up' else 'weakens'} by {pp(now - before)} "
                    f"points of GDP in {year}")
            ctx = [(FISC, f"The cash balance had been {bal(g(FISC, year - 2))} in {year - 2}.")] if g(FISC, year - 2) is not None else []
            flags = ["move reverses the following year"] if reverses(now, before, g(FISC, year + 1), 4) else []
            add("fiscal-balance-swing", f"fiscal-{kind}", "economic-crisis" if kind == "down" else "markets", FISC,
                lead, head, ctx, 2 if abs(now - before) >= 8 else 1, flags)

        # trade-openness-shift
        now, before = g(TRADE, year), g(TRADE, year - 1)
        kind = swing(now, before, 15) if have(TRADE) else None
        if kind:
            lead = (f"World Bank data show that trade in goods and services was equal to {now:.1f}% of {pos} GDP "
                    f"in {year}, against {before:.1f}% in {year - 1}, a change of {pp(now - before)} percentage points.")
            head = f"Trade {'rises' if kind == 'up' else 'falls'} to {now:.1f}% of {pos} GDP in {year}"
            ctx = [(TRADE, f"The ratio had been {g(TRADE, year - 2):.1f}% in {year - 2}.")] if g(TRADE, year - 2) is not None else []
            if g(IMP, year) is not None:
                ctx.append((IMP, f"Real imports {'grew' if g(IMP, year) >= 0 else 'fell'} {abs(g(IMP, year)):.1f}% in {year}."))
            flags = ["move reverses the following year"] if reverses(now, before, g(TRADE, year + 1), 15) else []
            add("trade-openness-shift", f"trade-{kind}", "markets", TRADE, lead, head, ctx,
                2 if abs(now - before) >= 30 else 1, flags)

        # import-shock
        growth = g(IMP, year)
        kind = import_kind(growth) if have(IMP) else None
        if kind:
            verb = "fell" if kind == "fall" else "grew"
            lead = (f"World Bank data show that {pos} imports of goods and services {verb} {abs(growth):.1f}% "
                    f"in real terms in {year}.")
            head = f"Real imports into {the} {'fall' if kind == 'fall' else 'grow'} {abs(growth):.1f}% in {year}"
            ctx = []
            for y in (year - 2, year - 1):
                v = g(IMP, y)
                if v is not None and round(v, 1) != 0:
                    ctx.append((IMP, f"Real imports had {'grown' if v > 0 else 'fallen'} {abs(v):.1f}% in {y}."))
            flags = []
            nxt = g(IMP, year + 1)
            if nxt is not None and ((kind == "surge" and nxt <= -15) or (kind == "fall" and nxt >= 30)):
                flags.append("import swing reverses the following year")
            add("import-shock", f"import-{kind}", "economic-crisis" if kind == "fall" else "markets", IMP,
                lead, head, ctx, 2 if abs(growth) >= 40 else 1, flags)

        # unemployment-jump
        now, before = g(UNEMP, year), g(UNEMP, year - 1)
        if now is not None and before is not None and now - before >= 3 and f"wdi-stress-{iso2}-{year}" not in stress:
            lead = (f"World Bank data, based on ILO modelled estimates, show that {pos} unemployment rate rose from "
                    f"{before:.1f}% of the labour force in {year - 1} to {now:.1f}% in {year}.")
            head = f"{pos} unemployment rate climbs to {now:.1f}% in {year}"
            ctx = [(UNEMP, f"The rate had been {g(UNEMP, year - 2):.1f}% in {year - 2}.")] if g(UNEMP, year - 2) is not None else []
            add("unemployment-jump", "unemployment-jump", "economic-crisis", UNEMP, lead, head, ctx,
                2 if now - before >= 6 else 1)

        # digital milestones
        if have(NET):
            t = first_crossing(series(NET), year, (25, 50, 75))
            if t and not printed_clash(g(NET, year - 1), t):
                v = g(NET, year)
                lead = (f"World Bank data show that {v:.1f}% of {pos} population used the internet in {year}, "
                        f"the first year the share reached {t}%.")
                ctx = [(NET, f"The share had been {g(NET, year - 1):.1f}% in {year - 1}.")] if g(NET, year - 1) is not None else []
                if g(MOB, year) is not None:
                    ctx.append((MOB, f"There were {g(MOB, year):.1f} mobile subscriptions per 100 people in {year}."))
                add("digital-milestone", "internet-milestone", "technology", NET, lead,
                    f"Internet use in {the} passes {t}% of the population in {year}", ctx, 2 if t == 50 else 1)
        if have(MOB):
            t = first_crossing(series(MOB), year, (100,))
            if t and not printed_clash(g(MOB, year - 1), t):
                v = g(MOB, year)
                lead = (f"World Bank data show that {the} had {v:.1f} mobile subscriptions per 100 people in {year}, "
                        f"the first year the figure reached 100.")
                ctx = [(MOB, f"The figure had been {g(MOB, year - 1):.1f} in {year - 1}.")] if g(MOB, year - 1) is not None else []
                add("digital-milestone", "mobile-milestone", "technology", MOB, lead,
                    f"Mobile subscriptions in {the} outnumber people in {year}", ctx)

        # electricity access
        if have(ELEC):
            t = first_crossing(series(ELEC), year, (50, 90, 99))
            if t and not printed_clash(g(ELEC, year - 1), t):
                v = g(ELEC, year)
                lead = (f"World Bank data show that {v:.1f}% of {pos} population had access to electricity in "
                        f"{year}, the first year the share reached {t}%.")
                ctx = [(ELEC, f"The share had been {g(ELEC, year - 1):.1f}% in {year - 1}.")] if g(ELEC, year - 1) is not None else []
                add("electricity-access", "electricity-milestone", "infrastructure", ELEC, lead,
                    f"Electricity access in {the} reaches {v:.1f}% of people in {year}", ctx, 2 if t == 50 else 1)

        # port traffic
        now, before = g(PORT, year), g(PORT, year - 1)
        if have(PORT) and now is not None and now >= 1e6:
            shown = lambda v: f"{v / 1e6:.1f} million"  # noqa: E731
            change = pct_change(now, before, shown)
            t = first_crossing(series(PORT), year, (1e6, 1e7))
            if change is not None and abs(change) >= 20:
                lead = (f"World Bank data show that container port traffic in {the} "
                        f"{'rose' if change > 0 else 'fell'} {abs(change):.0f}% in {year}, from "
                        f"{count(before, 'TEU')} in {year - 1} to {count(now, 'TEU')}.")
                head = f"Container traffic at {pos} ports {'rises' if change > 0 else 'falls'} {abs(change):.0f}% in {year}"
                flags = []
                if g(PORT, year + 1) is not None and reverses(now, before, g(PORT, year + 1), 0) and abs(change) >= 20:
                    flags.append("port traffic change reverses the following year")
                add("port-traffic", f"port-{'up' if change > 0 else 'down'}", "infrastructure", PORT, lead, head,
                    [], 2 if abs(change) >= 40 else 1, flags)
            if t and count(now, 'TEU') != count(t, 'TEU') and (before is None or count(before, 'TEU') != count(t, 'TEU')):
                lead = (f"World Bank data show that container port traffic in {the} reached {count(now, 'TEU')} in "
                        f"{year}, the first year above {count(t, 'TEU')} in the series.")
                add("port-traffic", "port-milestone", "infrastructure", PORT, lead,
                    f"{pos} container ports handle {count(now, 'TEU')} in {year}", [], 2 if t == 1e7 else 1)
            if "port-traffic" in cands and before is not None and before > 0:
                cands["port-traffic"]["ctx"].append((PORT, f"Traffic had been {count(before, 'TEU')} in {year - 1}."))

        # air traffic
        now, before = g(AIR, year), g(AIR, year - 1)
        if have(AIR) and now is not None and before is not None and max(now, before) >= 1e6:
            change = pct_change(now, before, lambda v: f"{v / 1e6:.1f} million")
            if change is not None and abs(change) >= 25:
                lead = (f"World Bank data show that airlines registered in {the} carried {count(now, 'passengers')} "
                        f"in {year}, {'up' if change > 0 else 'down'} {abs(change):.0f}% from "
                        f"{count(before, 'passengers')} in {year - 1}.")
                head = f"Air passengers carried by {pos} airlines {'rise' if change > 0 else 'fall'} {abs(change):.0f}% in {year}"
                ctx = [(AIR, f"Airlines had carried {count(g(AIR, year - 2), 'passengers')} in {year - 2}.")] if g(AIR, year - 2) else []
                flags = ["air traffic change reverses the following year"] if reverses(now, before, g(AIR, year + 1), 0) and \
                    abs((g(AIR, year + 1) or now) - now) >= 0.2 * now else []
                add("air-traffic", f"air-{'up' if change > 0 else 'down'}", "infrastructure", AIR, lead, head, ctx,
                    2 if abs(change) >= 50 else 1, flags)

        # cereal output
        now, before = g(CEREAL, year), g(CEREAL, year - 1)
        if have(CEREAL) and now is not None and before is not None and max(now, before) >= 1e6:
            change = pct_change(now, before, lambda v: f"{v / 1e6:.1f} million")
            if change is not None and abs(change) >= 25:
                lead = (f"World Bank data show that {pos} cereal production {'rose' if change > 0 else 'fell'} "
                        f"{abs(change):.0f}% in {year}, from {count(before, 'tonnes')} in {year - 1} to "
                        f"{count(now, 'tonnes')}.")
                head = f"Cereal harvest in {the} {'rises' if change > 0 else 'falls'} {abs(change):.0f}% in {year}"
                ctx = [(CEREAL, f"Production had been {count(g(CEREAL, year - 2), 'tonnes')} in {year - 2}.")] \
                    if g(CEREAL, year - 2) else []
                flags = ["harvest change reverses the following year"] if g(CEREAL, year + 1) is not None and \
                    reverses(now, before, g(CEREAL, year + 1), 0) and \
                    abs(g(CEREAL, year + 1) - now) >= 0.2 * now else []
                add("cereal-output", f"cereal-{'up' if change > 0 else 'down'}", "commodities", CEREAL, lead, head,
                    ctx, 2 if abs(change) >= 40 else 1, flags)

        for family, c in cands.items():
            sources, sids = [], {}

            def cite(indicator):
                if indicator not in sids:
                    sids[indicator] = f"S{len(sids) + 1}"
                    sources.append(wdi.source(sids[indicator], indicator, iso2))
                return sids[indicator]

            facts, seen = [], set()
            for ind, text in c["leads"]:
                if text not in seen:  # the same sentence can come from two triggers; state it once
                    seen.add(text)
                    facts.append(fact(f"F{len(facts) + 1}", text, cite(ind)))
            for cind, text in [x for x in c["ctx"] if x[1] not in seen][:2]:
                seen.add(text)
                facts.append(fact(f"F{len(facts) + 1}", text, cite(cind), "context"))
            macro = wdi.macro_fact(f"F{len(facts) + 1}", "SX", iso2, name, year)
            # inflation or growth that prints as 0.0% / -0.0% may be missing data, so the macro fact is left out
            if macro and not re.search(r"(?<![\d.])-?0\.0%", macro["text"]):
                macro["source"] = cite(GDP)
                facts.append(macro)
            n_ctx = sum(f["kind"] == "context" for f in facts)
            head = c["head"]
            if n_ctx < 2 or len(head) > 120:
                continue
            head = head[0].upper() + head[1:]
            rec = record(event_id=f"wdi-{family}-{iso2}-{year}", day=f"{year}-12-31", precision="year",
                         theme=c["theme"], event_type=c["type"], country=iso2, facts=facts, sources=sources,
                         headline=head, assets=[f"macro:{iso2}:gdp", f"macro:{iso2}:cpi"],
                         dedupe_terms=[name, family.split("-")[0]], confidence="high", importance=c["imp"])
            rec["dedup_keys"] = [f"{family}|{iso2}|{year}"]
            rec["related_keys"] = []
            if c["flags"]:
                rec["review_flags"] = sorted(set(c["flags"]))
            out.append(rec)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/development-2000-2025.jsonl.gz")
    args = parser.parse_args()
    wdi = DevWDI()
    stress = stress_keys(POOL)
    rows = []
    for iso2, info in sorted(countries().items()):
        if info["region"] and iso2 not in {"TW", "XM"}:
            rows += build_country(wdi, info, args.start, args.end, stress)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}; unavailable: {wdi.missing or 'none'}")


if __name__ == "__main__":
    main()
