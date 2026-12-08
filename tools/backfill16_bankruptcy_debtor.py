"""Confirm the filer is itself a debtor in SEC Item 1.03 (bankruptcy) records (8 Dec 2026).

An 8-K Item 1.03 is filed when the registrant OR an affiliate enters bankruptcy, but the backfill16 fact always
says "<filer> ... had filed for protection". That was false for Clear Channel Outdoor (its parent iHeartMedia
filed, 2018) and FirstEnergy Corp (its subsidiary FirstEnergy Solutions filed, 2018).

Per SEC bankruptcy record in packets not yet generated (and in hold files, annotation only):
* read the 8-K document cited in S1 (www.sec.gov, cached);
* debtor_verified = True only if a sentence that mentions a petition / Chapter 11 / Chapter 7 / receivership
  names "the Company", "the Registrant" or the filer's name as one of those who filed, and does not describe
  the filer as the parent or an affiliate of the debtor, and is not a later report of an earlier petition
  ("as previously reported, on ..."): there the record date is not the petition date;
* otherwise the record moves to holds/bankruptcy-debtor-unverified.jsonl.gz (kept, never deleted) with the
  matching sentences for an editor.
Packets already generated are not touched (their articles are held by tools/backfill16_package.py unless
debtor_verified is true). Deterministic apart from the cached download; no models.
"""
from __future__ import annotations

import collections
import gzip
import html
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import backfill16_sec as sec  # noqa: E402
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
HOLD = V3 / "backfill16/holds/bankruptcy-debtor-unverified.jsonl.gz"
STATS = collections.Counter()
PETITION = re.compile(r"voluntary petition|chapter 11|chapter 7|chapter 15|receivership|involuntary petition", re.I)
FILED = re.compile(r"\bfiled?\b|\bcommenced\b|\bpetition", re.I)
NOT_DEBTOR = re.compile(r"\b(?:parent|affiliate|majority[- ]owned|indirect(?:ly)? (?:owned|parent)|"
                        r"not (?:a )?(?:debtor|part of|included)|is not a party|was not included)\b", re.I)


def text_of(url):
    raw, _, _ = sec.get(url)
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def core(name):
    words = [w for w in re.findall(r"[A-Za-z0-9&]+", name or "")
             if w.lower() not in {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "llc", "lp", "l",
                                  "p", "plc", "holdings", "holding", "group", "the", "sa", "nv"}]
    return " ".join(words[:2]).lower()


FILING = re.compile(r"\b(?:filed|file|commenced|commence)\b[^.;]{0,80}?(?:voluntary (?:petitions?|cases?)|"
                    r"chapter (?:11|7|15)|cases? under|petitions? for relief|involuntary petition)", re.I)


MONTHS = {m: i for i, m in enumerate(("january february march april may june july august september october november "
                                     "december").split(), 1)}
RE_DAY = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),\s+(\d{4})", re.I)
INTENT = re.compile(r"\b(?:expects?|expected|intends?|intended|anticipates?|plans? to|will file|may file|"
                    r"would file|to be filed|contemplat\w+)\b", re.I)
BAR_DATE = re.compile(r"\bbar date\b|proofs? of claim|deadline to file", re.I)
PETITION_DAYS = 7


def petition_dated(window, record_date):
    """Final Review, 8 Dec 2026: the evidence must show the petition filed within 7 days of the record date
    (Perfumania's 8-K of 13 Oct 2017 re-reported an August petition; PG&E's of 14 Jan 2019 only expected to file;
    Unit Corp's was a bar-date notice). Returns (ok, reason)."""
    d0 = common_date(record_date)
    if BAR_DATE.search(window):
        return False, "bar-date or claims notice, not the petition"
    m = FILING.search(window)
    pre = window[max(0, (m.start() if m else len(window)) - 200):(m.end() if m else len(window))]
    if INTENT.search(pre):
        return False, "states an intention to file, not a filed petition"
    days = []
    for mon, day, year in RE_DAY.findall(window):
        try:
            days.append(abs((date(int(year), MONTHS[mon.lower()], int(day)) - d0).days))
        except ValueError:
            pass
    if not days:
        return False, "no petition date in the evidence"
    if min(days) > PETITION_DAYS:
        return False, f"petition date is {min(days)} days from the record date (later re-report)"
    return True, ""


def common_date(text):
    return date.fromisoformat(text[:10])


def verify(rec):
    """The debtor list is the passage before the first 'filed voluntary petitions' in Item 1.03 (sentence
    splitting fails on 'Inc.'). Verified only if it names the filer ("the Company" or its name) and does not
    describe the filer as a parent or the debtor as its subsidiary or affiliate."""
    url = rec["sources"][0]["url"]
    try:
        text = text_of(url)
    except Exception as error:  # noqa: BLE001
        return False, [f"document unavailable: {error}"[:120]]
    low = text.lower()
    start = low.find("item 1.03")
    item = text[start:] if start >= 0 else text
    m = FILING.search(item[:30000])
    if not m:
        return False, ["no petition passage found"]
    window = item[max(0, m.start() - 700):m.end()]
    wl = window.lower()
    name = core((rec.get("entity") or {}).get("name_at_filing") or rec["entity"]["name"])
    names_filer = re.search(r"the [“\"]?(?:company|registrant|partnership|issuer)\b", wl) or (name and name in wl)
    affiliate = re.search(r"\b(?:parent|affiliate|subsidiar(?:y|ies) of)\b", wl) and not re.search(
        r"\b(?:the company|the registrant)\b[^.]{0,40}\band (?:certain of )?(?:its|their)\b", wl)
    if re.search(r"\bpreviously (?:reported|disclosed|announced)\b", wl):
        return False, ["earlier filing reported again (the record date is not the petition date): " + window[-400:]]
    if names_filer and not affiliate:
        ok, why = petition_dated(window, rec["date"])
        return (True, [window[-450:]]) if ok else (False, [why + ": " + window[-400:]])
    return False, [window[-450:]]


def main(done):
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    held = []
    for name in sorted(seg["packets"]):
        if name in done:
            continue
        path = V3 / f"packets/{name}.jsonl.gz"
        rows = [json.loads(x) for x in gzip.open(path, "rt")]
        keep = []
        for r in rows:
            if r.get("source_key") == "sec" and r["event_type"] == "bankruptcy":   # re-checked: v2 adds the petition-date rule
                ok, evidence = verify(r)
                if ok:
                    r = dict(r, debtor_verified=True, debtor_evidence=evidence[0])
                    STATS["verified"] += 1
                else:
                    held.append(dict(r, status="held", debtor_verified=False, debtor_evidence=evidence,
                                     hold_reason="Item 1.03 debtor not confirmed as the filer (may be a parent or "
                                                 "affiliate); editor to confirm before any article"))
                    STATS["held"] += 1
                    continue
            keep.append(r)
        if keep != rows:
            note = json.loads((V3 / f"packets/{name}.review.json").read_text())["review"]
            plan.write_packet(name, keep, note)
            seg["packets"][name] = len(keep)
        print(name, dict(STATS), flush=True)
    prev = [json.loads(x) for x in gzip.open(HOLD, "rt")] if HOLD.exists() else []
    ids = {r["event_id"] for r in prev}
    with gzip.open(HOLD, "wt") as f:
        for r in prev + [h for h in held if h["event_id"] not in ids]:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    seg["events"] = sum(seg["packets"].values())
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
    print(json.dumps(dict(STATS)), "packet events now", seg["events"])


if __name__ == "__main__":
    main(set(sys.argv[1:]))
