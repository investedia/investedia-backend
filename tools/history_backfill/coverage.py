"""Coverage analysis of the published History set (no model calls, read-only).

Counts the published historical articles by year, decade, country, region and
event family, compares them with economic weight (World Bank GDP, CC BY 4.0)
and with reference events, and writes coverage.json and COVERAGE.md.

Reference events come from three places:
* the six editorial periods in the frontend search code (assets/js/search-intent.js);
* country-year stress episodes already computed in the backend candidate files
  (tools/historical_v3_crises.py output: GDP fall >= 3%, inflation >= 20% or
  currency weaker by >= 30%). Some of those series are licence-held for
  publication, so they are used here only to locate gaps;
* tools/history_backfill/reference_events_candidates.json: added public
  knowledge, every row marked "candidate - needs source verification".

    python tools/history_backfill/coverage.py --frontend ../investedia-frontend \
        --stress data/historical/v3/candidates/crises.jsonl.gz --out OUT_DIR
"""
from __future__ import annotations

import argparse
import glob
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import hb_common as H

HERE = Path(__file__).resolve().parent
GDP_URL = ("https://api.worldbank.org/v2/country/all/indicator/NY.GDP.MKTP.CD"
           "?date=2000:2025&format=json&per_page=20000")
GDP_WEIGHT = 0.7          # expected share = 0.7 x GDP share + 0.3 x equal share
MACRO_FAMILIES = {"crisis", "default-bankruptcy", "monetary-policy", "markets-fx-commodities", "regulation-reform"}


def load_published(frontend):
    rows = []
    for f in sorted(glob.glob(str(Path(frontend) / "assets/history/articles/*.json"))):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        rows += data["rows"] if isinstance(data, dict) else data
    return rows


def load_periods(frontend):
    """The six editorial periods used by Search (owner-approved)."""
    path = Path(frontend) / "assets/js/search-intent.js"
    out = []
    if not path.exists():
        return out
    for m in re.finditer(r"\{id:'([^']+)', title:'([^']+)', from:'(\d{4}-\d{2}-\d{2})', to:([^,]+),", path.read_text()):
        to = m.group(4).strip()
        to = to.strip("'") if to.startswith("'") else f"{H.YEAR_MAX + 1}-12-31"
        out.append({"id": m.group(1), "title": m.group(2), "from": m.group(3), "to": to})
    return out


def load_gdp(table):
    """{iso2: {year: gdp_usd}} for countries on the Globe list (World Bank WDI, CC BY 4.0)."""
    body, sha, when = H.fetch(GDP_URL, max_age_days=30)
    data = json.loads(body)[1]
    iso3_to_2 = {v["iso3"]: k for k, v in table.items()}
    gdp = defaultdict(dict)
    for row in data:
        iso2 = iso3_to_2.get(row["countryiso3code"])
        if iso2 and row["value"]:
            gdp[iso2][int(row["date"])] = float(row["value"])
    return gdp, {"url": GDP_URL, "sha256": sha, "retrieved_at": when, "series": "NY.GDP.MKTP.CD",
                 "licence": "CC BY 4.0", "attribution": "World Bank, World Development Indicators"}


def article_countries(r):
    return [c for c in (r.get("countries") or []) if isinstance(c, str) and len(c) == 2] or ["--"]


def analyse(rows, table, gdp, periods, stress, curated):
    years = Counter(r["date"][:4] for r in rows)
    span = [str(y) for y in range(H.YEAR_MIN, H.YEAR_MAX + 1)]
    target = round(sum(years[y] for y in span) / len(span), 1)
    by_year = [{"year": int(y), "articles": years[y], "target": target,
                "deficit": max(0, round(target - years[y])), "gap": round(max(0.0, 1 - years[y] / target), 3)}
               for y in span + ["2026"]]
    decades = Counter(H.decade(r["date"][:4]) for r in rows)
    fam = Counter(H.family(r["event_type"]) for r in rows)
    fam_dec = defaultdict(Counter)
    for r in rows:
        fam_dec[H.decade(r["date"][:4])][H.family(r["event_type"])] += 1
    types_by_family = defaultdict(Counter)
    for r in rows:
        types_by_family[H.family(r["event_type"])][r["event_type"]] += 1
    regions = Counter((r.get("location") or {}).get("region") or "none" for r in rows)

    # country x decade, against GDP-weighted expectation
    cy = defaultdict(Counter)        # country -> year -> articles
    cy_macro = defaultdict(Counter)
    for r in rows:
        y = int(r["date"][:4])
        for c in article_countries(r):
            cy[c][y] += 1
            if H.family(r["event_type"]) in MACRO_FAMILIES:
                cy_macro[c][y] += 1
    dec_years = {"2000s": range(2000, 2010), "2010s": range(2010, 2020), "2020s": range(2020, 2026)}
    gdp_countries = [c for c in table if gdp.get(c) and table[c]["region"]]
    country_decade = {}
    for dname, yrs in dec_years.items():
        totals = {c: sum(gdp[c].get(y, 0.0) for y in yrs) for c in gdp_countries}
        world = sum(totals.values()) or 1.0
        n = len(gdp_countries)
        dec_articles = sum(cy[c][y] for c in cy if c != "--" for y in yrs)
        for c in gdp_countries:
            share = GDP_WEIGHT * totals[c] / world + (1 - GDP_WEIGHT) / n
            expected = share * dec_articles
            actual = sum(cy[c][y] for y in yrs)
            country_decade.setdefault(c, {})[dname] = {
                "articles": actual, "expected": round(expected, 1), "gdp_share": round(totals[c] / world, 5),
                "gap": round(max(0.0, 1 - actual / expected), 3) if expected else 0.0,
                "deficit": max(0, round(expected - actual))}
    countries_out = []
    for c in gdp_countries:
        tot = sum(cy[c].values())
        exp = sum(v["expected"] for v in country_decade[c].values())
        countries_out.append({"country": c, "name": table[c]["name"], "region": table[c]["region"], "articles": tot,
                              "expected": round(exp, 1), "deficit": max(0, round(exp - tot)),
                              "gap": round(max(0.0, 1 - tot / exp), 3) if exp else 0.0,
                              "by_decade": country_decade[c]})
    countries_out.sort(key=lambda x: -x["deficit"])

    # empty country-years among the 60 largest economies (2000-2025)
    big = sorted(gdp_countries, key=lambda c: -sum(gdp[c].values()))[:60]
    empty_cells = [{"country": c, "name": table[c]["name"], "year": y}
                   for c in big for y in range(H.YEAR_MIN, H.YEAR_MAX + 1) if cy[c][y] == 0]
    thin_macro = [{"country": c, "name": table[c]["name"], "year": y, "articles": cy[c][y]}
                  for c in big for y in range(H.YEAR_MIN, H.YEAR_MAX + 1) if cy_macro[c][y] == 0]

    # reference 1: editorial periods
    eras = []
    for p in periods:
        inside = [r for r in rows if p["from"] <= r["date"] <= p["to"]]
        n_years = max(1, int(p["to"][:4]) - int(p["from"][:4]) + 1)
        f = Counter(H.family(r["event_type"]) for r in inside)
        eras.append({**p, "articles": len(inside), "per_year": round(len(inside) / n_years),
                     "crisis_default": f["crisis"] + f["default-bankruptcy"],
                     "policy": f["monetary-policy"] + f["trade-sanctions-policy"] + f["regulation-reform"],
                     "families": dict(f.most_common())})

    # reference 2: WDI stress episodes (data-derived, internal use only)
    episodes = []
    for s in stress:
        c, y = s["countries"][0], int(s["date"][:4])
        episodes.append({"id": s["event_id"], "country": c, "name": (table.get(c) or {}).get("name", c), "year": y,
                         "event_type": s["event_type"], "headline_seed": s.get("headline_seed"),
                         "articles_country_year": cy[c][y], "macro_articles_country_year": cy_macro[c][y],
                         "covered": cy_macro[c][y] > 0,
                         "weight": round(sum(gdp.get(c, {}).values()) / 1e12, 3)})
    episodes.sort(key=lambda e: (e["covered"], -e["weight"]))

    # reference 3: curated candidates (keyword match in published text, same country, year +-1)
    by_cc_year = defaultdict(list)
    for r in rows:
        for c in article_countries(r):
            by_cc_year[(c, int(r["date"][:4]))].append(r)
    curated_out = []
    for e in curated:
        c, y = e["country"], int(e["date"][:4])
        keys = [H.fold(k) for k in e["keywords"]]
        hits = []
        for yy in (y - 1, y, y + 1):
            for r in by_cc_year[(c, yy)]:
                text = " " + H.fold(r["headline"] + " " + r.get("summary", "")) + " "
                if any((" " + k) in text for k in keys):
                    hits.append({"id": r["id"], "date": r["date"], "headline": r["headline"]})
        curated_out.append({**{k: e[k] for k in ("id", "date", "country", "family", "label", "verification",
                                                  "verify_with")},
                            "covered": bool(hits), "matches": hits[:3],
                            "articles_country_year": cy[c][y]})
    return {
        "totals": {"articles": len(rows), "countries_with_articles": len([c for c in cy if c != "--"]),
                   "articles_without_country": cy["--"] and sum(cy["--"].values()) or 0,
                   "year_target": target, "year_target_rule": f"mean articles per year {H.YEAR_MIN}-{H.YEAR_MAX}"},
        "by_year": by_year,
        "by_decade": dict(sorted(decades.items())),
        "by_region": {H.REGION_NAMES.get(k, k): v for k, v in regions.most_common()},
        "by_family": [{"family": k, "label": H.FAMILY_LABELS[k], "articles": v,
                       "by_decade": {d: fam_dec[d][k] for d in sorted(fam_dec)},
                       "event_types": dict(types_by_family[k].most_common(8))} for k, v in fam.most_common()],
        "by_country": countries_out,
        "empty_country_years_top60": {"count": len(empty_cells), "cells": empty_cells},
        "no_macro_article_country_years_top60": {"count": len(thin_macro)},
        "reference": {"editorial_periods": eras, "stress_episodes": {
            "source": "backend tools/historical_v3_crises.py output (World Bank WDI; inflation and exchange-rate "
                      "series are licence-held for publication, used here only to find gaps)",
            "count": len(episodes), "covered": sum(e["covered"] for e in episodes), "episodes": episodes},
            "curated_candidates": {"count": len(curated_out), "covered": sum(e["covered"] for e in curated_out),
                                   "events": curated_out}},
        "scoring_inputs": {
            "year_counts": {str(r["year"]): r["articles"] for r in by_year},
            "year_target": target,
            "country_decade": {c: {d: {"articles": v["articles"], "expected": v["expected"]} for d, v in dd.items()}
                               for c, dd in country_decade.items()},
            "gdp_musd": {c: {str(y): round(v / 1e6, 1) for y, v in sorted(gdp[c].items())} for c in gdp_countries},
            "stress_country_years": sorted({f"{e['country']}-{e['year']}" for e in episodes}),
            "curated": [{"id": e["id"], "country": e["country"], "date": e["date"], "family": e["family"],
                         "label": e["label"]} for e in curated],
        },
    }


def table_md(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return "\n".join(out)


def write_md(cov, path, meta):
    t = cov["totals"]
    L = [f"# History coverage, {meta['as_of']}",
         "",
         f"Published History set: **{t['articles']:,} articles** ({meta['published_ref']}), "
         f"{t['countries_with_articles']} countries. Read-only analysis; nothing generated, nothing published. "
         "Generated by `tools/history_backfill/coverage.py` (backend branch `claude/history-backfill-queue`).",
         "",
         "Expected coverage per country = 70% world-GDP share (World Bank NY.GDP.MKTP.CD, CC BY 4.0, summed over the "
         "decade) + 30% equal share, times the decade's article total. A country's *gap* is 1 − actual ÷ expected "
         "(0 = at or above expectation). The year target is the mean of 2000–2025.",
         "",
         "## Top gaps", ""]
    yrs = sorted([y for y in cov["by_year"] if y["year"] <= H.YEAR_MAX], key=lambda y: -y["deficit"])[:8]
    L.append("**Years** (furthest below the {:,.0f}-a-year target): ".format(t["year_target"]) +
             ", ".join(f"{y['year']} ({y['articles']:,})" for y in yrs) + ".")
    L.append("")
    top_c = cov["by_country"][:12]
    L.append("**Countries** (largest article deficit against economic weight): " +
             ", ".join(f"{c['name']} ({c['articles']:,} vs {c['expected']:,.0f} expected)" for c in top_c) + ".")
    L.append("")
    small = sorted([f for f in cov["by_family"] if f["family"] != "other"], key=lambda f: f["articles"])[:6]
    L.append("**Event families** (fewest articles): " + ", ".join(f"{f['label']} ({f['articles']:,})" for f in small)
             + ".")
    L.append("")
    se = cov["reference"]["stress_episodes"]
    cu = cov["reference"]["curated_candidates"]
    L.append(f"**Reference events**: {se['count'] - se['covered']} of {se['count']} WDI stress episodes "
             f"(country-years) have no crisis, debt, policy or markets article; {cu['count'] - cu['covered']} of "
             f"{cu['count']} candidate major events (needing verification) have no matching article.")
    L.append("")
    L.append(f"**Empty country-years** among the 60 largest economies, 2000–2025: "
             f"{cov['empty_country_years_top60']['count']} of {60 * (H.YEAR_MAX - H.YEAR_MIN + 1)}.")
    L += ["", "## By year", "",
          table_md(["Year", "Articles", "Target", "Deficit"],
                   [(y["year"], f"{y['articles']:,}", f"{y['target']:,.0f}" if y["year"] <= H.YEAR_MAX else "partial",
                     f"{y['deficit']:,}" if y["year"] <= H.YEAR_MAX else "–") for y in cov["by_year"]]),
          "", "## By decade", "",
          table_md(["Decade", "Articles"], [(k, f"{v:,}") for k, v in cov["by_decade"].items()]),
          "", "## By region", "",
          table_md(["Region", "Articles"], [(k, f"{v:,}") for k, v in cov["by_region"].items()]),
          "", "## By event family", "",
          table_md(["Family", "Articles", "2000s", "2010s", "2020s", "Main event types"],
                   [(f["label"], f"{f['articles']:,}", f["by_decade"].get("2000s", 0), f["by_decade"].get("2010s", 0),
                     f["by_decade"].get("2020s", 0), ", ".join(list(f["event_types"])[:4])) for f in cov["by_family"]]),
          "", "## Countries furthest below expectation (top 40)", "",
          table_md(["Country", "Region", "Articles", "Expected", "Deficit", "Gap", "2000s a/e", "2010s a/e",
                    "2020s a/e"],
                   [(c["name"], H.REGION_NAMES.get(c["region"], c["region"]), f"{c['articles']:,}",
                     f"{c['expected']:,.0f}", f"{c['deficit']:,}", f"{c['gap']:.2f}",
                     *(f"{c['by_decade'][d]['articles']}/{c['by_decade'][d]['expected']:.0f}"
                       for d in ("2000s", "2010s", "2020s"))) for c in cov["by_country"][:40]]),
          "", "## Countries above expectation (top 10)", "",
          table_md(["Country", "Articles", "Expected"],
                   [(c["name"], f"{c['articles']:,}", f"{c['expected']:,.0f}")
                    for c in sorted(cov["by_country"], key=lambda c: c["expected"] - c["articles"])[:10]]),
          "", "## Reference: editorial periods", "",
          table_md(["Period", "Dates", "Articles", "Per year", "Crisis + default", "Policy"],
                   [(p["title"], f"{p['from']} – {p['to']}", f"{p['articles']:,}", f"{p['per_year']:,}",
                     p["crisis_default"], p["policy"]) for p in cov["reference"]["editorial_periods"]]),
          "", "## Reference: WDI stress episodes without a matching article (largest economies first, top 30)", "",
          "Data-derived country-years (GDP fall ≥ 3%, inflation ≥ 20% or currency weaker by ≥ 30%). Inflation and "
          "exchange-rate series are licence-held for publication; used only to locate gaps.", "",
          table_md(["Country", "Year", "Signal", "Articles that year", "Crisis/policy/markets articles"],
                   [(e["name"], e["year"], e["headline_seed"], e["articles_country_year"],
                     e["macro_articles_country_year"]) for e in se["episodes"] if not e["covered"]][:30]),
          "", "## Reference: candidate major events (added public knowledge, need source verification)", "",
          table_md(["Event", "Date", "Country", "Family", "Covered", "Verify with"],
                   [(e["label"], e["date"], e["country"], e["family"], "yes" if e["covered"] else "**no**",
                     e["verify_with"]) for e in cu["events"]]),
          "", "Not investment advice.", ""]
    Path(path).write_text("\n".join(L), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frontend", required=True, help="frontend checkout (published History bundle)")
    ap.add_argument("--stress", nargs="*", default=[], help="crises candidate files (jsonl.gz)")
    ap.add_argument("--curated", default=str(HERE / "reference_events_candidates.json"))
    ap.add_argument("--published-ref", default="frontend origin/main")
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    table = H.countries()
    rows = load_published(a.frontend)
    gdp, gdp_meta = load_gdp(table)
    stress = [s for f in a.stress for s in H.read_jsonl(f)]
    seen, uniq = set(), []
    for s in stress:
        if s["event_id"] not in seen:
            seen.add(s["event_id"])
            uniq.append(s)
    curated = json.loads(Path(a.curated).read_text())["events"]
    cov = analyse(rows, table, gdp, load_periods(a.frontend), uniq, curated)
    cov = {"schema": "investedia.history-coverage/v1", "as_of": a.as_of, "published_ref": a.published_ref,
           "gdp_source": gdp_meta, **cov}
    out = Path(a.out)
    H.write_json(out / "coverage.json", cov)
    write_md(cov, out / "COVERAGE.md", {"as_of": a.as_of, "published_ref": a.published_ref})
    print("articles", cov["totals"]["articles"], "target", cov["totals"]["year_target"])


if __name__ == "__main__":
    main()
