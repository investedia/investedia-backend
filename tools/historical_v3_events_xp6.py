"""Historical EVENT candidates 2000-2015 (xp6): notable central-bank decisions, Paris Club debt treatments and
SEC EDGAR corporate events. Deterministic evidence records (tools/historical_v3_common.py schema); no models,
no Azure, no paid APIs, nothing published.

Parts (run `all`, or one part, then `merge`):

policy   BIS WS_CBPOL daily policy rates (same parsing and exclusions as historical_v3_bis / backfill16_bis_policy:
         instrument switches, euro-area members, money-market areas, steps >= 5pp). Only NOTABLE changes are kept:
         first change after a hold of >= 180 days, a reversal of direction, a new series low/high (or the lowest /
         highest level for >= 5 years), a large step (>= 100bp in advanced economies, >= 200bp elsewhere), or the
         last move of a run of >= 3 same-direction changes (cumulative fact). At most 4 per country per year,
         ranked by that order. Fed and ECB records also cite the decision press release on www.federalreserve.gov
         or www.ecb.europa.eu when its URL resolves and the page states the new rate (decision date recorded).
         BIS terms of permitted use: commercial use allowed with citation (https://data.bis.org/help/legal).
         Fed: US government work, public domain. ECB: reuse permitted with source acknowledged
         (https://www.ecb.europa.eu/services/disclaimer/html/index.en.html).
paris    Paris Club agreement term sheets (clubdeparis.org) 2000-2015. The site's legal notice says contents are
         under "licence ouverte" but also that nothing may be copied or republished without prior authorisation of
         the creditors and the Secretariat: contradictory, so every record goes to the licence-uncertain file.
sec      SEC EDGAR 2001-2015 (US government work, public domain): adapted from backfill16_sec.py with its
         safeguards: Item 1.03 debtor verification (backfill16_bankruptcy_debtor.verify), name in force at the
         filing date with legal form (backfill16_name_at_filing), annual results only from the ORIGINAL annual
         report's own XBRL (backfill16_sec_original.rebuild logic), revenue change >= 25% / net income sign change
         with |NI| >= $50m both years, holds for rises >= 100% or falls >= 60%. 8-K items exist from Aug 2004;
         2001-2004 8-Ks use the old item numbers (2 = acquisition or disposition, 3 = bankruptcy). XBRL begins
         2009, so annual-results events start with FY2009 reports. Foreign private issuers (20-F/40-F, IFRS XBRL)
         included. At most 2 events per company per year and 6 per company in total.
merge    Dedupe against candidates/*, packets/*, backfill16/holds/*, articles/*, published draft_ids (pub.json),
         the frontend historical bundle (batch-7 BIS rates, batch-3 listings, batch-5 SEC) and same-event /
         parent-subsidiary groups (historical_v3_dupcheck.same_event_groups). Writes:
           data/historical/v3/candidates/events-xp6-2000-2015.jsonl.gz
           data/historical/v3/candidates/events-xp6-near-duplicates-2000-2015.jsonl.gz
           data/historical/v3/candidates/events-xp6-licence-uncertain-2000-2015.jsonl.gz

    python tools/historical_v3_events_xp6.py all
"""
from __future__ import annotations

import argparse
import glob
import gzip
import html
import json
import re
import sys
import urllib.parse
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_v3_common as common  # noqa: E402
from historical_v3_common import ROOT, countries, fact, human_date, source, write_jsonl, read_jsonl  # noqa: E402

V3 = ROOT / "data/historical/v3"
CAND = V3 / "candidates"
WORK = Path("/tmp/historical-v3-cache/xp6")
OUT_MAIN = CAND / "events-xp6-2000-2015.jsonl.gz"
OUT_NEAR = CAND / "events-xp6-near-duplicates-2000-2015.jsonl.gz"
OUT_LIC = CAND / "events-xp6-licence-uncertain-2000-2015.jsonl.gz"
SCRATCH = Path("/tmp/claude-0/-home-user/d3357c4d-8805-5d64-b432-3085b8d78598/scratchpad")
FRONT_DATA = [SCRATCH / "fe/data/historical-articles", Path("/home/user/investedia-frontend/data/historical-articles")]
START, END = 2000, 2015
STATS = Counter()


def strip(raw):
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).replace("\xa0", " ").strip()


# =================================================================== policy
ADVANCED = {"US", "XM", "GB", "JP", "CA", "AU", "NZ", "CH", "SE", "NO", "DK", "KR", "IL", "IS", "CZ", "HK"}
FED_LICENCE = "US government work (public domain), Board of Governors of the Federal Reserve System"
ECB_LICENCE = ("ECB website reuse permitted provided the source is acknowledged; "
               "https://www.ecb.europa.eu/services/disclaimer/html/index.en.html")
PER_COUNTRY_YEAR = 4


def _pct(v):
    return format(Decimal(v).normalize(), "f") + "%"


def press_release(area, day, new):
    """(url, decision_day, sha, at) of the Fed/ECB press release announcing the move, or None."""
    probes = []
    for back in range(0, 9):
        d = day - timedelta(days=back)
        if area == "US":
            probes += [f"https://www.federalreserve.gov/newsevents/pressreleases/monetary{d:%Y%m%d}a.htm",
                       f"https://www.federalreserve.gov/boarddocs/press/monetary/{d:%Y}/{d:%Y%m%d}/default.htm",
                       f"https://www.federalreserve.gov/boarddocs/press/general/{d:%Y}/{d:%Y%m%d}/default.htm"]
            if back >= 2:
                break
        elif area == "XM":
            probes += [f"https://www.ecb.europa.eu/press/pr/date/{d:%Y}/html/pr{d:%y%m%d}{suffix}.en.html"
                       for suffix in ("", "_1", "_2")]
    want = {format(Decimal(new).normalize(), "f"), f"{Decimal(new):.2f}"}
    if area == "US":   # BIS records the midpoint from Dec 2008; the release states the range or target
        want |= {"1/4", "0 to 1/4", "3-1/4", "2-1/4", "1-3/4", "1-1/4", "1/2", "3/4"}
    for url in probes:
        try:
            raw, sha, at = common.fetch(url, max_age_days=3650, retries=1)
        except Exception:  # noqa: BLE001 - a missing URL is just "no release on that day"
            continue
        text = strip(raw)
        low = text.lower()
        if area == "XM" and "main refinancing" not in low:
            continue
        if area == "US" and "federal funds" not in low:
            continue
        nums = set(re.findall(r"\d+(?:\.\d+)?(?:\s?%| percent)", text))
        if any(w + "%" in text or w + " %" in text or w + " percent" in text for w in want) or nums & want:
            m = re.search(r"(\d{4})(\d{2})(\d{2})", url) if area == "US" else re.search(r"pr(\d{2})(\d{2})(\d{2})", url)
            g = m.groups()
            decision = date(int(g[0]) if area == "US" else 2000 + int(g[0]), int(g[1]), int(g[2]))
            return url, decision, sha, at
    return None


def run_policy():
    import historical_v3_bis as bis
    table = countries()
    series, notes, sha, retrieved = bis.load_series()
    wdi = bis.WDI()
    licence = ("BIS terms of permitted use of BIS statistics: unrestricted use including commercial, provided the "
               "BIS is cited as source and no additional charge results; https://data.bis.org/help/legal")
    out = []
    for area, points in sorted(series.items()):
        if area not in table or area in bis.MARKET_RATE_AREAS:
            continue
        compilation, breaks, publisher = notes[area]
        bank = bis.BANK_NAMES.get(area, publisher or f"{table[area]['name']} central bank")
        bis_source = source("S1", f"BIS central bank policy rates ({table[area]['name']}, daily); original source: "
                                  f"{publisher}", f"https://data.bis.org/topics/CBPOL/BIS,WS_CBPOL,1.0/D.{area}", "B",
                            licence, "Bank for International Settlements, central bank policy rates (WS_CBPOL)",
                            sha, retrieved, api=bis.BULK, original_publisher=publisher)
        switches = bis.parse_switch_dates(compilation, breaks)
        official = bis.policy_from(breaks, compilation)
        built = bis.build(points, area, START, END, switches=switches, bank=bank, country=table[area], wdi=wdi,
                          bis_source=bis_source, official_from=official, midpoint="mid-point" in compilation.lower())
        moves = bis.changes(points)
        idx = {m[0].isoformat(): i for i, m in enumerate(moves)}
        first_day = points[0][0]
        scored = []
        for rec in built:
            i = idx[rec["date"]]
            day, old, new = moves[i]
            up = new > old
            size = abs(new - old)
            reasons = []
            if i > 0:
                p_day, p_old, p_new = moves[i - 1]
                gap = (day - p_day).days
                if gap >= 180:
                    reasons.append(("after-hold", gap))
                if (p_new > p_old) != up:
                    reasons.append(("reversal", None))
            earlier = [v for d, v in points if d < day]
            if earlier and (day - first_day).days > 5 * 365:
                if (not up and new < min(earlier)) or (up and new > max(earlier)):
                    reasons.insert(0, ("record", "series"))
            f4 = next((f for f in rec["facts"] if f["id"] == "F4"), None)
            if f4 and not any(r[0] == "record" for r in reasons):
                m = re.search(r"since (\w+ \d{4})", f4["text"])
                if m and int(m.group(1)[-4:]) <= day.year - 5:
                    reasons.insert(0, ("record", m.group(1)))
            if size >= (1 if area in ADVANCED else 2):
                reasons.append(("large", None))
            # run of same-direction moves ending here
            j = i
            while j > 0 and ((moves[j - 1][2] > moves[j - 1][1]) == up):
                j -= 1
            run_len = i - j + 1
            nxt_same = i + 1 < len(moves) and ((moves[i + 1][2] > moves[i + 1][1]) == up)
            if run_len >= 3 and not nxt_same:
                reasons.append(("cycle-end", run_len))
            if not reasons:
                STATS["policy:not-notable"] += 1
                continue
            # facts: keep F1-F5 from the shared builder, add pattern/cumulative facts
            facts = [f for f in rec["facts"] if f["id"] in ("F1", "F2", "F3", "F4", "F5")]
            if run_len >= 2:
                start_rate = moves[j][1]
                total = (new - start_rate) * 100
                facts.append(fact("F7", f"It was {'increase' if up else 'cut'} number {run_len} in a row since "
                                        f"{human_date(moves[j][0].isoformat())}; over that run the rate moved from "
                                        f"{_pct(start_rate)} to {_pct(new)}, a cumulative change of "
                                        f"{format(abs(total).normalize(), 'f')} basis points.", "S1", "context"))
            if any(r[0] == "after-hold" for r in reasons):
                gap = next(r[1] for r in reasons if r[0] == "after-hold")
                facts.append(fact("F8", f"It was the first change in the rate since "
                                        f"{human_date(moves[i - 1][0].isoformat())}, after {gap} days without a "
                                        f"change.", "S1", "context"))
            if any(r == ("record", "series") for r in reasons):
                facts.append(fact("F9", f"The new rate of {_pct(new)} was the {'highest' if up else 'lowest'} level "
                                        f"recorded in the BIS daily series for {common.with_article(table[area]['name'])}"
                                        f", which starts on {human_date(first_day.isoformat())}.", "S1", "context"))
            sources = [s for s in rec["sources"]]
            gdp = [f for f in rec["facts"] if f["id"] == "F6"]
            facts += gdp
            pr = press_release(area, day, new) if area in ("US", "XM") else None
            if pr:
                url, decision, psha, pat = pr
                name = "Federal Reserve press release" if area == "US" else "European Central Bank press release"
                lic, attr = (FED_LICENCE, "Board of Governors of the Federal Reserve System") if area == "US" else \
                    (ECB_LICENCE, "Source: European Central Bank")
                sources.append(source("S3", f"{name}, {human_date(decision.isoformat())}", url,
                                      "A" if area == "US" else "B", lic, attr, psha, pat))
                body = ("the Federal Open Market Committee" if area == "US" else "the ECB Governing Council")
                facts.append(fact("F10", f"The decision was announced by {body} in a press release dated "
                                         f"{human_date(decision.isoformat())}.", "S3", "context"))
                rec["decision_date"] = decision.isoformat()
                STATS["policy:press-release"] += 1
            elif area in ("US", "XM"):
                STATS["policy:press-release-not-found"] += 1
            rec["facts"], rec["sources"] = facts, sources
            common.validate(rec)
            info = table[area]
            rank = min({"record": 0, "after-hold": 1, "reversal": 2, "large": 3, "cycle-end": 4}[r[0]] for r in reasons)
            rec.update({"source_key": "bis-policy-xp6", "notable": [r[0] for r in reasons],
                        "rate": {"new": str(new), "previous": str(old), "change_bp": str(((new - old) * 100).normalize()),
                                 "unit": "percent"},
                        "licence_status": "clear", "original_publisher": publisher,
                        "dedup_keys": [f"policy|{area}|{rec['date']}"],
                        "related_keys": [f"country:{area}", f"policy-rate:{area}"]})
            rec["links"]["globe"] = {"iso2": info["iso2"], "iso3": info["iso3"], "region": info["region"],
                                     "lat": info["lat"], "lon": info["lon"]}
            if rank <= 1 or size >= 1:
                rec["importance"] = 2
            scored.append((rank, -size, rec))
        per_year = defaultdict(list)
        for s in sorted(scored, key=lambda x: (x[0], x[1], x[2]["date"])):
            per_year[s[2]["date"][:4]].append(s[2])
        for year, recs in per_year.items():
            out += recs[:PER_COUNTRY_YEAR]
            STATS["policy:capped"] += max(0, len(recs) - PER_COUNTRY_YEAR)
    STATS["policy:kept"] = len(out)
    write_jsonl(WORK / "policy.jsonl.gz", out)
    return out


# =================================================================== Paris Club
PC = "https://clubdeparis.org"
PC_DATA = PC + "/files/live/sites/clubdeparis/files/contributed/MAPS-CDP/downloads/club_de_paris_debtor_countries.csv"
PC_LEGAL = PC + "/fr/mentions-legales"
PC_REASON = ("clubdeparis.org legal notice (https://clubdeparis.org/fr/mentions-legales) states contents are offered "
             "under 'licence ouverte' but also that no element may be copied without prior authorisation of the Paris "
             "Club creditors and Secretariat and that republishing the information and data is prohibited; "
             "commercial reuse is therefore not clearly allowed")
MONTH = {m.lower(): i + 1 for i, m in enumerate(common.MONTHS)}


def _pc_date(text):
    m = re.search(r"(\d{1,2}) ([A-Z][a-z]+) (\d{4})", text)
    if m and m.group(2).lower() in MONTH:
        return date(int(m.group(3)), MONTH[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", text)
    if m and m.group(1).lower() in MONTH:
        return date(int(m.group(3)), MONTH[m.group(1).lower()], int(m.group(2)))
    return None


def run_paris():
    table = countries()
    iso3 = {v["iso3"]: k for k, v in table.items()}
    csv_text, _, _ = common.fetch(PC_DATA)
    out = []
    for line in csv_text.splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 7 or parts[5] != "accord" or not parts[6].startswith("https://"):
            continue
        iso = iso3.get(parts[0])
        profile = parts[6]
        try:
            raw, _, _ = common.fetch(profile.replace(" ", "%20"), max_age_days=60)
        except Exception:  # noqa: BLE001
            STATS["paris:profile-unreachable"] += 1
            continue
        sheets = sorted(set(re.findall(r'href="(/en/sites/clubdeparis/accueil/pays-accords-signes/recherche-accords-'
                                       r'signes/fiches/[^"]+\.html)"', raw)))
        for path in sheets:
            year = re.search(r"-(\d{4})(?:-\d+)?\.html$", path)
            if year and not START <= int(year.group(1)) <= END:
                continue
            url = PC + path.replace(" ", "%20")
            try:
                sraw, ssha, sat = common.fetch(url, max_age_days=60)
            except Exception:  # noqa: BLE001
                STATS["paris:sheet-unreachable"] += 1
                continue
            t = strip(re.sub(r"<[^>]+>", " | ", sraw))
            t = re.sub(r"(\s*\|\s*)+", " | ", t)
            m = re.search(r"\| Debt treatment - ([A-Z][a-z]+ \d{1,2}, \d{4}) \|", t)
            if not m:
                STATS["paris:no-treatment-date"] += 1
                continue
            day = _pc_date(m.group(1))
            if not day or not START <= day.year <= END:
                continue
            body = t[m.end():]
            body = body[:body.find("Site map")] if "Site map" in body else body[:6000]
            debtor = (re.search(r"\| ([A-Z][A-Z' .,-]+) \| Debt treatment", t) or [None, parts[1]])[1].title()
            name = table[iso]["name"] if iso in table else debtor
            if iso not in table:
                STATS["paris:no-country"] += 1
                continue
            terms = re.search(r"Treatment under ([A-Za-z0-9% ]+?) terms", body)
            treated = re.search(r"(?:Amount of debt treated|Amount treated)[^|]*\| (?:\d/ \| )?(\$[\d,.]+ (?:million|billion))", body)
            total = re.search(r"Total external debt of the country \| (?:\d/ \| )?(\$[\d,.]+ (?:million|billion))", body)
            due = re.search(r"of which being due to Paris Club as of ([A-Z][a-z]+ \d{1,2}, \d{4}) \| (?:\d/ \| )?"
                            r"(\$[\d,.]+ (?:million|billion))", body)
            cutoff = re.search(r"Cut-off date \| ([A-Z][a-z]+ \d{1,2}, \d{4})", body)
            hd = human_date(day.isoformat())
            src = {"id": "S1", "name": f"Paris Club, term sheet: {name}, {hd}", "url": url, "sha256": ssha,
                   "retrieved_at": sat, "rights": {"tier": "uncertain", "licence": PC_REASON,
                                                   "attribution": "Source: Paris Club Secretariat",
                                                   "commercial_reuse": None}}
            facts = [fact("F1", f"The Paris Club of official creditors agreed a debt treatment for {name} on {hd}"
                                + (f", under {terms.group(1).strip()} terms." if terms else "."), "S1")]
            if treated:
                facts.append(fact("F2", f"The Paris Club term sheet gives the amount of debt treated as "
                                        f"{treated.group(1)}.", "S1", "context"))
            if total:
                facts.append(fact("F3", f"The term sheet puts {common.possessive(name)} total external debt at "
                                        f"{total.group(1)}.", "S1", "context"))
            if due:
                facts.append(fact("F4", f"Of that, {due.group(2)} was owed to Paris Club creditors as of "
                                        f"{human_date(_pc_date(due.group(1)).isoformat())}.", "S1", "context"))
            if cutoff:
                facts.append(fact("F5", f"The cut-off date for the treatment was "
                                        f"{human_date(_pc_date(cutoff.group(1)).isoformat())}.", "S1", "context"))
            if len(facts) < 2:
                STATS["paris:too-few-facts"] += 1
                continue
            headline = f"Paris Club agrees debt treatment for {name} ({human_date(day.isoformat(), 'month')})"
            info = table[iso]
            rec = {"schema": common.SCHEMA, "id": common.stable_id(f"parisclub-{iso}-{day}"),
                   "event_id": f"parisclub-{iso}-{day}", "date": day.isoformat(), "date_precision": "day",
                   "theme": "economic-crisis", "category": "economy", "event_type": "sovereign-debt-treatment",
                   "importance": 2, "headline_seed": headline,
                   "location": {"country": info["name"], "place": info["capital"], "lat": info["lat"],
                                "lon": info["lon"], "region": info["region"]},
                   "countries": [iso], "facts": facts, "sources": [src],
                   "links": {"companies": [], "assets": [], "projects": [], "events": []},
                   "confidence": "high", "dedupe_terms": [name, "Paris Club", "debt"], "published": False,
                   "editorial_status": "candidate", "source_key": "paris-club-xp6",
                   "licence_status": "uncertain", "licence_hold": PC_REASON,
                   "dedup_keys": [f"sovereign-debt|paris-club|{iso}|{day}"],
                   "terms_of_treatment": terms.group(1).strip() if terms else None}
            out.append(rec)
    STATS["paris:records"] = len(out)
    write_jsonl(WORK / "paris.jsonl.gz", out)
    return out


# =================================================================== SEC
SEC_YEARS = range(2001, END + 1)
OLD_ITEMS = {"2": "acquisition", "3": "bankruptcy"}          # 8-K items before 23 Aug 2004
ACQ_MIN = 100e6                                            # completed acquisitions/sales need a stated amount
PER_CO_YEAR, PER_CO_TOTAL = 2, 6
US_SHARE = 0.35
PRIORITY = {"bankruptcy": 0, "ipo": 1, "acquisition": 2, "divestiture": 3, "earnings-turnaround": 4,
            "earnings-loss": 5, "revenue-slump": 6, "revenue-surge": 7, "deal-agreement": 8}
COURT = re.compile(r"United States Bankruptcy Court for the ((?:Southern|Northern|Eastern|Western|Middle|Central)?\s*"
                   r"District of (?:New |North |South |West |Rhode )?[A-Z][a-z]+)")


def _all_submissions(sec):
    """backfill16_sec.submissions without the 2014 cut-off: every file that reaches 2000-2015."""
    def submissions(cik):
        url = f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
        data, sha, at = sec.get_json(url)
        rows = []

        def add(block):
            for i in range(len(block["accessionNumber"])):
                rows.append({k: block[k][i] for k in ("accessionNumber", "filingDate", "form", "primaryDocument",
                                                      "items") if k in block})
        add(data["filings"]["recent"])
        for extra in data["filings"].get("files", []):
            if extra.get("filingTo", "9999") < "2000-01-01" or extra.get("filingFrom", "0") > "2016-12-31":
                continue
            more, _, _ = sec.get_json("https://data.sec.gov/submissions/" + extra["name"])
            add(more)
        return data, rows, (url, sha, at)
    return submissions


def section(text, item):
    """Item text for new (1.03) and pre-2004 (3) 8-K item numbers."""
    m = re.search(rf"Item\s+{re.escape(item)}\.?[\s:]", text, re.I)
    if not m:
        return None
    rest = text[m.end():]
    stop = re.search(r"Item\s+\d{1,2}(?:\.\d\d)?\.?[\s:]", rest[50:])
    return rest[: (stop.start() + 50) if stop else 3000][:3000]


def run_sec(workers=6):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import backfill16_sec as sec
    import backfill16_sec_original as orig
    import backfill16_bankruptcy_debtor as debtor
    import backfill16_name_at_filing as naf

    sec.submissions = _all_submissions(sec)
    years = list(SEC_YEARS)
    b = sec.Builder(years)
    fr, names, b.frame_srcs = sec.frames(range(2006, END + 1))

    def last_revenue(cik, year):
        for y in (year - 1, year - 2):
            r = fr.get(cik, {}).get(y, {}).get("rev")
            if r:
                return r
        return None
    b.last_revenue = last_revenue
    b.profile_ciks = {cik for cik, ts in b.cik_tickers.items() if any(t in b.by_ticker for t in ts)}
    big = {cik for cik, ys in fr.items() if any(v.get("rev", {}).get("val", 0) >= sec.BIG for v in ys.values())}
    universe = sorted(b.profile_ciks | big)
    print(f"sec universe {len(universe)}", flush=True)
    lock = threading.Lock()
    base = b.base

    def safe_base(*args, **kw):
        with lock:
            return base(*args, **kw)
    b.base = safe_base

    # ---- annual results (original filing only)
    screened = []
    for cik, by_year in fr.items():
        if cik not in big and cik not in b.profile_ciks:
            continue
        for year in range(2008, END + 1):
            cur, prev = by_year.get(year, {}), by_year.get(year - 1, {})
            rc, rp, nc, np_ = cur.get("rev"), prev.get("rev"), cur.get("ni"), prev.get("ni")
            types = []
            if nc and np_ and abs(nc["val"]) >= 40e6 and abs(np_["val"]) >= 40e6 and (nc["val"] > 0) != (np_["val"] > 0):
                types.append("earnings-turnaround" if nc["val"] > 0 else "earnings-loss")
            if rc and rp and rp["val"] > 0 and abs(rc["val"] - rp["val"]) / rp["val"] >= 0.2:
                types.append("revenue-surge" if rc["val"] > rp["val"] else "revenue-slump")
            if types:
                screened.append((cik, (rc or nc)["end"], types))
    STATS["sec:annual-screened"] = len(screened)
    print("annual screened", len(screened), flush=True)

    def do_annual(item):
        cik, end, types = item
        day, row = b.annual_filing_after(cik, end)
        if not day or not "2009-01-01" <= day <= f"{END}-12-31":
            return
        name = b.display(cik, names.get(cik, str(cik)))
        for et in types:
            stub = {"entity": {"cik": cik, "name": name}, "date": day, "event_type": et}
            new, why = orig.rebuild(stub)
            if why:
                with lock:
                    STATS["sec:annual-drop:" + why.split(" (")[0]] += 1
                continue
            rec = b.base(cik, name, f"sec-{et}-{cik}-{day}", day, et, new["facts"], new["sources"],
                         new["headline_seed"], new["confidence"], ["annual results", "revenue", "net income"],
                         importance=2 if et.startswith("earnings") else 1)
            if rec:
                rec["original_filing"] = new["original_filing"]
                if new["confidence"] == "review":
                    rec["status"] = "held"
                    rec["hold_reason"] = "SEC original-filing check: change >= 100% or <= -60% (editorial review)"
            return
    with ThreadPoolExecutor(workers) as ex:
        for i, _ in enumerate(ex.map(do_annual, screened)):
            if i % 500 == 0:
                print("annual", i, flush=True)

    # ---- 8-K / 424B4 events
    def do_company(cik):
        got = b.sub(cik)
        if not got:
            return
        sub, rows, _ = got
        first_periodic = min((r["filingDate"] for r in rows if r["form"] in {"10-K", "10-Q", "20-F", "40-F",
                                                                            "10-K405"}), default="9999")
        name = b.display(cik, sub.get("name") or str(cik))
        for row in rows:
            day = row["filingDate"]
            if not "2001-01-01" <= day <= f"{END}-12-31":
                continue
            items = set((row.get("items") or "").split(","))
            if row["form"] == "8-K":
                new_style = any("." in x for x in items)
                if "2.01" in items or (not new_style and "2" in items):
                    acq_event(b, sec, cik, name, row, "2.01" if new_style else "2")
                if "1.03" in items or (not new_style and "3" in items):
                    bk_event(b, sec, debtor, cik, name, row, "1.03" if new_style else "3", lock)
            elif row["form"] == "424B4" and day < first_periodic:
                sec.ipo(b, cik, name, row)
    with ThreadPoolExecutor(workers) as ex:
        for i, _ in enumerate(ex.map(do_company, universe)):
            if i % 250 == 0:
                print("8-K", i, len(b.records), flush=True)

    # ---- one record per event id, name at filing, caps
    uniq = {}
    for r in b.records:
        uniq.setdefault(r["event_id"], r)
    renames = []
    recs = []
    for r in uniq.values():
        r["source_key"] = "sec"
        r = naf.fix(r, renames)
        r["source_key"] = "sec-xp6"
        r["accessions"] = sorted({m[1] for s in r["sources"] for m in re.findall(r"edgar/data/(\d+)/(\d{18})", s["url"])})
        recs.append(r)
    STATS["sec:renamed-at-filing"] = len(renames)
    recs.sort(key=lambda r: (PRIORITY.get(r["event_type"], 9), -r["importance"], r["date"]))
    per_y, per_c, out = Counter(), Counter(), []
    for r in recs:
        cik = r["entity"]["cik"]
        if per_y[(cik, r["date"][:4])] >= PER_CO_YEAR or per_c[cik] >= PER_CO_TOTAL:
            STATS["sec:capped"] += 1
            continue
        per_y[(cik, r["date"][:4])] += 1
        per_c[cik] += 1
        out.append(r)
    STATS["sec:kept"] = len(out)
    write_jsonl(WORK / "sec.jsonl.gz", out)
    return out


def acq_event(b, sec, cik, name, row, item):
    text, sha, at = sec._doc(b, cik, row)
    if not text:
        return
    sec_text = section(text, item) or ""
    m = sec.ACQ.search(sec_text)
    if not m:
        STATS["sec:acq-no-party"] += 1
        return
    verb, party = m.group(1).lower(), sec.clean_party(m.group(2))
    if len(party) < 3 or re.match(r"(?i)(the )?(company|assets|business|transaction|merger|acquisition|"
                                  r"registrant|certain|substantially)\b", party):
        STATS["sec:acq-generic-party"] += 1
        return
    amt = re.search(sec.AMOUNT, sec_text[m.start(): m.start() + 600])
    value = sec.money(*amt.groups()) if amt else None
    if not value or value < ACQ_MIN:
        STATS["sec:acq-below-100m-or-no-amount"] += 1
        return
    day = row["filingDate"]
    label = f"Item {item}" if item == "2.01" else "Item 2 (Acquisition or Disposition of Assets)"
    f1 = (f"In a Form 8-K filed with the SEC on {human_date(day)}, {name} reported under {label} that it had "
          + (f"completed its merger with {party}" if verb == "merger" else f"completed the {verb} of {party}") + ".")
    f2 = f"The filing states a price of about {sec.fmt_usd(value)} for the transaction."
    src = [sec.sec_source("S1", f"SEC EDGAR, Form 8-K filed {day} (accession {row['accessionNumber']})",
                          sec.filing_url(cik, row["accessionNumber"], row["primaryDocument"]), sha, at)]
    short = party if len(party) <= 60 else party[:57].rsplit(" ", 1)[0]
    buy = verb in {"acquisition", "merger"}
    head = (f"{name} completes acquisition of {short}" if verb == "acquisition" else
            f"{name} completes merger with {short}" if verb == "merger" else f"{name} completes sale of {short}")
    head = head if len(head) <= 120 else head[:120].rsplit(" ", 1)[0]
    b.base(cik, name, f"sec-acquisition-{cik}-{day}", day, "acquisition" if buy else "divestiture",
           [fact("F1", f1, "S1"), fact("F2", f2, "S1", "context")], src, head, "high",
           ["acquisition", "completes", party], importance=2 if value >= 1e9 else 1)


def bk_event(b, sec, debtor, cik, name, row, item, lock):
    day = row["filingDate"]
    if not row.get("primaryDocument"):
        return
    text, sha, at = sec._doc(b, cik, row)
    if not text:
        return
    sec_text = section(text, item) or text[:5000]
    c = re.search(r"Chapter\s+(7|11|15)\b", sec_text)
    court = COURT.search(sec_text)
    url = sec.filing_url(cik, row["accessionNumber"], row["primaryDocument"])
    probe = {"sources": [{"url": url}], "entity": {"cik": cik, "name": name}}
    low = sec_text.lower()
    ok, evidence = debtor.verify(probe) if item == "1.03" else (None, None)
    if item == "3":   # verify() anchors on "item 1.03"; same rule applied to the old Item 3 text
        m = debtor.FILING.search(sec_text)
        window = sec_text[max(0, m.start() - 700):m.end()].lower() if m else ""
        core = debtor.core(name)
        names_filer = re.search(r"the [\"]?(?:company|registrant|partnership|issuer)\b", window) or (core and core in window)
        affiliate = re.search(r"\b(?:parent|affiliate|subsidiar(?:y|ies) of)\b", window) and not re.search(
            r"\b(?:the company|the registrant)\b[^.]{0,40}\band (?:certain of )?(?:its|their)\b", window)
        earlier = re.search(r"\bpreviously (?:reported|disclosed|announced)\b", window)
        ok = bool(m and names_filer and not affiliate and not earlier)
        evidence = [window[-450:]]
    del low
    rev = b.last_revenue(cik, int(day[:4]))
    big = rev and rev["val"] >= 250e6
    if not (big or cik in b.profile_ciks):
        STATS["sec:bk-below-250m"] += 1
        return
    label = "Item 1.03 (Bankruptcy or Receivership)" if item == "1.03" else "Item 3 (Bankruptcy or Receivership)"
    f1 = (f"{name} reported under {label} of a Form 8-K filed with the SEC on {human_date(day)}"
          + (f" that it had filed for protection under Chapter {c.group(1)} of the US Bankruptcy Code." if c else "."))
    facts = [fact("F1", f1, "S1")]
    src = [sec.sec_source("S1", f"SEC EDGAR, Form 8-K filed {day} (accession {row['accessionNumber']})", url, sha, at)]
    if court:
        facts.append(fact("F2", f"The filing names the United States Bankruptcy Court for the {court.group(1).strip()} "
                                f"as the court handling the case.", "S1", "context"))
    if rev:
        src.append(sec.sec_source("S2", f"SEC EDGAR XBRL frames, {rev['tag']}", rev["url"], *b.frame_srcs[rev["url"]]))
        facts.append(fact("F3", f"Its annual revenue was {sec.fmt_usd(rev['val'])} for the fiscal year ended "
                                f"{human_date(rev['end'])}.", "S2", "context"))
    if len(facts) < 2:
        STATS["sec:bk-too-few-facts"] += 1
        return
    head = f"{name} files for Chapter {c.group(1)} bankruptcy" if c else f"{name} reports bankruptcy filing"
    rec = b.base(cik, name, f"sec-bankruptcy-{cik}-{day}", day, "bankruptcy", facts, src, head,
                 "high" if (c and ok) else "review", ["bankruptcy", "chapter 11"], importance=2)
    if rec:
        rec["debtor_verified"] = bool(ok)
        rec["debtor_evidence"] = (evidence or [""])[0]
        if not ok:
            rec["status"] = "held"
            rec["hold_reason"] = ("Item 1.03/3 debtor not confirmed as the filer (may be a parent or affiliate, or a "
                                  "later report of an earlier petition); editor to confirm before any article")


# =================================================================== Brazil IPOs (CVM open data)
CVM_ZIP = "https://dados.cvm.gov.br/dados/OFERTA/DISTRIB/DADOS/oferta_distribuicao.zip"
CVM_PAGE = "https://dados.cvm.gov.br/dataset/oferta-distrib"
CVM_LICENCE = ("Open Data Commons Open Database License (ODbL), CVM Portal Dados Abertos; commercial use allowed with "
               "attribution; share-alike applies to redistributed derivative databases, not to produced works")
CVM_MIN_BRL = 300e6


def _brl(v):
    return f"R${v / 1e9:,.2f} billion" if v >= 1e9 else f"R${v / 1e6:,.0f} million"


def run_cvm():
    import csv
    import io
    import zipfile
    blob, sha, at = common.fetch(CVM_ZIP, binary=True, max_age_days=60)
    zf = zipfile.ZipFile(io.BytesIO(blob))
    rows = list(csv.DictReader(io.TextIOWrapper(zf.open("oferta_distribuicao.csv"), encoding="latin1"), delimiter=";"))
    groups = defaultdict(list)
    for r in rows:
        if r["Oferta_Inicial"] != "S" or not r["Tipo_Ativo"].upper().startswith(("AÇ", "AC", "UNITS", "UNIT")):
            continue
        day = r["Data_Registro_Oferta"]
        if not ("2004-01-01" <= day <= f"{END}-12-31") or not r["Nome_Emissor"].strip() or not r["CNPJ_Emissor"]:
            continue
        groups[(r["CNPJ_Emissor"], day)].append(r)
    src = source("S1", "CVM (Comissão de Valores Mobiliários), Portal Dados Abertos: Ofertas Públicas de Distribuição",
                 CVM_PAGE, "A", CVM_LICENCE, "Source: CVM, Portal Dados Abertos (ODbL)", sha, at, api=CVM_ZIP,
                 publisher="Comissão de Valores Mobiliários (Brazil)")
    out = []
    for (cnpj, day), rs in groups.items():
        total = sum(float(r["Valor_Total"] or 0) for r in rs)
        if total < CVM_MIN_BRL:
            STATS["cvm:below-min"] += 1
            continue
        name = rs[0]["Nome_Emissor"].strip()
        name = " ".join(w if len(w) <= 3 and w in {"SA", "S.A.", "S/A", "CIA"} else w.capitalize() for w in name.split())
        name = re.sub(r"\bS\.?a\.?$|\bS/a$", "S.A.", name).replace("Cia.", "Cia.").strip()
        prim = sum(float(r["Valor_Total"] or 0) for r in rs if r["Tipo_Oferta"].startswith("Prim"))
        sec_ = sum(float(r["Valor_Total"] or 0) for r in rs if r["Tipo_Oferta"].startswith("Secund"))
        prices = {r["Preco_Unitario"] for r in rs if r["Preco_Unitario"]}
        hd = human_date(day)
        facts = [fact("F1", f"Brazil's securities regulator, the CVM, registered the initial public offering of shares "
                            f"of {name} on {hd}, according to the CVM public-offerings register.", "S1"),
                 fact("F2", f"The register gives the total value of the offering as {_brl(total)}.", "S1", "context")]
        if prim and sec_:
            facts.append(fact("F3", f"Of that, {_brl(prim)} was a primary offering of new shares and {_brl(sec_)} a "
                                    f"secondary sale by existing shareholders.", "S1", "context"))
        if len(prices) == 1:
            p = float(next(iter(prices)))
            qty = sum(float(r["Quantidade_Total"] or 0) for r in rs)
            if qty and abs(qty * p - total) / total < 0.02:
                facts.append(fact("F4", f"The shares were offered at R${p:,.2f} each, for {qty:,.0f} shares in total.",
                                  "S1", "context"))
        # Lead manager omitted: the register shows the lead's CURRENT name (e.g. BTG Pactual for a 2004 deal).
        headline = f"{name} IPO registered in Brazil at {_brl(total)} ({human_date(day, 'month')})"
        if len(headline) > 120:
            headline = f"{name[:60]} IPO registered in Brazil ({human_date(day, 'month')})"
        rec = common.record(event_id=f"cvm-ipo-{cnpj}-{day}", day=day, precision="day", theme="corporate",
                            event_type="ipo", country="BR", facts=facts, sources=[src], headline=headline,
                            dedupe_terms=[name, "ipo", "listing"], importance=2 if total >= 1e9 else 1)
        rec.update({"source_key": "cvm-ipo-xp6", "licence_status": "clear",
                    "entity": {"cnpj": cnpj, "name": name, "name_at_filing": name},
                    "dedup_keys": [f"corporate|ipo|cnpj{cnpj}|{day}"],
                    "date_basis": "CVM registration date of the offering (Data_Registro_Oferta)"})
        out.append(rec)
    STATS["cvm:records"] = len(out)
    write_jsonl(WORK / "cvm.jsonl.gz", out)
    return out


# =================================================================== merge / dedupe
def _existing():
    """event_ids, dedup_keys and accession numbers already in the v3 pipeline or published."""
    ids, keys, accs = set(), set(), set()
    files = []
    for pat in ("candidates/**/*.jsonl.gz", "packets/**/*.jsonl.gz", "backfill16/holds/**/*.jsonl.gz",
                "articles/**/*.jsonl.gz"):
        files += glob.glob(str(V3 / pat), recursive=True)
    for f in files:
        if "-xp6-" in f:
            continue
        with gzip.open(f, "rt") as h:
            for line in h:
                if not line.strip():
                    continue
                r = json.loads(line)
                if not isinstance(r, dict):
                    continue
                ids.add(r.get("event_id") or r.get("draft_id"))
                keys.update(r.get("dedup_keys") or [])
                for s in r.get("sources") or []:
                    accs.update(m[1] for m in re.findall(r"edgar/data/(\d+)/(\d{18})", s.get("url", "")))
    pub = json.loads((SCRATCH / "pub.json").read_text())["articles"]
    for a in pub:
        ids.add(a.get("draft_id"))
        for s in a.get("sources") or []:
            accs.update(m[1] for m in re.findall(r"edgar/data/(\d+)/(\d{18})", s.get("url", "")))
    ids.discard(None)
    return ids, keys, accs


def _bundle():
    d = next((p for p in FRONT_DATA if p.exists()), None)
    return d


def _owner_rules(recs):
    """Owner rules of 8 Dec 2026: petition date, event-level dedupe, 75% statistical holds."""
    import backfill16_bankruptcy_debtor as debtor
    out = []
    # (a) bankruptcy petition within 7 days; intent-only, re-reports and bar-date notices held
    for r in recs:
        if r["event_type"] == "bankruptcy" and r.get("status") != "held":
            ok, why = debtor.petition_dated(r.get("debtor_evidence") or "", r["date"])
            if not ok:
                r["status"], r["hold_reason"] = "held", f"petition check: {why}"
                STATS["rule-a:held"] += 1
        # (d) one-year change >= 75% held for review
        if r["event_type"] in ("revenue-surge", "revenue-slump") and r.get("status") != "held":
            m = re.search(r"(\d+(?:\.\d+)?)% (?:higher|lower)", " ".join(f["text"] for f in r["facts"]))
            if m and float(m.group(1)) >= 75:
                r["status"], r["hold_reason"] = "held", "one-year change >= 75%: editorial review"
                STATS["rule-d:held"] += 1
        out.append(r)
    # facts minimum and truncated court names (older regex stopped at 'New' of 'New York')
    fixed = []
    for r in out:
        r["facts"] = [f for f in r["facts"] if not re.search(r"District of (New|North|South|West|Rhode) as ", f["text"])]
        if len(r["facts"]) < 2:
            STATS["dropped:fewer-than-2-facts"] += 1
            continue
        fixed.append(r)
    out = fixed
    # (b) policy: same area and level within 31 days (own set)
    last = {}
    keep = []
    for r in sorted(out, key=lambda x: x["date"]):
        if r.get("source_key") == "bis-policy-xp6":
            k = (r["countries"][0], r["rate"]["new"])
            d0 = date.fromisoformat(r["date"])
            if k in last and (d0 - last[k]).days <= 31:
                STATS["rule-b:policy-same-level-31d"] += 1
                continue
            last[k] = d0
        keep.append(r)
    # (b) bankruptcies: same CIK within 180 days
    seen = {}
    keep2 = []
    for r in keep:
        if r["event_type"] == "bankruptcy" and (r.get("entity") or {}).get("cik"):
            c = r["entity"]["cik"]
            d0 = date.fromisoformat(r["date"])
            if c in seen and (d0 - seen[c]).days <= 180:
                STATS["rule-b:bankruptcy-same-cik-180d"] += 1
                continue
            seen[c] = d0
        keep2.append(r)
    # (b) joint 8-Ks: same accession under different CIKs, keep the parent
    import historical_v3_dupcheck as dup
    by_acc = defaultdict(list)
    for r in keep2:
        for a in r.get("accessions") or []:
            by_acc[(a, r["event_type"])].append(r)
    drop = set()
    for g in by_acc.values():
        if len({(x.get("entity") or {}).get("cik") for x in g}) > 1:
            g = sorted(g, key=lambda x: (-dup.parent_score(x), x["event_id"]))
            drop |= {x["event_id"] for x in g[1:]}
    STATS["rule-b:joint-8k"] = len(drop)
    keep2 = [r for r in keep2 if r["event_id"] not in drop]
    # (c) sentence-case seeds: lower-case Title-Case verbs/nouns that are not names
    for r in keep2:
        r["headline_seed"] = re.sub(r"\b(Swings|Revenue|Jumps|Drops|Completes|Acquisition|Merger|Sale|Files|"
                                    r"Bankruptcy|Prices|Ipo|Raises|Cuts|Policy|Rate)\b(?!$)",
                                    lambda m: m.group(1) if r["headline_seed"].startswith(m.group(1)) else m.group(1).lower(),
                                    r["headline_seed"]).replace(" ipo ", " IPO ")
    return keep2


def run_merge():
    import historical_v3_dupcheck as dup
    recs = []
    for part in ("policy", "paris", "sec", "cvm"):
        p = WORK / f"{part}.jsonl.gz"
        if p.exists():
            recs += read_jsonl(p)
    recs = _owner_rules(recs)
    ids, keys, accs = _existing()
    bundle_dir = _bundle()
    hist = dup.Historical(bundle_dir) if bundle_dir else None
    # policy decisions in the bundle (batch-7 uses EU for the euro area)
    pol = defaultdict(list)
    listings = defaultdict(list)
    if bundle_dir:
        for path in sorted(bundle_dir.glob("batch-*/articles.json")):
            rows = json.loads(path.read_text())
            rows = rows["articles"] if isinstance(rows, dict) else rows
            for r in rows:
                if r.get("event_type") in ("central-bank-meeting", "policy-rate-change"):
                    for c in r.get("countries") or []:
                        pol["XM" if c == "EU" else c].append((date.fromisoformat(r["date"][:10]), r["id"], r.get("headline")))
                if r.get("event_type") == "listing":
                    for c in r.get("companies") or []:
                        listings[" ".join(dup.norm(c.get("name") if isinstance(c, dict) else c))].append(
                            (date.fromisoformat(r["date"][:10]), r["id"], r.get("headline")))
    lib = SCRATCH / "fe/assets/history/library"
    archive = dup.Archive(lib) if lib.exists() else None
    main, near, lic, dropped = [], [], [], Counter()
    for r in recs:
        why = None
        my_accs = set(r.get("accessions") or [])
        if r["event_id"] in ids:
            why = "event_id already in pipeline or published"
        elif set(r.get("dedup_keys") or []) & keys:
            why = "dedup_key already in pipeline"
        elif my_accs & accs:
            why = "accession already in pipeline or published"
        if why:
            dropped[why] += 1
            continue
        flags = []
        if r.get("source_key") == "bis-policy-xp6":
            d0 = date.fromisoformat(r["date"])
            lvl = r["rate"]["new"].rstrip("0").rstrip(".") + "%"
            hit = [x for x in pol.get(r["countries"][0], []) if abs((x[0] - d0).days) <= 3 or
                   (abs((x[0] - d0).days) <= 31 and lvl in (x[2] or ""))]
            if hit:
                dropped["policy decision already in frontend batch-7 (same country, +/-3 days)"] += 1
                continue
        if hist and r.get("source_key", "").startswith("sec"):
            probe = dict(r, source_key="sec")
            v, refs = hist.check(probe)
            if v == "duplicate":
                dropped["same filing and event kind in frontend SEC bundle"] += 1
                continue
            if v == "possible":
                flags.append({"check": "frontend-bundle", "verdict": v, "refs": refs})
        if r["event_type"] == "ipo":
            nm = " ".join(dup.norm((r.get("entity") or {}).get("name_at_filing") or r["entity"]["name"]))
            core = " ".join(w for w in nm.split() if w not in {"inc", "corp", "co", "ltd", "plc", "holdings", "group",
                                                             "corporation", "company", "limited", "sa", "ag", "nv"})
            d0 = date.fromisoformat(r["date"])
            hit = [x for k, v in listings.items() if core and (k == core or k.startswith(core + " "))
                   for x in v if abs((x[0] - d0).days) <= 45]
            if hit:
                flags.append({"check": "frontend-batch-3-listing", "verdict": "possible",
                              "refs": [{"id": x[1], "date": x[0].isoformat(), "h": x[2]} for x in hit[:3]]})
        if archive:
            v, hits = dup.check(r, archive)
            if v in ("duplicate", "possible"):
                flags.append({"check": "news-archive", "verdict": v, "refs": hits.get(v, [])[:3]})
        r["dupcheck"] = flags
        if r.get("licence_status") == "uncertain":
            lic.append(r)
        elif flags:
            near.append(dict(r, near_duplicate_reason="; ".join(f"{f['check']}: {f['verdict']}" for f in flags)))
        else:
            main.append(r)
    # same underlying event filed by parent and subsidiary / both deal parties
    for strength, group in dup.same_event_groups([dict(x, source_key="sec") for x in main]):
        group = sorted(group, key=lambda x: (-dup.parent_score(x), x["event_id"]))
        keep, rest = group[0], group[1:]
        rest_ids = {x["event_id"] for x in rest}
        for x in list(main):
            if x["event_id"] in rest_ids:
                main.remove(x)
                near.append(dict(x, near_duplicate_reason=f"same-event group ({strength}) with {keep['event_id']}"))
    # owner mix: about 30-35% US. Keep the most significant US records (non-held, importance, event priority).
    us = [x for x in main if x["countries"][0] == "US" and x["source_key"] == "sec-xp6"]
    other = [x for x in main if not (x["countries"][0] == "US" and x["source_key"] == "sec-xp6")]
    n_us_other = sum(1 for x in other if x["countries"][0] == "US")
    allowed = max(0, int(len(other) * US_SHARE / (1 - US_SHARE)) - n_us_other)
    us.sort(key=lambda x: (x.get("status") == "held", -x["importance"], PRIORITY.get(x["event_type"], 9), x["date"]))
    STATS["us-trimmed-for-mix"] = max(0, len(us) - allowed)
    main = other + us[:allowed]
    for lst in (main, near, lic):
        lst.sort(key=lambda x: (x["date"], x["event_id"]))
    write_jsonl(OUT_MAIN, main)
    write_jsonl(OUT_NEAR, near)
    write_jsonl(OUT_LIC, lic)
    summary = {"main": len(main), "near_duplicates": len(near), "licence_uncertain": len(lic),
               "dropped": dict(dropped),
               "main_by_source_type": Counter(f"{x['source_key']}|{x['event_type']}" for x in main),
               "main_by_year": Counter(x["date"][:4] for x in main),
               "main_by_country": Counter(x["countries"][0] for x in main),
               "us_share": round(sum(1 for x in main if x["countries"][0] == "US") / max(1, len(main)), 3),
               "held_in_main": Counter(x.get("hold_reason", "")[:40] for x in main if x.get("status") == "held")}
    (WORK / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    print(json.dumps(summary, indent=1, sort_keys=True))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("part", choices=["policy", "paris", "sec", "cvm", "merge", "all"])
    a = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    if a.part in ("policy", "all"):
        run_policy()
    if a.part in ("paris", "all"):
        run_paris()
    if a.part in ("sec", "all"):
        run_sec()
    if a.part in ("cvm", "all"):
        run_cvm()
    if a.part in ("merge", "all"):
        run_merge()
    print(json.dumps(dict(STATS), indent=1))


if __name__ == "__main__":
    main()
