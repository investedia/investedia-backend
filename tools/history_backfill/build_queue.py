"""Build the controlled History backfill queue (no model calls, nothing published).

Reads candidate source records collected from licence-cleared sources, cleans and
normalises them, removes duplicates of published, withdrawn and held articles,
verifies the basics (source URL, date, entity, country) and scores each item by
how much it fills a coverage gap. Writes queue.jsonl, pilot-4.json and
queue-summary.json.

Inputs
* candidate files: v3 evidence records written by the existing backend adapters
  (tools/backfill16_wb_projects.py, backfill16_fedreg.py, backfill16_sec.py) and
  items written by collect_iati.py;
* coverage.json from coverage.py (scoring inputs);
* the published History bundle and hold lists from a frontend checkout;
* optional: private holds (docs repo), pending withdrawals, packet index, govinfo check.

Priority (0-100), documented in README.md:
    priority = 100 x (0.35 x gap_year + 0.35 x gap_country + 0.30 x significance)
* gap_year    = max(0, 1 - articles_in_year / year_target); 2026 counts as 0 (current
                year, handled by the news robot);
* gap_country = max(0, 1 - articles / expected) for the item's country and decade
                (expected = 70% GDP share + 30% equal share of the decade's articles);
* significance = event weight (table EVENT_WEIGHT; presidential trade actions by what they do:
                 safeguards/Section 201-232-301 0.8, trade agreements 0.75, GSP changes 0.45;
                 USTR comment requests and hearings 0.3; Federal Register corrections <= 0.25)
                 or, for project finance,
                 0.35 + 0.65 x min(1, commitment / (1% of the country's GDP that year));
                 +0.15 when the country-year is a WDI stress episode, +0.25 when it
                 matches a candidate reference event (same country, year and family);
                 capped at 1.

Status
* held                - licence held (EBRD, HKEX, Brazil CVM, policy-rate data), or the
                        item duplicates a withdrawn or held article;
* needs-verification  - a basic check failed, the source marks it for review, the date
                        is not a confirmed event date (IATI actual start; with --verify-sec,
                        the bankruptcy petition date read from the 8-K must be 0-4 days
                        before the filing), the company country is today's EDGAR address
                        for a non-US filer, or a fuzzy duplicate was found;
* ready               - all checks pass and the item is new.
Exact duplicates of published articles are dropped and counted, not queued.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import hb_common as H

W_YEAR, W_COUNTRY, W_SIG = 0.35, 0.35, 0.30
EVENT_WEIGHT = {
    "bankruptcy": 1.0, "sovereign-default": 1.0, "bank-failure": 1.0, "conservatorship": 1.0,
    "sanctions-executive-action": 0.85, "trade-presidential-action": 0.8, "trade-section232-investigation": 0.7,
    "sanctions-regulation": 0.6, "export-controls": 0.6, "major-financial-rule": 0.6, "trade-ustr-action": 0.55,
    "trade-adcvd-order": 0.5, "trade-adcvd-revocation": 0.3,
    "acquisition": 0.75, "deal-agreement": 0.7, "ipo": 0.75, "divestiture": 0.65,
    "earnings-turnaround": 0.45, "earnings-loss": 0.45, "revenue-slump": 0.4, "revenue-surge": 0.35,
}
PROJECT_TYPES = re.compile(r"^(wb-approval|iati-commitment)")
HELD_SOURCES = {"bis-policy": "policy-rate data held (owner, 10 Dec)", "hkex": "HKEX licence NOT allowed",
                "cvm": "restricted Brazilian data on hold"}
LICENCE = {
    "wb-projects": ("World Bank Projects & Operations API", "allowed: CC BY 4.0 with attribution, API fields only"),
    "fedreg": ("Federal Register API", "allowed: US Government work, credit the agency"),
    "sec": ("SEC EDGAR", "allowed: facts only, with SEC citation"),
    "iati": (None, "allowed with attribution (publisher licence)"),
}
# Cleaning: the Federal Register screen matches "Trade" and "Customs" anywhere in a title, which lets
# non-economic presidential documents through for 2000-2015 (e.g. "Trademark", "Ready Reserve").
FR_ECON = re.compile(r"\b(tariffs?|dut(y|ies)|imports?|exports?|trade (agreement|act|preferences?|promotion)|"
                     r"generalized system of preferences|safeguards?|section (201|203|232|301)|quotas?|"
                     r"quantitative limitations?|sanctions?|blocking property|national emergency with respect to|"
                     r"free trade|trade(?! ?mark)|customs (union|territory)|textiles?|steel|lumber|sugar)\b", re.I)
FR_NOISE = re.compile(r"trademark|naturali[sz]ation|ready reserve|bicentennial|\b(week|month)\b|national commission|"
                      r"day of|anniversary|armed forces|honoring|memorial", re.I)


def clean_reason(rec, key):
    """Return why a collected record is dropped in cleaning, or None to keep it."""
    if key == "fedreg":
        title = (rec.get("fedreg") or {}).get("title") or ""
        if rec.get("event_type") in ("trade-presidential-action", "sanctions-executive-action"):
            if FR_NOISE.search(title) or not FR_ECON.search(title):
                return "not an economic presidential action"
    if not rec.get("headline_seed") and not rec.get("facts"):
        return "no usable text"
    return None


def trade_weight(item):
    """Significance of a presidential trade action by what it does (documented)."""
    t = " ".join(item.get("facts") or []) + " " + (item.get("headline_seed") or "")
    if re.search(r"section (201|203|232|301)|safeguard|positive adjustment to competition", t, re.I):
        return 0.8
    if re.search(r"trade agreement|free trade|to implement", t, re.I):
        return 0.75
    if re.search(r"generalized system of preferences|duty-free treatment", t, re.I):
        return 0.45
    return 0.6


SUBTYPE_LABEL = {"wb-approval": "World Bank approval", "iati-commitment": "development-finance commitment"}


# ---------------------------------------------------------------- loading
def load_rows(paths):
    rows = []
    for f in paths:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        rows += data["rows"] if isinstance(data, dict) and "rows" in data else (
            data.get("articles") if isinstance(data, dict) else data)
    return rows


def source_key(rec):
    eid = rec.get("event_id") or ""
    if rec.get("source_key"):
        return rec["source_key"]
    for prefix, key in (("wb-project-", "wb-projects"), ("fedreg-", "fedreg"), ("sec-", "sec"),
                        ("bis-policy", "bis-policy"), ("iati-", "iati")):
        if eid.startswith(prefix):
            return key
    return eid.split("-")[0] or "unknown"


def entity_of(rec, key):
    if isinstance(rec.get("entity"), dict):
        e = rec["entity"]
        return e.get("name"), (f"cik:{e['cik']}" if e.get("cik") else None)
    if isinstance(rec.get("entity"), str):
        return rec["entity"], None
    if key == "fedreg":
        ag = (rec.get("fedreg") or {}).get("agencies") or []
        return (ag[-1] if ag else None), None
    if key == "wb-projects":
        return "World Bank (IBRD/IDA)", None
    return None, None


def licence_text(rec, srcs):
    if srcs and (srcs[0].get("rights") or {}).get("licence"):
        return srcs[0]["rights"]["licence"]
    if srcs and srcs[0].get("licence"):
        return srcs[0]["licence"]
    if isinstance(rec.get("licence"), dict):
        return rec["licence"].get("licence")
    return rec.get("sources_licence") if isinstance(rec.get("sources_licence"), str) else None


def normalise(rec, table, origin):
    """Any candidate record -> one flat item (before dedupe and scoring)."""
    key = source_key(rec)
    if rec.get("schema") == "investedia.history-backfill-item/v1":
        item = dict(rec)
        item["origin"] = origin
        item["family"] = H.family(item["event_type"])
        item["event_subtype"] = item["event_type"]          # e.g. iati-commitment (scored by size)
        item["source_ids"] = [item["source_id"]]
        item["candidate_id"] = item["event_id"]
        item["hold"] = None if item["licence_verdict"] != "held" else "EBRD IATI material held (owner)"
        if isinstance(item.get("facts"), dict):   # source fields -> short "field: value" lines
            item["facts"] = [f"{k}: {v}" for k, v in item["facts"].items() if v not in (None, "")]
        return item
    srcs = rec.get("sources") or []
    url = (srcs[0].get("url") if srcs else None) or ""
    name, ent_id = entity_of(rec, key)
    cc = (rec.get("countries") or [None])[0]
    if key == "fedreg":
        # primary country first; the US is the issuing country, not the subject
        cc = next((c for c in rec.get("countries") or [] if c != "US"), "US")
    fr = rec.get("fedreg") or {}
    wb = rec.get("wb") or {}
    src_name, verdict = LICENCE.get(key, (key, "not cleared"))
    lic_hold = rec.get("licence_hold") or (rec.get("licence") or {}).get("licence_hold")
    ids = [x for x in (H.norm_url(s.get("url")) for s in srcs) if x]
    if wb.get("project_id"):
        ids.append("wb:" + wb["project_id"])
    if fr.get("document_number"):
        ids.append("fr:" + fr["document_number"])
    amount = wb.get("commitment_musd") * 1e6 if wb.get("commitment_musd") else None
    subtype = rec["event_type"]
    item = {
        "candidate_id": rec["event_id"], "event_id": rec["event_id"], "stable_id": rec.get("id"),
        "origin": origin, "source_key": key, "source": src_name, "source_url": url,
        "source_id": ids[0] if ids else None, "source_ids": sorted(set(ids)),
        "licence": licence_text(rec, srcs),
        "licence_verdict": "held" if key in HELD_SOURCES or lic_hold else verdict.split(":")[0],
        "licence_note": HELD_SOURCES.get(key) or (str(lic_hold) if lic_hold else verdict),
        "date": rec.get("date"), "date_precision": rec.get("date_precision"),
        "date_basis": {"fedreg": "Federal Register publication date", "wb-projects": "World Bank Board approval date",
                       "sec": "SEC filing date"}.get(key, "source date"),
        "country": cc, "countries": rec.get("countries") or [],
        "entity": name, "entity_id": ent_id,
        "event_type": H.family(subtype), "event_subtype": subtype, "family": H.family(subtype),
        "headline_seed": rec.get("headline_seed"),
        "facts": [f["text"] for f in rec.get("facts") or []][:4],
        "amount_usd": amount, "confidence": rec.get("confidence") or "high",
        "retrieved_at": (srcs[0].get("retrieved_at") if srcs else None), "sha256": (srcs[0].get("sha256") if srcs else None),
        "hold": HELD_SOURCES.get(key) or (f"source licence hold: {lic_hold}" if lic_hold else None),
        "entity_country": (rec.get("entity") or {}).get("hq_country") if isinstance(rec.get("entity"), dict) else None,
    }
    return item


# ---------------------------------------------------------------- indexes
class Index:
    """Lookup of published or held articles by id, source id, URL and fuzzy keys."""

    def __init__(self, label):
        self.label, self.ids, self.keys = label, {}, {}
        self.fuzzy = defaultdict(list)      # (country, family) -> [(ordinal, tokens, entity, id)]
        self.entity = defaultdict(list)     # entity key -> [(ordinal, family, subtype, id)]

    def add(self, *, aid, draft_id=None, urls=(), extra_keys=(), country=None, fam=None, subtype=None, day=None,
            title=None, entity_keys=()):
        for k in (aid, draft_id):
            if k:
                self.ids[k] = aid
        for u in list(urls) + list(extra_keys):
            k = H.norm_url(u) if "://" in str(u) else u
            if k:
                self.keys[k] = aid
        if day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day[:10]):
            o = date.fromisoformat(day[:10]).toordinal()
            if country and fam:
                self.fuzzy[(country, fam)].append((o, H.tokens(title), aid))
            for ek in entity_keys:
                if ek:
                    self.entity[ek].append((o, fam, subtype, aid))

    def exact(self, item):
        for k in (item["candidate_id"], item.get("stable_id")):
            if k and k in self.ids:
                return self.ids[k], "id"
        for k in item["source_ids"]:
            if k in self.keys:
                return self.keys[k], "source id/url"
        return None, None

    def near(self, item):
        if not item.get("date") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["date"]):
            return None, None
        o = date.fromisoformat(item["date"]).toordinal()
        toks = H.tokens(item.get("headline_seed"))
        for ek in filter(None, (item.get("entity_id"), "name:" + H.norm_entity(item.get("entity") or "")
                                 if item["source_key"] == "sec" else None)):
            for (o2, fam, sub, aid) in self.entity.get(ek, ()):
                if sub == item["event_subtype"] and abs(o - o2) <= 3:
                    return aid, "same entity, type and date"
                if fam == item["family"] and abs(o - o2) <= 30:
                    return aid, "same entity and family within 30 days"
        for (o2, t2, aid) in self.fuzzy.get((item.get("country"), item["family"]), ()):
            if abs(o - o2) <= 7 and H.jaccard(toks, t2) >= 0.5:
                return aid, "same country and family, title overlap within 7 days"
        return None, None


def article_entity_keys(r):
    keys = []
    for c in r.get("companies") or []:
        if isinstance(c, dict):
            if c.get("cik"):
                keys.append(f"cik:{c['cik']}")
            if c.get("name"):
                keys.append("name:" + H.norm_entity(c["name"]))
    return keys


def index_articles(idx, rows):
    for r in rows:
        urls = [s.get("url") for s in r.get("sources") or [] if s.get("url")]
        extra = [p["id"] for p in r.get("projects") or [] if isinstance(p, dict) and p.get("id")]
        fam = H.family(r.get("event_type"))
        for c in (r.get("countries") or ["--"]):
            idx.add(aid=r["id"], draft_id=r.get("draft_id"), urls=urls, extra_keys=extra, country=c, fam=fam,
                    subtype=r.get("event_type"), day=r.get("date"), title=r.get("headline"),
                    entity_keys=article_entity_keys(r))


def index_held(frontend, private_holds, withdrawals_extra, published_ids):
    """Withdrawn, licence-held and otherwise unpublished articles."""
    held = Index("held")
    reasons = {}
    fe = Path(frontend)
    wd = json.loads((fe / "tools/globe-news/archive-withdrawals.json").read_text())["withdrawn"]
    for f in withdrawals_extra or []:
        wd += json.loads(Path(f).read_text())["withdrawn"]
    withdrawn = {w["id"]: w.get("reason", "withdrawn") for w in wd}
    raw = load_rows(glob.glob(str(fe / "data/historical-articles/*/articles.json")))
    for r in raw:
        if r["id"] in withdrawn or r["id"] not in published_ids:
            reasons[r["id"]] = "withdrawn: " + withdrawn.get(r["id"], "not in the published bundle")[:120]
            index_articles(held, [r])
    lh = json.loads((fe / "data/releases/licence-holds.json").read_text())
    for draft in lh.get("held_draft_ids", {}):
        held.ids[draft] = draft
        reasons[draft] = "licence hold (World Bank/IMF-originated series)"
    ch = fe / "assets/globe/archive/chart-holds.json"
    if ch.exists():
        for i in json.loads(ch.read_text()).get("ids", []):
            reasons.setdefault(i, "policy-rate chart hold")
    for f in private_holds or []:
        for e in json.loads(Path(f).read_text()):
            held.add(aid=e["id"], urls=[e.get("url")] if e.get("url") else [],
                     country=None, day=(e.get("at") or "")[:10], title=e.get("title"))
            reasons[e["id"]] = "licence hold (batch-14 held events)"
    return held, reasons, withdrawn


# ---------------------------------------------------------------- checks and score
def checks(item, table):
    problems = []
    if not (item.get("source_url") or "").startswith("https://") and not (item.get("source_url") or "").startswith("http://"):
        problems.append("no source URL")
    d = item.get("date") or ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        problems.append("no exact date")
    elif not "2000-01-01" <= d <= "2026-12-31":
        problems.append("date outside the archive range")
    if not item.get("entity"):
        problems.append("no entity")
    if not item.get("country") or item["country"] not in table:
        problems.append("country not on the Globe list")
    if (item.get("date_precision") or "day") != "day":
        problems.append("date is not a day")
    if item.get("confidence") == "review":
        problems.append("source marks it for review (unusual size or unconfirmed field)")
    if item.get("resolved_from_reference"):
        problems.append("found automatically for a candidate reference event; confirm it is the event's primary record")
    if item["source_key"] == "sec" and item.get("entity_country") not in (None, "US"):
        problems.append("company country is today's EDGAR address; confirm it (and the name) at the event date")
    if item["source_key"] == "iati" and "not confirmed" in (item.get("date_basis") or ""):
        problems.append("actual start date not confirmed in the IATI record")
    return problems


def score(item, si):
    y = (item.get("date") or "0000")[:4]
    target = si["year_target"]
    n_y = si["year_counts"].get(y)
    g_year = 0.0 if y == "2026" or n_y is None else max(0.0, 1 - n_y / target)
    dec = {"200": "2000s", "201": "2010s", "202": "2020s"}.get(y[:3])
    cd = (si["country_decade"].get(item.get("country") or "") or {}).get(dec) or {}
    g_country = max(0.0, 1 - cd["articles"] / cd["expected"]) if cd.get("expected") else 0.0
    reasons = []
    sub = item["event_subtype"]
    gdp = ((si["gdp_musd"].get(item.get("country") or "") or {}).get(y) or 0) * 1e6
    if PROJECT_TYPES.match(sub):
        amt = item.get("amount_usd") or 0
        share = amt / gdp if gdp else None
        sig = 0.35 + 0.65 * min(1.0, (share / 0.01) if share else amt / 2e9)
        reasons.append(f"event: {SUBTYPE_LABEL.get(sub.split('-')[0] + '-' + sub.split('-')[1], sub)} of "
                       f"${amt / 1e6:,.0f}m" + (f" = {share * 100:.2f}% of GDP" if share else ""))
    else:
        sig = trade_weight(item) if sub == "trade-presidential-action" else EVENT_WEIGHT.get(sub, 0.4)
        if sub == "trade-ustr-action" and re.search(r"request for comments|hearing|meeting|notice of (inquiry|public)",
                                                    item.get("headline_seed") or "", re.I):
            sig = 0.3
        if item["source_key"] == "fedreg" and re.search(r"\bcorrect(ion|ing|s)?\b|technical amendment",
                                                       " ".join(item.get("facts") or []) + " " +
                                                       (item.get("headline_seed") or ""), re.I):
            sig = min(sig, 0.25)          # corrections and technical amendments are not events
        reasons.append(f"event: {sub} (weight {sig:.2f})")
    cy = f"{item.get('country')}-{y}"
    if cy in si["stress_set"]:
        sig += 0.15
        reasons.append(f"reference: WDI stress episode {cy}")
    for ev in si["curated"]:
        if ev["country"] == item.get("country") and ev["date"][:4] == y and ev["family"] == item["family"]:
            sig += 0.25
            reasons.append(f"reference candidate: {ev['label']} (needs verification)")
            break
    sig = min(1.0, sig)
    p = round(100 * (W_YEAR * g_year + W_COUNTRY * g_country + W_SIG * sig), 1)
    if n_y is not None:
        reasons.insert(0, f"gap year {y}: {n_y:,} published vs {target:,.0f} target (gap {g_year:.2f})"
                       if y != "2026" else "year 2026: current year, no year gap")
    if cd:
        reasons.insert(1, f"gap country {item.get('country')} {dec}: {cd['articles']:,} published vs "
                          f"{cd['expected']:,.0f} expected (gap {g_country:.2f})")
    return p, {"gap_year": round(g_year, 3), "gap_country": round(g_country, 3), "significance": round(sig, 3),
               "weights": {"gap_year": W_YEAR, "gap_country": W_COUNTRY, "significance": W_SIG}}, reasons


# ---------------------------------------------------------------- SEC bankruptcy dates
PETITION = [
    re.compile(r"On ([A-Z][a-z]+\.? \d{1,2}, \d{4}).{0,300}?\b(filed|commenced)\b.{0,200}?"
               r"(voluntary (bankruptcy )?petitions?|petitions? for relief|chapter 11|chapter 7)", re.S | re.I),
    re.compile(r"\b(filed|commenced)\b.{0,60}?(voluntary (bankruptcy )?petitions?|petitions? for relief).{0,160}?"
               r"\bon ([A-Z][a-z]+\.? \d{1,2}, \d{4})", re.S | re.I),
]


def petition_date(url):
    """Petition date stated in the 8-K text (fetched once, cached). Returns (iso date or None, note)."""
    import html as _html
    try:
        raw, _, _ = H.fetch(url, max_age_days=3650, agent=H.SEC_USER_AGENT, pause=0.15)
    except Exception as error:  # stays needs-verification
        return None, f"8-K not readable here ({str(error)[:60]})"
    text = re.sub(r"(?s)<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", raw))
    text = re.sub(r"\s+", " ", _html.unescape(text).replace("\xa0", " "))
    from datetime import datetime
    for i, pattern in enumerate(PETITION):
        m = pattern.search(text)
        if not m:
            continue
        raw_day = (m.group(1) if i == 0 else m.group(4)).replace(".", "")
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(raw_day, fmt).date().isoformat(), "petition date read from the 8-K text"
            except ValueError:
                pass
    return None, "no petition date found in the 8-K text"


def verify_bankruptcy(row):
    """Final Review rule (8 Dec): date bankruptcies from the petition, never from a later 8-K."""
    filed = row["date"]
    pet, note = petition_date(row["source_url"])
    row["petition_date"] = pet
    if not pet:
        row["checks"].append("bankruptcy: " + note)
        return False
    gap = (date.fromisoformat(filed) - date.fromisoformat(pet)).days
    if 0 <= gap <= 4:
        row["date"], row["date_basis"] = pet, "Chapter 11/7 petition date stated in the 8-K (filed within 4 days)"
        return True
    row["checks"].append(f"bankruptcy: 8-K filed {gap} days after the stated petition date {pet}; "
                         "re-date from the petition or drop (Final Review rule)")
    return False


# ---------------------------------------------------------------- pilot
PILOT_MIN_GAP_YEAR, PILOT_MIN_SIGNIFICANCE = 0.2, 0.7


def pilot_eligible(r):
    """Ready, not already in a rule-built packet, in an under-represented year, significant."""
    parts = r.get("priority_parts") or {}
    return (r["status"] == "ready" and not r.get("pipeline")
            and parts.get("gap_year", 1) >= PILOT_MIN_GAP_YEAR
            and parts.get("significance", 1) >= PILOT_MIN_SIGNIFICANCE)


def pick_pilot(rows, n=4):
    ready = [r for r in rows if pilot_eligible(r)]
    chosen = []
    for relax in (0, 1, 2, 3, 4):
        for r in ready:
            if len(chosen) == n:
                break
            if r in chosen:
                continue
            same_src = any(c["source_key"] == r["source_key"] for c in chosen)
            same_reg = any(c["region"] == r["region"] for c in chosen)
            same_fam = any(c["family"] == r["family"] for c in chosen)
            same_year = any(c["date"][:4] == r["date"][:4] for c in chosen)
            if any(c["date"] == r["date"] and c["country"] == r["country"] for c in chosen):
                continue
            if relax == 0 and (same_src or same_reg or same_fam or same_year):
                continue
            if relax == 1 and (same_src or same_reg):
                continue
            if relax == 2 and (same_reg or same_fam):
                continue
            if relax == 3 and (same_reg or any(c["event_subtype"] == r["event_subtype"] for c in chosen)):
                continue
            chosen.append(r)
    return chosen


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coverage", required=True)
    ap.add_argument("--frontend", required=True)
    ap.add_argument("--candidates", nargs="+", required=True, help="candidate files (jsonl or jsonl.gz)")
    ap.add_argument("--private-holds", nargs="*", default=[])
    ap.add_argument("--pending-withdrawals", nargs="*", default=[])
    ap.add_argument("--packeted", help="json {event_id: packet} of items already in rule-built packets")
    ap.add_argument("--govinfo", help="govinfo-fr-check.jsonl.gz from collect_govinfo.py")
    ap.add_argument("--verify-sec", action="store_true",
                    help="read each SEC bankruptcy 8-K (www.sec.gov) to confirm the petition date")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    table = H.countries()
    cov = json.loads(Path(a.coverage).read_text())
    si = dict(cov["scoring_inputs"])
    si["stress_set"] = set(si["stress_country_years"])
    published = load_rows(glob.glob(str(Path(a.frontend) / "assets/history/articles/*.json")))
    pub_ids = {r["id"] for r in published}
    pub = Index("published")
    index_articles(pub, published)
    held, held_reasons, withdrawn = index_held(a.frontend, a.private_holds, a.pending_withdrawals, pub_ids)
    packeted = json.loads(Path(a.packeted).read_text()) if a.packeted else {}
    gov = {g["source_id"]: g for g in H.read_jsonl(a.govinfo)} if a.govinfo else {}

    stats = Counter()
    items, seen = [], {}
    for f in a.candidates:
        origin = Path(f).name
        for rec in H.read_jsonl(f):
            stats["read"] += 1
            if source_key(rec) not in LICENCE and source_key(rec) not in HELD_SOURCES:
                stats["skipped: source not licence-cleared"] += 1
                continue
            why = clean_reason(rec, source_key(rec))
            if why:
                stats["cleaning: " + why] += 1
                continue
            it = normalise(rec, table, origin)
            k = it["candidate_id"]
            if k in seen:                       # same record in several collection files
                stats["merged: same record in several files"] += 1
                continue
            seen[k] = True
            items.append(it)

    queue, dropped = [], Counter()
    for it in items:
        status, dedupe, match, notes = "ready", "new", None, []
        h_aid, h_how = held.exact(it)          # held first: pending withdrawals are still in the bundle
        if not h_aid:
            aid, how = pub.exact(it)
            if aid:
                dropped["duplicate of a published article"] += 1
                continue
            h_aid, h_how = held.near(it)
        if h_aid:
            status, dedupe, match = "held", "duplicate:held-or-withdrawn", {"id": h_aid, "how": h_how}
            notes.append(held_reasons.get(h_aid, "held"))
        elif it.get("hold") or it["licence_verdict"] == "held":
            status = "held"
            notes.append(it.get("hold") or "licence held")
        else:
            n_aid, n_how = pub.near(it)
            if n_aid:
                status, dedupe, match = "needs-verification", "possible-duplicate:published", {"id": n_aid, "how": n_how}
        problems = checks(it, table)
        if problems and status == "ready":
            status = "needs-verification"
        notes += problems
        g = gov.get(it.get("source_id") or "")
        p, parts, reasons = score(it, si)
        info = table.get(it.get("country") or "", {})
        row = {
            "id": "bq-" + re.sub(r"[^A-Za-z0-9._:-]+", "-", it["candidate_id"])[:90],
            "priority": p, "priority_parts": parts, "priority_reason": reasons,
            "source": it["source"], "source_key": it["source_key"], "source_url": it["source_url"],
            "source_id": it.get("source_id"),
            "licence": it.get("licence"), "licence_verdict": it["licence_verdict"],
            "date": it.get("date"), "date_basis": it.get("date_basis"),
            "country": it.get("country"), "country_name": info.get("name"), "region": info.get("region"),
            "entity": it.get("entity"), "entity_id": it.get("entity_id"),
            "event_type": it["family"], "event_subtype": it["event_subtype"], "family": it["family"],
            "headline_seed": it.get("headline_seed"),
            "dedupe_status": dedupe, "dedupe_match": match, "status": status, "checks": notes,
            "second_source": ({"govinfo": g.get("govinfo_url"), "title_match": g.get("title_match")}
                              if g and g.get("found") else None),
            "pipeline": ({"packet": packeted[it["candidate_id"]],
                          "note": "already in a rule-built packet awaiting owner approval"}
                         if it["candidate_id"] in packeted else None),
            "candidate": {"file": it["origin"], "event_id": it["candidate_id"], "stable_id": it.get("stable_id"),
                          "retrieved_at": it.get("retrieved_at"), "sha256": it.get("sha256")},
            "facts": [f[:300] for f in (it.get("facts") or [])[:2]],
        }
        if a.verify_sec and row["event_subtype"] == "bankruptcy" and row["source_key"] == "sec" \
                and row["status"] != "held":
            stats["sec bankruptcy checked"] += 1
            if not verify_bankruptcy(row):
                stats["sec bankruptcy not verified"] += 1
                if row["status"] == "ready":
                    row["status"] = "needs-verification"
        queue.append(row)
    queue.sort(key=lambda r: (-r["priority"], r["date"] or "", r["id"]))
    # near-duplicates inside the queue (same day, country and family, overlapping titles): keep the first
    groups = defaultdict(list)
    for r in queue:
        groups[(r["date"], r["country"], r["family"])].append(r)
    for rows in groups.values():
        for i, r in enumerate(rows):
            for prev in rows[:i]:
                if H.jaccard(H.tokens(r["headline_seed"]), H.tokens(prev["headline_seed"])) >= 0.5:
                    if r["dedupe_status"] == "new":
                        r["dedupe_status"] = "possible-duplicate:queue"
                        r["dedupe_match"] = {"id": prev["id"], "how": "same day, country and family; title overlap"}
                        if r["status"] == "ready":
                            r["status"] = "needs-verification"
                    break
    pilot = pick_pilot(queue)
    out = Path(a.out)
    H.write_jsonl(out / "queue.jsonl", queue)
    H.write_json(out / "pilot-4.json", {
        "schema": "investedia.history-backfill-pilot/v1",
        "about": "Suggested items for a paid pilot: 4 ready, high-priority items that differ in source, region, "
                 "event family and year. Nothing has been generated; no model was called.",
        "items": [{k: r[k] for k in ("id", "priority", "priority_reason", "source", "source_url", "licence_verdict",
                                     "date", "country", "country_name", "region", "entity", "event_type",
                                     "event_subtype", "headline_seed", "facts", "dedupe_status", "status")}
                  for r in pilot]})
    summary = {
        "read": stats["read"], "cleaning_dropped": {k[10:]: v for k, v in stats.items() if k.startswith("cleaning: ")},
        "merged_same_record": stats["merged: same record in several files"],
        "skipped_not_cleared": stats["skipped: source not licence-cleared"],
        "dropped_duplicates_of_published": dropped["duplicate of a published article"],
        "queued": len(queue),
        "by_status": dict(Counter(r["status"] for r in queue)),
        "by_source_status": {s: dict(Counter(r["status"] for r in queue if r["source_key"] == s))
                             for s in sorted({r["source_key"] for r in queue})},
        "by_family_status": {f: dict(Counter(r["status"] for r in queue if r["family"] == f))
                             for f in sorted({r["family"] for r in queue})},
        "by_decade_ready": dict(Counter(H.decade(r["date"][:4]) for r in queue if r["status"] == "ready")),
        "by_region_ready": dict(Counter(r["region"] for r in queue if r["status"] == "ready")),
        "dedupe": dict(Counter(r["dedupe_status"] for r in queue)),
        "check_failures": dict(Counter(re.sub(r"-?\d+ days", "N days", re.sub(r"\d{4}-\d{2}-\d{2}", "DATE",
                                                                                 c.split(";")[0]))[:110]
                                       for r in queue for c in r["checks"]).most_common()),
        "in_rule_built_packets": sum(1 for r in queue if r["pipeline"]),
        "sec_bankruptcy_petition_check": {"checked": stats["sec bankruptcy checked"],
                                          "not_verified": stats["sec bankruptcy not verified"]},
        "top_ready": [{"id": r["id"], "priority": r["priority"], "headline_seed": r["headline_seed"]}
                      for r in queue if r["status"] == "ready"][:15],
        "pilot": [r["id"] for r in pilot],
    }
    H.write_json(out / "queue-summary.json", summary)
    print(json.dumps({k: summary[k] for k in ("read", "queued", "dropped_duplicates_of_published", "by_status")}))


if __name__ == "__main__":
    main()
