"""Coverage audit for 2016-2026 across the published archive, v3 historical articles and the Azure queue.

Read-only. Writes data/coverage/backfill-2016-audit.json. Topic classes are keyword heuristics on headlines and are
for finding gaps only, never for counting verified articles.
"""
import collections
import glob
import gzip
import json
import re
import subprocess

FRONT = "../investedia-frontend/assets/globe/library-index/"
TOPICS = {
    "earnings": r"\b(earnings|profit|revenue|quarterly results|net income|loss widens|guidance)\b",
    "m&a": r"\b(acqui|merger|takeover|buyout|to buy|agrees to buy|deal for)\w*",
    "ipo": r"\b(ipo|listing debut|initial public offering|goes public|lists on)\b",
    "bankruptcy": r"\b(bankrupt|insolven|chapter 11|administration|liquidat|default)\w*",
    "investment": r"\b(invest|plant|factory|expansion|capex)\w*",
    "central_bank": r"\b(central bank|rate (cut|hike|decision)|interest rate|monetary policy|fed |ecb|boe|rbi|pboc)\b",
    "macro_release": r"\b(gdp|inflation|cpi|unemployment|jobless|trade (surplus|deficit)|pmi)\b",
    "crisis": r"\b(crisis|crash|bailout|collapse|contagion)\b",
    "infrastructure": r"\b(port|railway|rail|bridge|airport|highway|pipeline|dam|metro|data cent)\w*",
    "energy": r"\b(oil|gas|lng|solar|wind|nuclear|power plant|coal|refinery|hydro|opec)\w*",
    "trade_policy": r"\b(tariff|trade (deal|agreement|pact|war)|free trade|wto)\b",
    "sanctions": r"\bsanction\w*",
    "elections": r"\b(election|vote|referendum|polls?)\b",
}
TOP = {k: re.compile(v, re.I) for k, v in TOPICS.items()}


def load_archive():
    rows = []
    for p in sorted(glob.glob(FRONT + "all-*.json")):
        rows += json.load(open(p))
    return rows


def main():
    arch = load_archive()
    seen = set()
    by_year, by_ym, by_year_region, by_year_country, by_year_topic, by_year_cat = (
        collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter(),
        collections.Counter(), collections.Counter())
    for r in arch:
        if r["id"] in seen or not r.get("t"):
            continue
        seen.add(r["id"])
        y, ym = r["t"][:4], r["t"][:7]
        by_year[y] += 1
        by_ym[ym] += 1
        by_year_region[(y, r.get("g", "?"))] += 1
        by_year_country[(y, r.get("n", "?"))] += 1
        by_year_cat[(y, r.get("c", "?"))] += 1
        for k, rx in TOP.items():
            if rx.search(r.get("h", "")):
                by_year_topic[(y, k)] += 1
    countries = sorted({c for (_, c) in by_year_country})
    years = [str(y) for y in range(2016, 2027)]
    # Azure queue and v3 articles (annual-data events) by year
    az = collections.Counter()
    out = subprocess.run(["git", "ls-tree", "--name-only", "origin/codex/azure-historical-expansion",
                          "data/historical/v3/packets/"], capture_output=True, text=True).stdout.split()
    for path in out:
        if not path.endswith(".jsonl.gz"):
            continue
        raw = subprocess.run(["git", "show", f"origin/codex/azure-historical-expansion:{path}"], capture_output=True).stdout
        for line in gzip.decompress(raw).decode().splitlines():
            r = json.loads(line)
            az[r.get("date", "")[:4]] += 1
    v3 = collections.Counter()
    for p in glob.glob("data/historical/v3/articles/*.jsonl.gz"):
        for line in gzip.open(p, "rt"):
            v3[json.loads(line).get("date", "")[:4]] += 1
    months = [f"{y}-{m:02d}" for y in years for m in range(1, 13) if f"{y}-{m:02d}" <= "2026-12"]
    med = sorted(by_ym[m] for m in months)[len(months) // 2]
    report = {
        "archive_unique_articles": len(seen),
        "by_year": {y: by_year[y] for y in years},
        "thin_months": {m: by_ym[m] for m in months if by_ym[m] < med * 0.35},
        "median_month": med,
        "by_year_region": {y: {g: by_year_region[(y, g)] for g in "na eu asia af me latam oc".split()} for y in years},
        "by_year_category": {y: {c: n for (yy, c), n in by_year_cat.items() if yy == y} for y in years},
        "by_year_topic": {y: {k: by_year_topic[(y, k)] for k in TOPICS} for y in years},
        "countries_thin_by_year": {y: sorted(c for c in countries if by_year_country[(y, c)] < 5) for y in years},
        "country_totals": dict(collections.Counter({c: sum(by_year_country[(y, c)] for y in years) for c in countries}).most_common()),
        "azure_queue_by_year": {y: az.get(y, 0) for y in years},
        "v3_articles_by_year": {y: v3.get(y, 0) for y in years},
    }
    json.dump(report, open("data/coverage/backfill-2016-audit.json", "w"), indent=1)
    print(json.dumps({k: report[k] for k in ("archive_unique_articles", "by_year", "median_month", "azure_queue_by_year", "v3_articles_by_year")}))
    print("thin months:", report["thin_months"])
    for y in years:
        print(y, report["by_year_topic"][y], "thin countries:", len(report["countries_thin_by_year"][y]))


if __name__ == "__main__":
    main()
