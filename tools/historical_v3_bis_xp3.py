"""BIS banking, debt-securities, government-credit and credit-gap events (2000-2015).

Experiment 3 of the BIS builders. Uses BIS datasets the earlier builders
(historical_v3_bis.py, historical_v3_bis_more.py on origin/codex-exp) did not:

* WS_LBS_D_PUB  locational banking statistics: cross-border claims on, and
  liabilities to, residents of a country (all BIS-reporting banks).
* WS_CBS_PUB    consolidated banking statistics: total claims of domestic banks
  of BIS-reporting countries on a country (immediate counterparty basis).
* WS_DEBT_SEC2_PUB international debt securities outstanding, by issuer residence.
* WS_TC         credit to the general government (nominal value, % of GDP).
* WS_CREDIT_GAPS credit-to-GDP gap (actual minus HP trend).
* WS_GLI        US dollar credit to non-banks, by borrower country.

Event rules (fixed thresholds, plus "unusual for this country"):
* change families: year-on-year change >= threshold, >= 2x the median absolute
  year-on-year change of the same series, absolute change >= USD 1 billion for
  USD series, no series break (OBS_STATUS B) inside the comparison window, a
  12-month cooldown per series.
* milestone families: first quarter in the BIS series at or above a round
  level, with at least four earlier quarters below it.
* credit gap: first quarter above 10 percentage points after at least eight
  quarters at or below 10.
Missing observations are skipped (never treated as zero); percentage changes
use unrounded values. Regional aggregates and the euro area are excluded.
Per country and family at most MAX_PER_COUNTRY_FAMILY events; within a
"group" (eg bank claims from LBS and CBS) at most one event per country-year.

    HISTORICAL_V3_CACHE=/path/to/cache python tools/historical_v3_bis_xp3.py \
        --existing existing.json --out data/historical/v3/candidates/bis-xp3-2000-2015.jsonl.gz
"""
from __future__ import annotations

import argparse
import calendar
import csv
import io
import json
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from historical_v3_common import ROOT, countries, fact, fetch, possessive, record, source, with_article, write_jsonl

TERMS = "https://www.bis.org/about/legal/permitted-use-statistics"
API = "https://stats.bis.org/api/v1/data"
WINDOW = "endPeriod=2016-Q4&format=csv"  # full history: "first in series" claims need it
FIRST, LAST = 2000, 2015
MAX_PER_COUNTRY_FAMILY = 6
EXCLUDED_AREAS = {"XM"}  # euro area aggregate


@dataclass(frozen=True)
class Family:
    family: str
    flow: str
    key: str
    area: str
    page: str
    label: str            # "{c}" is the country name with article
    kind: str             # change | milestone | gap
    unit: str             # usd_m | usd_b | pct_gdp
    threshold: float = 0  # % change (usd) or pp change (pct_gdp)
    milestones: tuple = ()
    group: str = ""
    theme: str = "economic-crisis"
    related: tuple = ()   # existing event_type prefixes treated as same series family
    extra: dict = field(default_factory=dict)


FAMILIES = (
    Family("cross-border-claims", "WS_LBS_D_PUB", "Q.S.C.A.TO1.A.5J.A.5A.A..N", "L_CP_COUNTRY", "LBS",
           "cross-border claims of BIS-reporting banks on residents of {c}", "change", "usd_m", 30,
           group="bank-claims", related=("external-debt",)),
    Family("cross-border-liabilities", "WS_LBS_D_PUB", "Q.S.L.A.TO1.A.5J.A.5A.A..N", "L_CP_COUNTRY", "LBS",
           "cross-border liabilities of BIS-reporting banks to residents of {c}", "change", "usd_m", 30,
           group="bank-liabilities"),
    Family("consolidated-bank-claims", "WS_CBS_PUB", "Q.S.5A.4R.F.C.A.A.TO1.A.", "L_CP_COUNTRY", "CBS",
           "consolidated claims of BIS-reporting countries' domestic banks on {c}", "change", "usd_m", 30,
           group="bank-claims", related=("external-debt",)),
    Family("intl-debt-securities", "WS_DEBT_SEC2_PUB", "Q..3P.1.1.C.A.A.TO1.A.A.A.A.A.I", "ISSUER_RES", "DSS",
           "international debt securities outstanding issued by residents of {c}", "change", "usd_m", 25,
           group="intl-debt-securities", related=("external-debt",)),
    Family("intl-debt-securities-milestone", "WS_DEBT_SEC2_PUB", "Q..3P.1.1.C.A.A.TO1.A.A.A.A.A.I", "ISSUER_RES",
           "DSS", "international debt securities outstanding issued by residents of {c}", "milestone", "usd_m",
           milestones=(10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000),
           group="intl-debt-securities", related=("external-debt",)),
    *(Family(f"intl-debt-securities-{slug}", "WS_DEBT_SEC2_PUB", f"Q..3P.{code}.1.C.A.A.TO1.A.A.A.A.A.I",
             "ISSUER_RES", "DSS", f"international debt securities outstanding issued by {who} resident in {{c}}",
             "change", "usd_m", 25, group=f"intl-debt-securities-{slug}", related=("external-debt",))
      for slug, code, who in (("government", "2", "the general government"),
                              ("financial", "B", "financial corporations"),
                              ("nonfinancial", "J", "non-financial corporations"))),
    Family("private-credit", "WS_TC", "Q..P.A.M.770.A", "BORROWERS_CTY", "TOTAL_CREDIT",
           "credit to the private non-financial sector", "change", "pct_gdp", 8,
           group="private-credit", related=("credit-boom", "household-credit", "corporate-credit")),
    Family("government-credit", "WS_TC", "Q..G.A.N.770.A", "BORROWERS_CTY", "TOTAL_CREDIT",
           "credit to the general government at nominal value", "change", "pct_gdp", 8,
           group="government-credit", related=("gov-debt", "debt-jump")),
    Family("government-credit-milestone", "WS_TC", "Q..G.A.N.770.A", "BORROWERS_CTY", "TOTAL_CREDIT",
           "credit to the general government at nominal value", "milestone", "pct_gdp",
           milestones=(60, 90, 100, 150, 200), group="government-credit", related=("gov-debt", "debt-jump")),
    Family("credit-gap", "WS_CREDIT_GAP", "Q..P.A.C", "BORROWERS_CTY", "CREDIT_GAPS",
           "credit-to-GDP gap for the private non-financial sector", "gap", "pp",
           group="credit-gap", related=("credit-boom", "household-credit", "corporate-credit")),
    Family("usd-credit-nonbanks", "WS_GLI", "Q.USD..N.A.I.B.USD", "BORROWERS_CTY", "GLI",
           "US dollar credit to non-banks in {c}", "change", "usd_m", 30,
           group="usd-credit", related=("external-debt",)),
)
GAP_RATIO_KEY = "Q..P.A.A"


def qindex(period):
    year, q = period.split("-Q")
    return int(year) * 4 + int(q) - 1


def qlabel(index):
    return f"Q{index % 4 + 1} {index // 4}"


def qday(index):
    year, month = index // 4, (index % 4) * 3 + 3
    return f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def load(flow, key, area_field, geographies):
    url = f"{API}/{flow}/{key}?{WINDOW}"
    text, sha, retrieved = fetch(url)
    series = defaultdict(dict)
    breaks = defaultdict(set)
    for row in csv.DictReader(io.StringIO(text)):
        iso2 = row[area_field]
        if iso2 in EXCLUDED_AREAS or iso2 not in geographies or not geographies[iso2]["region"]:
            continue
        if row.get("FREQ") != "Q" or row.get("OBS_VALUE", "") in ("", "NaN"):
            continue  # missing, not zero
        status = row.get("OBS_STATUS", "A")
        if status not in ("A", "B") or row.get("OBS_CONF", "F") not in ("F", ""):
            continue
        index = qindex(row["TIME_PERIOD"])
        value = float(row["OBS_VALUE"])
        if index in series[iso2] and series[iso2][index] != value:
            raise ValueError(f"{flow}: conflicting observation {iso2} {row['TIME_PERIOD']}")
        series[iso2][index] = value
        if status == "B":
            breaks[iso2].add(index)
    if not series:
        raise ValueError(f"{flow}: no observations matched {key}")
    return series, breaks, (url, sha, retrieved)


def money(value, unit):
    billions = value / 1000 if unit == "usd_m" else value
    return f"USD {billions:,.2f} billion"


def level(value, unit):
    if unit in ("usd_m", "usd_b"):
        return money(value, unit)
    if unit == "pct_gdp":
        return f"{value:,.1f}% of GDP"
    return f"{value:,.1f} percentage points"


def citation(fam, prov):
    url, sha, retrieved = prov
    name = f"Bank for International Settlements, {fam.flow}"
    return source("S1", name, f"https://data.bis.org/topics/{fam.page}", "B", "BIS terms of permitted use",
                  name, sha, retrieved, api=url, terms=TERMS,
                  reuse_conditions="No additional charge attributable to BIS statistics")


def changes(points):
    return {i: v - points[i - 4] for i, v in points.items() if i - 4 in points}


def events_change(fam, points, brk):
    usd = fam.unit.startswith("usd")
    hist = []
    for i, v in points.items():
        prev = points.get(i - 4)
        if prev is None or (usd and prev <= 0):
            continue
        hist.append(abs(v / prev - 1) * 100 if usd else abs(v - prev))
    if len(hist) < 8:
        return
    typical = statistics.median(hist)
    last = -100
    for i in sorted(points):
        if not FIRST <= i // 4 <= LAST or i - last < 4:
            continue
        v, prev = points[i], points.get(i - 4)
        if prev is None or any(j in brk for j in range(i - 3, i + 1)):
            continue
        if usd:
            if prev <= 0:
                continue
            move = (v / prev - 1) * 100
            absolute = (v - prev) * (1 if fam.unit == "usd_m" else 1000)
            if abs(absolute) < 1000:
                continue
        else:
            move = v - prev
        if abs(move) < fam.threshold or abs(move) < 2 * typical:
            continue
        last = i
        yield i, {"move": move, "value": v, "prev": prev, "typical": typical, "n": len(hist)}


def events_milestone(fam, points, brk):
    ordered = sorted(points)
    start = ordered[0]
    for i in ordered:
        prev = points.get(i - 1)
        if prev is None or not FIRST <= i // 4 <= LAST or i - 1 in brk or i in brk:
            continue
        crossed = [m for m in fam.milestones if prev < m <= points[i] and max(
            points[j] for j in ordered if j < i) < m]
        if not crossed or i - start < 4:
            continue
        yield i, {"milestone": max(crossed), "value": points[i], "prev": prev, "start": start}


def events_gap(fam, points, brk):
    for i in sorted(points):
        if not FIRST <= i // 4 <= LAST or points[i] <= 10:
            continue
        window = [points.get(i - k) for k in range(1, 9)]
        if any(w is None or w > 10 for w in window):
            continue
        earlier = [j for j in points if j < i and points[j] > 10]
        yield i, {"value": points[i], "prev": window[0], "last_above": max(earlier) if earlier else None,
                  "start": min(points)}


def build(fam, info, i, ev, prov, gap_ratio=None):
    iso2, name = info["iso2"], info["name"]
    label = fam.label.format(c=with_article(name))
    owner = "" if "{c}" in fam.label else possessive(name) + " "
    subject = (owner + label)
    plural = any(w in label.split(" outstanding")[0].split(" of ")[0].split(" to ")[0]
                 for w in ("claims", "liabilities", "securities"))
    was = "were" if plural else "was"
    Subject = subject[0].upper() + subject[1:]
    period, unit = qlabel(i), fam.unit
    day = qday(i)
    facts = []
    if fam.kind == "change":
        move = ev["move"]
        verb = "rose" if move > 0 else "fell"
        mag = f"{abs(move):.1f}%" if unit.startswith("usd") else f"{abs(move):.1f} percentage points"
        facts.append(fact("F1", f"BIS data show that {subject} {verb} by {mag} over the year to "
                          f"{level(ev['value'], unit)} in {period}.", "S1"))
        facts.append(fact("F2", f"{Subject} {was} {level(ev['prev'], unit)} in {qlabel(i - 4)}.", "S1", "context"))
        direction = "rise" if move > 0 else "fall"
        short = {"cross-border-claims": "Cross-border bank claims on {n}",
                 "cross-border-liabilities": "Cross-border bank liabilities to {n}",
                 "consolidated-bank-claims": "Foreign banks' claims on {n}",
                 "intl-debt-securities": "{p} international debt securities",
                 "intl-debt-securities-government": "{p} government international debt securities",
                 "intl-debt-securities-financial": "{p} financial-sector international debt securities",
                 "intl-debt-securities-nonfinancial": "{p} corporate international debt securities",
                 "private-credit": "{p} private credit-to-GDP ratio",
                 "government-credit": "{p} government credit-to-GDP ratio",
                 "usd-credit-nonbanks": "US dollar credit to {n} non-banks"}[fam.family]
        headline = short.format(n=with_article(name), p=possessive(name)) + \
            f" {'rise' if move > 0 else 'fall'}{'' if short.endswith(('securities', 'claims on {n}', 'liabilities to {n}', 'Foreign banks\' claims on {n}')) else 's'} " \
            f"{mag.replace(' percentage points', ' points')} in year to {period}"
        if short.startswith("US dollar credit to"):
            headline = headline.replace(f"to {with_article(name)} non-banks", f"to non-banks in {with_article(name)}")
        event_type = f"{fam.family}-{direction}"
    elif fam.kind == "milestone":
        m = ev["milestone"]
        mtxt = level(m, unit).replace(".00 billion", " billion").replace(".0% of GDP", "% of GDP")
        facts.append(fact("F1", f"BIS data show that {subject} reached {level(ev['value'], unit)} in {period}, "
                          f"the first quarter at or above {mtxt} in the BIS series, which begins in "
                          f"{qlabel(ev['start'])}.", "S1"))
        facts.append(fact("F2", f"{Subject} {was} {level(ev['prev'], unit)} in {qlabel(i - 1)}.", "S1", "context"))
        what = "international debt securities" if unit == "usd_m" else "government credit"
        headline = f"{possessive(name)} {what} {'pass' if unit == 'usd_m' else 'passes'} {mtxt} for first time in {period}"
        event_type = fam.family
    else:  # gap
        facts.append(fact("F1", f"BIS data show that {possessive(name)} {label} rose to "
                          f"{ev['value']:.1f} percentage points in {period}, above 10 points after at least "
                          f"eight quarters at or below that level.", "S1"))
        facts.append(fact("F2", f"The gap was {ev['prev']:.1f} percentage points in {qlabel(i - 1)}.", "S1",
                          "context"))
        if gap_ratio is not None:
            facts.append(fact("F3", f"BIS data put {possessive(name)} private non-financial sector "
                              f"credit-to-GDP ratio at {gap_ratio:.1f}% in {period}.", "S1", "context"))
        if ev["last_above"] is not None:
            facts.append(fact("F4", f"The gap was last above 10 percentage points in {qlabel(ev['last_above'])}.",
                              "S1", "context"))
        else:
            facts.append(fact("F4", f"It was the first quarter above 10 percentage points in the BIS series, "
                              f"which begins in {qlabel(ev['start'])}.", "S1", "context"))
        headline = f"{possessive(name)} credit-to-GDP gap tops 10 points in {period}"
        event_type = "credit-gap-above-10"
    headline = headline[0].upper() + headline[1:]
    if not 20 <= len(headline) <= 120:
        return None
    event_id = f"bis-xp3-{fam.family}-{iso2}-{day[:7]}"
    rec = record(event_id=event_id, day=day, precision="month", theme=fam.theme, event_type=event_type,
                 country=iso2, facts=facts, sources=[citation(fam, prov)], headline=headline,
                 dedupe_terms=[name, label.format(c=name) if "{c}" in fam.label else label])
    rec["dedup_keys"] = [f"bis-xp3|{fam.family}|{iso2}|{day[:7]}"]
    rec["series_family"] = fam.group
    big = ev.get("move")
    if big is not None and abs(big) >= (100 if unit.startswith("usd") else 20):
        rec["review_flags"] = ["check unusually large movement for a source series break"]
    return rec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/historical/v3/candidates/bis-xp3-2000-2015.jsonl.gz")
    parser.add_argument("--existing", required=True,
                        help="JSON with ids, keys, cyt [[country, year, event_type, n]] and art {iso2: n}")
    args = parser.parse_args()
    geographies = countries()
    existing = json.loads(open(args.existing).read())
    ids, keys = set(existing["ids"]), set(existing["keys"])
    cyt = defaultdict(set)
    for c, y, et, _ in existing["cyt"]:
        cyt[(c, y)].add(et)
    articles = Counter(existing["art"])

    loaded = {}
    rows, near = [], []
    stats = Counter()
    for fam in FAMILIES:
        if (fam.flow, fam.key) not in loaded:
            loaded[(fam.flow, fam.key)] = load(fam.flow, fam.key, fam.area, geographies)
        series, breaks, prov = loaded[(fam.flow, fam.key)]
        ratio = load(fam.flow, GAP_RATIO_KEY, fam.area, geographies)[0] if fam.kind == "gap" else {}
        finder = {"change": events_change, "milestone": events_milestone, "gap": events_gap}[fam.kind]
        for iso2, points in sorted(series.items()):
            per_country = []
            for i, ev in finder(fam, points, breaks[iso2]):
                rec = build(fam, geographies[iso2], i, ev, prov, ratio.get(iso2, {}).get(i))
                if rec:
                    rec["_score"] = abs(ev.get("move", 0)) / (ev.get("typical") or 1)
                    per_country.append(rec)
            # cap: keep the most unusual events for this country and family
            per_country.sort(key=lambda r: -r["_score"])
            for rec in per_country[:MAX_PER_COUNTRY_FAMILY]:
                rows.append((fam, rec))
            stats["capped"] += max(0, len(per_country) - MAX_PER_COUNTRY_FAMILY)

    # dedupe and grouping: one event per country, year and series group
    seen_group = set()
    order = sorted(rows, key=lambda fr: (articles[fr[1]["countries"][0]], -fr[1]["_score"], fr[1]["event_id"]))
    out = []
    for fam, rec in order:
        rec.pop("_score")
        c, y = rec["countries"][0], rec["date"][:4]
        if rec["event_id"] in ids or set(rec["dedup_keys"]) & keys:
            stats["exact-duplicate"] += 1
            continue
        reason = None
        if (c, y, fam.group) in seen_group:
            reason = f"same country, year and series group ({fam.group}) as another bis-xp3 record"
        else:
            clash = sorted(et for et in cyt[(c, y)] if any(et.startswith(p) for p in fam.related))
            if clash:
                reason = f"existing record for same country and year in related family: {', '.join(clash)}"
        if reason:
            rec["near_duplicate_reason"] = reason
            near.append(rec)
            continue
        seen_group.add((c, y, fam.group))
        out.append(rec)
    out.sort(key=lambda r: (r["date"], r["event_id"]))
    near.sort(key=lambda r: (r["date"], r["event_id"]))
    write_jsonl(ROOT / args.out, out)
    if near:
        write_jsonl(ROOT / args.out.replace(".jsonl.gz", "-near-duplicates.jsonl.gz"), near)
    print(json.dumps({"candidates": len(out), "near_duplicates": len(near), **stats,
                      "by_type": Counter(r["event_type"] for r in out)}, indent=1))


if __name__ == "__main__":
    main()
