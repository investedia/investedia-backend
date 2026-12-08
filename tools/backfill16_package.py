"""Backfill 2016-2026: build the next publication-package CANDIDATE from ingested articles (8 Dec 2026).

Owner instruction: prepare the reviewed articles for the next publication package as generation progresses, with
final editorial, factual and archive-deduplication checks; enforce every duplicate and licence hold; never export
the NCL Corp draft. Publication itself needs separate owner approval: this tool never writes the release ledger,
the frontend or anything public. Every packaged article stays published=false, editorial_status
awaiting_owner_approval.

Input: data/historical/v3/articles/<packet>.jsonl.gz for backfill16 packets (written by
historical_v3_produce.py ingest from committed drafts) and the evidence records in packets/<packet>.jsonl.gz.

An article enters the candidate only if every gate passes:
  holds       not in any backfill16/holds/*.jsonl.gz, not in EXPORT-EXCLUSIONS.json, record still status=eligible
              in its packet, draft_id == event_id
  licence     historical_v3_audit.licence_holds() empty and no LICENCE_HOLD series anywhere in the article
  factual     historical_v3_audit.audit_record() gives no reason other than "editorial:rule-built (not reviewed)"
              for a model-written draft (that one is answered by this review); deterministic fallbacks are out;
              every number in the headline and body appears in the evidence facts; date and precision unchanged
  editorial   wording rules (article, never story/stories; no "for beginners"), sentence-case headline, headline
              length, direction of change consistent with the evidence, EDGAR name (legal form included) in force on
              the filing date for renamed SEC filers, no unsupported
              superlatives (record/first/highest...), attribution and source URLs present, ai_written set for
              model-written text, company name in force at filing (no later name)
  dedupe      historical_v3_dupcheck: news archive (current frontend main) and existing historical articles give
              no 'duplicate' or 'possible'; no id already in the published bundle; same_event_groups finds no
              second article of the same event inside the package
Output (data/historical/v3/backfill16/package/): candidate.jsonl.gz, rejections.jsonl, editorial-review.jsonl
(the verdict per article), manifest.json (counts, inputs, SHA-256). Deterministic and idempotent.

usage: python3 tools/backfill16_package.py --frontend ../investedia-frontend
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_dupcheck as D  # noqa: E402
from historical_v3_audit import LICENCE_HOLD, audit_record, licence_holds  # noqa: E402

V3 = ROOT / "data/historical/v3"
B16 = V3 / "backfill16"
OUT = B16 / "package"
NOT_REVIEWED = "editorial:rule-built (not reviewed)"
BANNED = [(re.compile(r"\bstor(y|ies)\b", re.I), "wording:story"), (re.compile(r"for beginners", re.I), "wording:for beginners")]
RANK = re.compile(r"\b(?:ranked|against) (\d+)(?:st|nd|rd|th)\b", re.I)
TOP10 = re.compile(r"\btop[ -]10\b", re.I)
RANK_MOVE = re.compile(r"\b(?:drops?|dropped|falls?|fell|slips?|slipped|moves?|moved|climbs?|climbed|rises?|rose)\s+(?:out of|into|to|from)\s+(?:the\s+)?(?:world'?s?\s+|global\s+)?(?:top[ -]10|\d+(?:st|nd|rd|th)\b(?:\s+place)?)", re.I)
SUPERLATIVE = re.compile(r"\b(record|first|highest|lowest|biggest|largest|smallest|best|worst|unprecedented)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")


def rows(path):
    return [json.loads(x) for x in gzip.open(path, "rt")] if path.exists() else []


def numbers(text):
    """Numbers as (integer part, decimals) without thousands separators; years and day numbers included."""
    return [(m.group(1).replace(",", ""), m.group(2) or "") for m in NUMBER.finditer(text)]


def number_supported(num, facts_numbers):
    """A number in the article is supported when the facts carry it exactly, or carry a more precise value that
    rounds to it (an article may say 26% where the fact says 26.2%)."""
    whole, dec = num
    for fw, fd in facts_numbers:
        if fw == whole and fd == dec:
            return True
        if fd and len(fd) > len(dec):
            try:
                # Round half up, as a reader would (18.5% -> 19%); Python's round() rounds halves to even.
                from decimal import Decimal, ROUND_HALF_UP
                q = Decimal(1).scaleb(-len(dec))
                if Decimal(f"{fw}.{fd}").quantize(q, rounding=ROUND_HALF_UP) == Decimal(f"{whole}.{dec}" if dec else whole):
                    return True
                # The fact itself is rounded: 23.5% printed for a true 23.46%. A coarser figure is supported when
                # some value that prints as the fact also rounds to it (23% and 24% both, for a printed 23.5%).
                f_val, half = Decimal(f"{fw}.{fd}"), Decimal(5).scaleb(-len(fd) - 1)
                target = Decimal(f"{whole}.{dec}" if dec else whole)
                if abs(target - f_val) <= Decimal(5).scaleb(-len(dec) - 1) + half:
                    return True
            except ValueError:
                pass
    return False


UP = re.compile(r"\b(up|rose|rise|rises|risen|higher|increase\w*|jump\w*|surge\w*|grew|grow\w*|gain\w*|climb\w*|soar\w*)\b", re.I)
DOWN = re.compile(r"\b(down|fell|fall|falls|lower|decrease\w*|drop\w*|declin\w*|slump\w*|shrank|shrink\w*|plung\w*|tumbl\w*)\b", re.I)
TITLE_WORDS = {"reports", "revenue", "billion", "million", "net", "profit", "loss", "filing", "in", "of", "for", "to",
               "and", "rises", "falls", "jumps", "drops", "reaches", "fiscal", "year", "quarter"}


SMALL = {"the", "and", "for", "from", "with", "into", "its", "per", "via", "over", "after", "than", "plc", "inc", "llc"}
STOP_T = {"the", "of", "and", "a", "an", "in", "on", "for", "to", "its", "it", "by", "with", "was", "were", "is", "at",
          "as", "that", "this", "from", "had", "has", "be", "which", "same", "company"}


def tokens(text):
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP_T}


def direction(text):
    return bool(UP.search(text)), bool(DOWN.search(text))


# Brands really written in capitals: the Azure session's keep-list (backfill16_name_case.KEEP, used to fix record
# casing) plus its hyphenated parts (JELD-WEN), and a few more.
try:
    from backfill16_name_case import KEEP as _KEEP
except ImportError:
    _KEEP = set()
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
EV_DATE = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})")
INTENT = re.compile(r"\b(expect|intend|anticipate|plan)s?\b[^.]{0,60}\bfile", re.I)
FILED = re.compile(r"\b(filed|commenced)\b[^.]{0,80}\b(petitions?|cases?|chapter 11|chapter 7)\b|\bvoluntary petitions?\b", re.I)


def _evdate(m):
    import datetime
    return datetime.date(int(m[2]), MONTHS[m[0].lower()], int(m[1]))


def _isodate(s):
    import datetime
    return datetime.date.fromisoformat(s[:10])


EXTREME = re.compile(r"(?:by|rose|fell|up|down|increased|decreased|declined|surged|plunged|dropped|jumped|grew)\s+(?:by\s+)?(\d+(?:\.\d+)?)%", re.I)
SHARE_WORDING = re.compile(r"(coal|gas|hydro|solar|wind|nuclear|oil)[a-z ]* (electricity )?generation (increased|decreased|rose|fell|declined) to \d+(\.\d+)?%", re.I)
LOWER_BRANDS = {"hhgregg", "ebay", "iphone", "irobot", "ishares", "e.on"}
BRAND_CAPS = {"YETI", "AECOM", "IDEX", "NACCO", "AMERCO", "NVIDIA", "USANA", "HSBC"} | set(_KEEP) | {
    p for k in _KEEP for p in re.split(r"[-&]", k) if len(p) >= 4}


def name_check(rec, used):
    """EDGAR name in force on the filing date, legal form included (ILG, Inc. in March 2018, not ILG, LLC).
    Only for records with former names; uses the cached EDGAR client of backfill16_name_at_filing."""
    ent = rec.get("entity") or {}
    if rec.get("source_key") != "sec" or not ent.get("former_names") or not ent.get("cik"):
        return None
    import backfill16_name_at_filing as N
    dated, _former = N.name_on(int(ent["cik"]), rec["date"])
    flat = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())
    if dated and flat(dated) != flat(used):
        return dated
    return None


def editorial_and_factual(rec, art, check_names=False):
    reasons = []
    text = " ".join([art.get("headline", "")] + list(art.get("body", [])))
    facts = " ".join(f["text"] for f in rec["facts"])
    for rx, why in BANNED:
        if rx.search(text):
            reasons.append(why)
    if len(art.get("headline", "")) > 120:
        reasons.append("editorial:headline over 120 characters")
    # Rankings (EIA energy shifts, 8 Dec 2026): "ranked 1st among countries" supports "largest"/"biggest"/"first";
    # "ranked 11th ... against 10th" supports "top 10". Rank moves ("drops out of the top 10") are not value moves.
    ranks = {int(n) for n in RANK.findall(facts)}
    for word in {w.lower() for w in SUPERLATIVE.findall(text)}:
        if word in ("largest", "biggest", "first") and re.search(r"\branked 1st\b", facts, re.I):
            continue
        # "first time since 1998" is supported by a fact that the level was "last ... in (April) 1998".
        if word == "first" and all(re.search(rf"\blast\b[^.]{{0,40}}\b{y}\b", facts, re.I)
                                   for y in re.findall(r"\bfirst time since (\d{4})\b", text, re.I) or ["-"]):
            continue
        if not re.search(rf"\b{word}\b", facts, re.I):
            reasons.append(f"editorial:unsupported '{word}'")
    fnums = numbers(facts + " " + rec.get("date", "") + (" 10" if ranks and min(ranks) <= 10 < max(ranks) and TOP10.search(text) else ""))
    missing = sorted({"".join((w, "." + d if d else "")) for w, d in numbers(text) if not number_supported((w, d), fnums)})
    if missing:
        reasons.append("factual:number not in evidence " + ",".join(missing[:5]))
    if art.get("date") != rec.get("date") or art.get("date_precision") != rec.get("date_precision"):
        reasons.append("factual:date changed")
    if not art.get("attribution") or not art.get("sources") or any(not s.get("url") for s in art["sources"]):
        reasons.append("attribution:missing")
    if art.get("writer") != "deterministic" and art.get("ai_written") is not True:
        reasons.append("disclosure:ai_written not set")
    # Direction: a headline or paragraph must not say the opposite of the evidence (ILG revenue "down" when the
    # filing says 31.7% higher).
    fu, fd = direction(facts)
    for part in [art.get("headline", "")] + list(art.get("body", [])):
        pu, pd = direction(RANK_MOVE.sub(" ", part))
        if (pu and not pd and fd and not fu) or (pd and not pu and fu and not fd):
            reasons.append("factual:direction contradicts evidence")
            break
    # Headlines start with a capital (31 published 8 Dec started lowercase: "salesforce com inc ...",
    # "presidential document on ..."); brands written in lower case are listed in LOWER_BRANDS.
    hl = art.get("headline", "")
    if hl[:1].islower() and hl.split()[0].strip(",.:;").lower() not in LOWER_BRANDS:
        reasons.append("editorial:headline starts lowercase")
    if re.search(r"\b(ipo|sec|gdp|us|uk|eu)\b", hl):
        reasons.append("editorial:lowercase acronym in headline")
    words = art.get("headline", "").split()
    content = [w.strip(",.:;'\"()") for w in words[1:]]
    content = [w for w in content if len(w) >= 3 and w.isalpha() and w.lower() not in SMALL]
    if (sum(1 for w in words[1:] if w[:1].isupper() and w.lower().strip(",.") in TITLE_WORDS) >= 2
            or (len(content) >= 3 and all(w[:1].isupper() for w in content))):
        reasons.append("editorial:title-case headline (newsroom style is sentence case)")
    # Every body sentence must come from the evidence: a sentence the model added (Breitburn "reported this
    # revenue prior to its bankruptcy filing"; Clear Channel "reported this figure in the same filing") is not in
    # any fact and may be false, even without numbers.
    fact_tokens = [tokens(f["text"]) for f in rec["facts"]]
    for para in art.get("body", []):
        for sent in re.split(r"(?<=[.;])\s+(?=[A-Z])", para):
            st = tokens(sent)
            if len(st) >= 4 and max((len(st & ft) / len(st) for ft in fact_tokens), default=0) < 0.6:
                reasons.append("editorial:sentence not in evidence: " + sent[:70])
                break
    # SEC 8-K Item 1.03 is filed when the registrant OR an affiliate enters bankruptcy (Clear Channel Outdoor's
    # 8-K reported its parent iHeartMedia's case; FirstEnergy Corp's reported FirstEnergy Solutions'). The record
    # cannot tell which, so bankruptcy articles wait until the debtor is verified from the filing text.
    if rec.get("source_key") == "sec" and rec.get("event_type") == "bankruptcy" and not rec.get("debtor_verified"):
        reasons.append("factual:bankruptcy debtor not verified (Item 1.03 may report an affiliate's case)")
    # The debtor evidence must show a petition filed on (about) the article's date. Live check 8 Dec 2026 found 6
    # published articles dated from a later 8-K re-reporting the petition (Perfumania, Pier 1, Unit Corp, Ultra
    # Petroleum) or from a notice of intention to file (PG&E, 14 Jan 2019).
    if rec.get("source_key") == "sec" and rec.get("event_type") == "bankruptcy" and rec.get("debtor_verified"):
        ev = rec.get("debtor_evidence") or ""
        when = [_evdate(m) for m in EV_DATE.findall(ev)]
        if when and min(abs((d - _isodate(rec["date"])).days) for d in when) > 7:
            reasons.append("factual:bankruptcy petition date in the filing differs from the article date")
        elif INTENT.search(ev) and not FILED.search(ev):
            reasons.append("factual:bankruptcy filing states an intention to file, not a petition")
        elif not FILED.search(ev):
            reasons.append("factual:bankruptcy evidence does not show a petition")
    # Statistical series (EIA, FAOSTAT, WDI, Ember, BIS): a stated one-year change of 75% or more is held for an
    # editor, since such moves are often source breaks (redenomination, reporting changes) rather than events
    # (8 Dec 2026: Zimbabwe exports "+206.9%", Mali oranges "-81.4%"). Not a rejection of the record.
    if rec.get("source_key") not in ("sec",) and not (rec.get("event_id") or "").startswith(("sec-", "fedreg")):
        lead = art.get("headline", "") + " " + (list(art.get("body", [])) or [""])[0]
        big = [float(x) for x in EXTREME.findall(lead)]
        if big and max(big) >= 75:
            reasons.append("review:extreme change (>=75%), editor to confirm it is not a source break")
    if SHARE_WORDING.search(art.get("headline", "")):
        reasons.append("editorial:share described as generation (say 'share of electricity')")
    ent = rec.get("entity") or {}
    at, now = ent.get("name_at_filing"), ent.get("name")
    if check_names:
        dated = name_check(rec, at or now)
        if dated:
            reasons.append(f"factual:name at filing was {dated}")
    if at and now and at != now and now not in at and now in text:
        reasons.append("factual:later company name used")
    # EDGAR stores many names in capitals ("MULTI COLOR Corp", "KEMPER Corp"); copied into a headline they are
    # wrong casing, not a brand style. Brands that really are written in capitals are listed in BRAND_CAPS.
    for word in sorted({w for n in (at, now) if n for w in re.findall(r"\b[A-Z]{4,}\b", n)}):
        if word not in BRAND_CAPS and re.search(rf"\b{word}\b", text):
            reasons.append(f"editorial:EDGAR capitals in company name ({word})")
            break
    return reasons


PACKAGE_SEGMENTS = ("backfill16-2016-2026", "energy2-markets", "energy3", "codex-balanced", "wdi-xp2", "pinkannual-xp5",
                    "bis-xp3", "fedreg-xp4", "bisfx-xp7")


def article_run(packet):
    """Workflow run id named by the commit that last wrote articles/<packet>.jsonl.gz ("... (run 48052117391) ...")."""
    msg = subprocess.run(["git", "log", "-1", "--format=%B", "--", f"data/historical/v3/articles/{packet}.jsonl.gz"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    m = re.search(r"\brun (\d{8,})", msg)
    return m.group(1) if m else None


def _cik(draft_id):
    m = re.match(r"sec-(?:bk|[a-z-]+?)-(\d{3,10})-", draft_id or "")
    return m.group(1) if m else None


def _cc(cc):
    return {"XM": "EA", "EU": "EA", "U2": "EA", "EMU": "EA"}.get((cc or "").upper(), (cc or "").upper())


def _rate(text):
    m = re.search(r"\bto (-?\d+(?:\.\d+)?)%", text or "")
    return float(m.group(1)) if m else None


def published_event_index(front):
    """Published history articles keyed for event-level dedupe (8 Dec 2026: 11 live batch-15 articles repeated
    older ones under different source ids: SEC bankruptcies dated from later 8-Ks, BIS rate moves also in
    batch-1/batch-7). Returns {"bk": {cik: [dates]}, "rate": {iso2: [(date, level)]}}."""
    out = {"bk": {}, "rate": {}}
    hidx = front / "assets/history/index.json"
    if not hidx.exists():
        return out
    idx = json.loads(hidx.read_text())
    for sh in idx.get("articles", []):
        for a in json.loads((front / "assets/history" / sh["file"]).read_text())["rows"]:
            d = a.get("draft_id") or ""
            if "bankrupt" in a.get("event_type", "") and _cik(d):
                out["bk"].setdefault(_cik(d), []).append(_isodate(a["date"]))
            if "policy rate" in a.get("headline", "").lower() or "cbpol" in d or "base rate" in a.get("headline", "").lower() \
                    or "refinancing" in a.get("headline", "").lower():
                lvl = _rate(a.get("headline")) if _rate(a.get("headline")) is not None else _rate(" ".join(a.get("body") or [])[:300])
                ccs = set(a.get("countries") or [])
                m = re.match(r"(?:bis-cbpol-)?([a-zA-Z]{2})-cbpol|bis-cbpol-([A-Z]{2})", d)
                if m:
                    ccs.add((m.group(1) or m.group(2)).upper())
                for cc in ccs:
                    out["rate"].setdefault(_cc(cc), []).append((_isodate(a["date"]), lvl))
    for sh in idx.get("articles", []):
        for a in json.loads((front / "assets/history" / sh["file"]).read_text())["rows"]:
            for src in a.get("sources") or []:
                m = ACCESSION.search(src.get("url") or "")
                if m:
                    out.setdefault("acc", {}).setdefault(m.group(2), set()).add(m.group(1))
    return out


ACCESSION = re.compile(r"/Archives/edgar/data/(\d+)/(\d{18})/")


def published_event_match(rec, pub):
    """Same company bankruptcy within 120 days, or same country policy-rate move to the same level within 31 days."""
    d = _isodate(rec["date"])
    if rec.get("event_type") == "bankruptcy" and _cik(rec.get("event_id")):
        for x in pub["bk"].get(_cik(rec["event_id"]), []):
            if abs((x - d).days) <= 120:
                return f"(bankruptcy, CIK {_cik(rec['event_id'])}, {x})"
    # A joint 8-K filed by a parent and its subsidiary (Hertz Global / Hertz Corp, Ferrellgas Partners / Ferrellgas
    # L P) is one event: the same accession already published under another CIK is a duplicate.
    for src in rec.get("sources") or []:
        m = ACCESSION.search(src.get("url") or "")
        if m and pub.get("acc", {}).get(m.group(2), set()) - {m.group(1)}:
            return f"(same filing {m.group(2)} already published for CIK {sorted(pub['acc'][m.group(2)])[0]})"
    if "cbpol" in (rec.get("event_id") or ""):
        lvl = _rate(" ".join(f["text"] for f in rec.get("facts", [])[:1]))
        for cc in rec.get("countries") or []:
            for x, l in pub["rate"].get(_cc(cc), []):
                if abs((x - d).days) <= 31 and (lvl is None or l is None or abs(l - lvl) < 1e-9):
                    return f"(policy rate, {cc}, {x})"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frontend", default="/home/user/investedia-frontend")
    args = ap.parse_args()
    front = Path(args.frontend)
    archive = D.Archive(front / "assets/globe/library-index")
    hist = D.Historical(front / "data/historical-articles")
    published = set()
    hidx = front / "assets/history/index.json"
    if hidx.exists():
        idx = json.loads(hidx.read_text())
        for f in idx.get("library", []):
            published |= {r["id"] for r in json.loads((front / "assets/history" / f["file"]).read_text())}
    pub_events = published_event_index(front)
    queue = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    # Segments whose drafts go into the package: the 2016-2026 backfill and, since 8 Dec 2026, energy2-markets
    # (EIA public domain + World Bank WDI national-accounts series, CC BY 4.0; 0290-0294).
    packets = sorted(p for s in queue["segments"] if s["name"] in PACKAGE_SEGMENTS for p in (s.get("packets") or {}))
    # Holds live in backfill16/holds and, since 8 Dec 2026, also data/historical/v3/holds (large-change review).
    held = {r["event_id"]: p.name for d in (B16 / "holds", V3 / "holds") if d.exists()
            for p in sorted(d.glob("*.jsonl.gz")) for r in rows(p)}
    excl = json.loads((B16 / "EXPORT-EXCLUSIONS.json").read_text())
    excluded = {e["event_id"]: e["reason"] for e in excl["events"]}
    # Runs the owner superseded (0300-0313 re-run, 8 Dec 2026): a packet's articles count only if the commit that
    # last wrote them names a different run.
    superseded = {}
    for s_ in excl.get("superseded_runs", []):
        superseded.setdefault(s_["packet"], set()).add(str(s_["run"]).rsplit("/", 1)[-1])

    accepted, rejected, verdicts, stats = [], [], [], Counter()
    for packet in packets:
        recs = {r["id"]: r for r in rows(V3 / f"packets/{packet}.jsonl.gz")}
        arts = rows(V3 / f"articles/{packet}.jsonl.gz")
        if not arts:
            stats["packets without ingested articles"] += 1
            continue
        if packet in superseded:
            run = article_run(packet)
            if run is None or run in superseded[packet]:
                stats["packets skipped: articles from a superseded run"] += 1
                continue
        stats["packets with articles"] += 1
        for art in arts:
            stats["articles seen"] += 1
            eid = art.get("draft_id")
            rec = recs.get(art.get("id"))
            reasons = []
            if eid in excluded:
                reasons.append("hold:export exclusion (" + excluded[eid][:60] + ")")
            if eid in held:
                reasons.append("hold:" + held[eid])
            if rec is None or rec["event_id"] != eid:
                reasons.append("hold:no current evidence record")
            elif rec.get("status") != "eligible":
                reasons.append("hold:record not eligible")
            if rec is not None and not reasons:
                audit = audit_record(rec, art)
                model_written = art.get("writer") not in (None, "deterministic")
                reasons += [r for r in audit if not (r == NOT_REVIEWED and model_written)]
                if not model_written:
                    reasons.append("editorial:deterministic fallback")
                if licence_holds(art) or any(s in json.dumps(art) for s in LICENCE_HOLD):
                    reasons.append("licence:held series")
                reasons += editorial_and_factual(rec, art, check_names=True)
                hv, href = hist.check(rec)
                av, aref = D.check(rec, archive)
                if hv in ("duplicate", "possible"):
                    reasons.append(f"dedupe:historical {hv} " + ",".join(x["id"] for x in href[:2]))
                if av in ("duplicate", "possible"):
                    reasons.append(f"dedupe:news {av} " + ",".join(str(x.get("id")) for x in aref.get(av, [])[:2]))
                if art["id"] in published:
                    reasons.append("dedupe:id already published")
                same = published_event_match(rec, pub_events)
                if same:
                    reasons.append("dedupe:same event already published " + same)
            if reasons:
                rejected.append({"event_id": eid, "id": art.get("id"), "packet": packet, "reasons": reasons})
                for r in reasons:
                    stats["rejected:" + r.split(" ")[0].split("(")[0]] += 1
            else:
                accepted.append((packet, rec, art))
            verdicts.append({"event_id": eid, "packet": packet, "verdict": "accept" if not reasons else "reject",
                             "reasons": reasons, "reviewer": "unified-library session, automated final checks"})

    # Same underlying event twice inside the package: keep the first by the parent rule, reject the others.
    keep_ids = {a["id"] for _p, _r, a in accepted}
    for strength, group in D.same_event_groups([r for _p, r, _a in accepted]):
        if strength != "same":
            continue
        keep = max(group, key=lambda r: (D.parent_score(r), [-ord(c) for c in r["event_id"]]))
        for r in group:
            if r is not keep and r["id"] in keep_ids:
                keep_ids.discard(r["id"])
                rejected.append({"event_id": r["event_id"], "id": r["id"], "reasons": [f"dedupe:same event as {keep['event_id']}"]})
                stats["rejected:dedupe:same event in package"] += 1
    # Same filing (accession) under two CIKs inside the package: keep the parent (lower parent rule rank first).
    by_acc = {}
    for _p, r, a in accepted:
        for src in r.get("sources") or []:
            m = ACCESSION.search(src.get("url") or "")
            if m and a["id"] in keep_ids:
                by_acc.setdefault(m.group(2), []).append(r)
    for accn, group in by_acc.items():
        if len({ACCESSION.search(s["url"]).group(1) for g in group for s in g["sources"] if ACCESSION.search(s.get("url") or "")}) < 2:
            continue
        keep = max(group, key=lambda r: (D.parent_score(r), [-ord(c) for c in r["event_id"]]))
        for r in group:
            if r is not keep and r["id"] in keep_ids:
                keep_ids.discard(r["id"])
                rejected.append({"event_id": r["event_id"], "id": r["id"], "reasons": [f"dedupe:same filing {accn} as {keep['event_id']}"]})
                stats["rejected:dedupe:same filing in package"] += 1
    final = [dict(a, editorial_status="awaiting_owner_approval", published=False,
                  package={"packet": p, "checks": "editorial, factual, licence, holds, archive dedupe: pass"})
             for p, _r, a in accepted if a["id"] in keep_ids]
    final.sort(key=lambda a: (a["date"], a["id"]))

    OUT.mkdir(parents=True, exist_ok=True)
    cand = OUT / "candidate.jsonl.gz"
    with gzip.GzipFile(cand, "wb", mtime=0) as fh:
        for a in final:
            fh.write((json.dumps(a, sort_keys=True, ensure_ascii=False) + "\n").encode())
    (OUT / "rejections.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in
                                                  sorted(rejected, key=lambda r: (r.get("packet") or "", r["event_id"]))))
    (OUT / "editorial-review.jsonl").write_text("".join(json.dumps(v, sort_keys=True) + "\n" for v in verdicts))
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    fhead = subprocess.run(["git", "rev-parse", "HEAD"], cwd=front, capture_output=True, text=True).stdout.strip()
    manifest = {
        "schema": "investedia.historical-package-candidate/v1",
        "status": "CANDIDATE - not published; publication needs separate owner approval (release ledger)",
        "inputs": {"backend_commit": head, "frontend_commit": fhead, "news_archive_rows": archive.rows,
                   "historical_rows": hist.rows, "published_bundle_ids": len(published),
                   "holds": len(held), "export_exclusions": sorted(excluded)},
        "articles": len(final), "rejected": len(rejected),
        "by_packet": dict(sorted(Counter(a["package"]["packet"] for a in final).items())),
        "by_year": dict(sorted(Counter(a["date"][:4] for a in final).items())),
        "by_source": dict(sorted(Counter(a["sources"][0]["name"].split(",")[0].split("(")[0].strip()
                                         for a in final).items())),
        "stats": dict(sorted(stats.items())),
        "candidate_sha256": hashlib.sha256(cand.read_bytes()).hexdigest(),
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({k: manifest[k] for k in ("articles", "rejected", "by_packet", "stats")}, indent=1))


if __name__ == "__main__":
    main()
