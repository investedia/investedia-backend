"""XP4: US Federal Register policy EVENTS for 2000-2015 (trade, sanctions, export controls, major rules).

Reuses the selection rules and record builder of tools/backfill16_fedreg.py (2016-2026) unchanged,
and adds for the 2000-2015 window:
* a hold file for corrections, technical amendments and routine renewals/continuations;
* a per-country-per-year cap (and a tighter cap on AD/CVD orders) so no country dominates;
* near-duplicate detection (AD + CVD orders on the same product/country, repeat titles);
* dedupe against every existing v3 candidate, packet, backfill16 hold, article batch and the
  published draft_ids list (event_id, dedup_keys, Federal Register document number).

Source: Federal Register API (public domain US government work). No Azure, no paid API.

Usage: python tools/historical_v3_fedreg_xp4.py --pub <pub.json> [--years 2000-2015]
Writes data/historical/v3/candidates/fedreg-xp4-2000-2015{,-near-duplicates,-holds,-licence-uncertain}.jsonl.gz
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backfill16_fedreg as fr  # noqa: E402  (also installs the shared validator)
from historical_v3_common import ROOT, write_jsonl  # noqa: E402

# 2000-2015 additions to the shared rules (country names that appear in older sanctions titles,
# extra document fields that supply a second sourced fact for presidential documents).
for _name, _iso in {"Liberia": "LR", "Liberian": "LR", "Cote d'Ivoire": "CI", "Côte d'Ivoire": "CI",
                    "Ivory Coast": "CI", "Sierra Leone": "SL", "Lao People's Democratic Republic": "LA",
                    "Turkmenistan": "TM", "Guinea": "GN", "Western Balkans": "RS", "Bahamas": "BS",
                    "Oman": "OM", "Peru": "PE", "Korea": "KR", "Federal Republic of Yugoslavia": "RS",
                    "Yugoslavia": "RS", "Burmese": "MM", "Serbia and Montenegro": "RS", "Taliban": "AF", "Kimberley": "XX"}.items():
    if _iso != "XX":
        fr.ALIASES.setdefault(_name, _iso)
fr._ALIAS_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(map(re.escape, fr.ALIASES), key=len, reverse=True))
                          + r")(?![A-Za-z])")
fr.FIELDS = fr.FIELDS + ["citation", "proclamation_number"]
fr.ROUTINE_PRES = re.compile(fr.ROUTINE_PRES.pattern + r"|Active Duty|Ready Reserve|Duty Incentive|Waiver Under the "
                             r"Trade Act of 1974|Continuation of Waiver|Waiver Authority|Safeguarding|Space|"
                             r"Classified|Naturalization", re.I)
_orig_build = fr.build


def build(doc, topic, kind):
    """Shared builder plus a citation/signing fact taken from the same Federal Register record."""
    rec = _orig_build(doc, topic, kind)
    # The shared sentence splitter cuts abstracts at "U.S." - drop such fragments rather than keep a broken fact.
    facts = [f for f in rec["facts"] if not (f["kind"] == "context" and (len(f["text"]) < 50 or
                                             re.search(r"\b(U\.S|Inc|No|Co|Corp)\.$", f["text"])))]
    for i, f in enumerate(facts, 1):
        f["id"] = f"F{i}"
    rec["facts"] = facts
    bits = []
    if doc.get("proclamation_number"):
        bits.append(f"Proclamation {doc['proclamation_number']}")
    if doc.get("signing_date") and not doc.get("executive_order_number"):
        bits.append(f"signed on {fr.common.human_date(doc['signing_date'])}")
    if doc.get("citation"):
        bits.append(f"printed at {doc['citation']}")
    if bits:
        n = len(rec["facts"]) + 1
        rec["facts"].append(fr.fact(f"F{n}", "The Federal Register record lists the document as "
                                    + ", ".join(bits) + ".", "S1", "context"))
        rec["fedreg"]["citation"] = doc.get("citation")
        rec["fedreg"]["proclamation_number"] = doc.get("proclamation_number")
        rec["fedreg"]["signing_date"] = doc.get("signing_date")
    return rec


fr.build = build

V3 = ROOT / "data/historical/v3"
OUT = V3 / "candidates"
STEM = "fedreg-xp4-2000-2015"
CAP_COUNTRY_YEAR = 8        # all event types, per primary country per year
CAP_ADCVD_COUNTRY_YEAR = 3  # AD/CVD orders are numerous and repetitive
CAP_US_YEAR = 12            # US-only records (domestic rules, global trade actions) per year
PRIORITY = {"sanctions-executive-action": 0, "trade-presidential-action": 1, "trade-ustr-action": 2,
            "sanctions-regulation": 3, "trade-section232-investigation": 4, "export-controls": 5,
            "major-financial-rule": 6, "trade-adcvd-order": 7, "trade-adcvd-revocation": 8}
HOLD = re.compile(r"Correction|Correcting Amendment|Technical Amendment|Technical Correction|"
                  r"Continuation of|Continuing|Inflation Adjustment|Notice of Continuation", re.I)
# Extra 2000-2015 screen: procedural USTR notices, minor revocations and rule tweaks are not events.
INSIGNIFICANT = {
    "trade-ustr-action": re.compile(r"Request for (Public )?Comments?|Public Comments?|Invitation|Roster|Procurement "
                                    r"Thresholds|Initiation|Notice Regarding|Trade Policy Staff Committee|Waiver of "
                                    r"Discrimin|Reviews?\b|Availability|Environmental|Compliance|Petitions?|Eligibility "
                                    r"for Retroactive|Dispute Settlement Proceeding|Negotiating Objectives|Hearings?|"
                                    r"Possible|Proposed|Preliminary|Annual|Rules of Origin|Textile", re.I),
    "trade-presidential-action": re.compile(r"Modify Duty.Free Treatment Under the Generalized|Notification to "
                                            r"(the )?Congress|Designation of Officers|Assignment of|Anniversary|"
                                            r"Bicentennial|Federal Employment|Offsets|Maximizing the Effectiveness|"
                                            r"Rules of Origin|Section 402|Modify the Harmonized Tariff Schedule|"
                                            r"Modify the Generalized System|Amend the Generalized System|"
                                            r"Efficient and Fair Administration|Interagency Committee", re.I),
    "trade-adcvd-revocation": re.compile(r"Changed Circumstances|Section 129|Partial", re.I),
    "major-financial-rule": re.compile(r"Initial Response|Amendments? to|Extension|Delay|Exemptive|Technical|"
                                       r"Conforming|Recordkeeping|Interim Final", re.I),
    "sanctions-regulation": re.compile(r"Reporting and Procedures Regulations; Foreign Narcotics|Assets Control "
                                       r"Regulations$", re.I),
}
RELEVANT = re.compile(r"Sanction|Blocking Property|National Emergency|Antidumping|Countervailing|"
                      r"Section 301|Section 201|Section 232|Safeguard|Entity List|Export Administration|"
                      r"Tariff|Trade Agreement", re.I)


# ---------------------------------------------------------------- dedupe index
FR_URL = re.compile(r"federalregister\.gov/(?:documents|d|articles)/(?:\d{4}/\d{2}/\d{2}/)?([A-Z]?\d{1,2}-\d+)")
FR_ID = re.compile(r"fedreg-([A-Z]?\d{1,2}-\d+)")


def _walk(obj, ids, keys, docs):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in {"event_id", "draft_id"} and isinstance(v, str):
                ids.add(v)
            elif k in {"dedup_keys", "dedupe_keys"} and isinstance(v, list):
                keys.update(x for x in v if isinstance(x, str))
            elif k == "document_number" and isinstance(v, str):
                docs.add(v)
            else:
                _walk(v, ids, keys, docs)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, ids, keys, docs)
    elif isinstance(obj, str):
        for rx in (FR_URL, FR_ID):
            for m in rx.finditer(obj):
                docs.add(m.group(1))


def _load(path):
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", "replace")
    try:
        yield json.loads(text)
    except ValueError:
        for line in text.splitlines():
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass


def dedupe_index(pub_path):
    ids, keys, docs = set(), set(), set()
    roots = [V3 / "candidates", V3 / "packets", V3 / "backfill16/holds", V3 / "articles"]
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or STEM in path.name or not re.search(r"\.json(l)?(\.gz)?$", path.name):
                continue
            for obj in _load(path):
                _walk(obj, ids, keys, docs)
    if pub_path:
        for art in json.loads(Path(pub_path).read_text()).get("articles", []):
            if art.get("draft_id"):
                ids.add(art["draft_id"])
            _walk({k: art.get(k) for k in ("sources", "dedup_keys", "event_id")}, ids, keys, docs)
    return ids, keys, docs


# ---------------------------------------------------------------- near-duplicate key
def product_key(rec):
    t = rec["fedreg"]["title"].lower()
    t = re.sub(r"notice of |antidumping|countervailing|duty|duties|orders?|and amended final determination|"
               r"amended final determination|of sales at less than fair value|:|;|,", " ", t)
    return re.sub(r"\s+", " ", t).strip()


NAME2ISO = {v["name"]: k for k, v in fr.common.countries().items()}


def run(years, pub):
    ids, keys, docs = dedupe_index(pub)
    print(f"dedupe index: {len(ids)} ids, {len(keys)} keys, {len(docs)} FR document numbers", file=sys.stderr)
    kept, holds, near, dup_existing = [], [], [], 0
    for year in years:
        seen = set()
        cands = []
        for family, cond in fr.FAMILIES.items():
            for doc in fr.query(cond, year):
                num, title = doc["document_number"], doc.get("title") or ""
                if num in seen:
                    continue
                seen.add(num)
                if HOLD.search(title) and RELEVANT.search(title):
                    holds.append({"document_number": num, "title": fr.clean(title), "date": doc["publication_date"],
                                  "url": doc["html_url"], "family": family,
                                  "reason": "correction, technical amendment or routine renewal"})
                    continue
                got = fr.classify(doc, family)
                if not got:
                    continue
                bad = INSIGNIFICANT.get(got[1])
                if bad and bad.search(title):
                    holds.append({"document_number": num, "title": fr.clean(title), "date": doc["publication_date"],
                                  "url": doc["html_url"], "family": family,
                                  "reason": "procedural or minor notice (not a significant event)"})
                    continue
                try:
                    rec = fr.build(doc, *got)
                except ValueError as error:
                    print("skip", num, error, file=sys.stderr)
                    continue
                rec["dedup_keys"] = [f"fedreg:{num}", f"{rec['event_type']}:{NAME2ISO.get(rec['location']['country'])}:{rec['date']}"]
                rec["xp4"] = {"source_family": family, "builder": "tools/historical_v3_fedreg_xp4.py"}
                if len(rec["facts"]) < 2:
                    holds.append({"document_number": num, "title": rec["fedreg"]["title"], "date": rec["date"],
                                  "url": doc["html_url"], "family": family, "reason": "fewer than 2 facts"})
                    continue
                if rec["event_id"] in ids or num in docs or keys.intersection(rec["dedup_keys"]):
                    dup_existing += 1
                    continue
                cands.append(rec)
        # near-duplicates: same product/country title (e.g. AD and CVD orders on the same goods)
        cands.sort(key=lambda r: (PRIORITY.get(r["event_type"], 9), r["date"], r["event_id"]))
        by_key, uniq = {}, []
        for r in cands:
            k = (r["location"]["country"], product_key(r))
            if k in by_key:
                r["near_duplicate_of"] = by_key[k]
                near.append(r)
            else:
                by_key[k] = r["event_id"]
                uniq.append(r)
        # caps
        per_c, per_ad = Counter(), Counter()
        for r in uniq:
            primary = NAME2ISO.get(r["location"]["country"], r["location"]["country"])
            cap = CAP_US_YEAR if primary == "US" else CAP_COUNTRY_YEAR
            ad = r["event_type"].startswith("trade-adcvd")
            if per_c[primary] >= cap or (ad and per_ad[primary] >= CAP_ADCVD_COUNTRY_YEAR):
                holds.append({"document_number": r["fedreg"]["document_number"], "title": r["fedreg"]["title"],
                              "date": r["date"], "url": r["sources"][0]["url"], "family": r["xp4"]["source_family"],
                              "reason": f"country-year cap ({primary} {year})", "record": r})
                continue
            per_c[primary] += 1
            per_ad[primary] += ad
            kept.append(r)
        print(year, "kept", sum(1 for r in kept if r["date"].startswith(str(year))), file=sys.stderr, flush=True)
    kept.sort(key=lambda r: (r["date"], r["event_id"]))
    write_jsonl(OUT / f"{STEM}.jsonl.gz", kept)
    write_jsonl(OUT / f"{STEM}-near-duplicates.jsonl.gz", near)
    write_jsonl(OUT / f"{STEM}-holds.jsonl.gz", holds)
    write_jsonl(OUT / f"{STEM}-licence-uncertain.jsonl.gz", [])  # Federal Register is public domain
    return kept, near, holds, dup_existing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", default="2000-2015")
    ap.add_argument("--pub", default=None, help="published articles JSON (key 'articles', draft_id)")
    args = ap.parse_args()
    a, b = (int(x) for x in args.years.split("-"))
    kept, near, holds, dup = run(range(a, b + 1), args.pub)
    stats = {"kept": len(kept), "near_duplicates": len(near), "holds": len(holds), "dropped_existing_duplicates": dup,
             "by_year": dict(sorted(Counter(r["date"][:4] for r in kept).items())),
             "by_type": dict(Counter(r["event_type"] for r in kept).most_common()),
             "by_primary_country": dict(Counter(r["location"]["country"] for r in kept).most_common())}
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    main()
