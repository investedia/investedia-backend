"""Sentence-case headline seeds and round-half-up percentages in unrun packets (Final Review, 8 Dec 2026).

* fedreg-xp4: seeds copied official Federal Register titles in Title Case ("Imposing Additional Sanctions With
  Respect To North Korea"), which the newsroom gate rejects. A word keeps its capital only if it is an acronym, the
  first word, or a word that never appears in lower case mid-sentence across all packet facts but does appear
  capitalised (names: Korea, Liberian, Taylor, Cuban). The official title stays verbatim, quoted, in the facts.
* pinkannual-xp5: seed percentages now round half up from the fact's one-decimal change (18.5% -> 19%,
  -25.5% -> 26%), never truncate or round half to even.
Deterministic; no network, no models.
"""
from __future__ import annotations

import collections
import glob
import gzip
import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
COMMON = {"former", "governments", "government", "imposing", "certain", "additional", "termination", "blocking",
          "property", "persons", "national", "emergency", "implementation", "agreement", "trade", "free"}
WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def vocabulary():
    low, cap = collections.Counter(), collections.Counter()
    for p in glob.glob(str(V3 / "packets/*.jsonl.gz")):
        for line in gzip.open(p, "rt"):
            for f in json.loads(line).get("facts", []):
                text = re.sub(r'"[^"]*"|“[^”]*”', "", f["text"])
                for sentence in re.split(r"(?<=[.;:])\s+", text):
                    for w in WORD.findall(sentence)[1:]:
                        (low if w.islower() else cap)[w.lower()] += 1
    return low, cap


def sentence_case(text, low, cap):
    out, first = [], True
    for tok in re.split(r"(\s+)", text):
        m = WORD.match(tok)
        if not m:
            out.append(tok)
            continue
        w = m.group(0)
        keep = first or w.isupper() and len(w) > 1 or (low[w.lower()] == 0 and cap[w.lower()] > 0
                                                              and w.lower() not in COMMON)
        out.append(tok if keep else tok[:m.start()] + w.lower() + tok[m.end():])
        first = False
    return "".join(out)


def product_of(title, country):
    """'Certain Crystalline Silicon Photovoltaic Products From Taiwan: ...' -> 'crystalline silicon photovoltaic products'."""
    m = re.match(r"(?:Notice of )?(?:Antidumping|Countervailing)?[^:]*?:?\s*(.+?)\s+[Ff]rom\s", title)
    if not m:
        return None
    prod = re.sub(r"^(?:certain|final results of [^:]*?:?)\s*", "", m.group(1).strip(), flags=re.I)
    return prod.lower() if 3 <= len(prod) <= 60 else None


def fedreg_seed(rec, low=None, cap=None):
    """Seed from the record's structured fields, not the official title (Title Case, and automatic re-casing
    gets names wrong: 'andean trade Promotion'). The official title stays verbatim, quoted, in the facts."""
    full = re.search(r'"([^"]+)"', rec["facts"][0]["text"])
    title = full.group(1) if full else rec["headline_seed"]
    country = rec["location"]["country"]
    about = "" if country == "United States" else f" involving {country}"
    year = rec["date"][:4]
    eo = (rec.get("fedreg") or {}).get("executive_order_number")
    duty = "countervailing duty" if re.search(r"countervailing", title, re.I) else "anti-dumping duty"
    prod = product_of(title, country)
    on = f" on {prod} from {country}" if prod else (f" on imports from {country}" if about else "")
    et = rec["event_type"]
    head = {
        "sanctions-executive-action": f"US executive order{' ' + str(eo) if eo else ''} on sanctions{about}",
        "sanctions-regulation": f"US Treasury sanctions rule{about.replace('involving', 'concerning')}",
        "trade-adcvd-order": f"US issues {duty} order{on}",
        "trade-adcvd-revocation": f"US revokes {duty} order{on}",
        "trade-presidential-action": f"US presidential trade action{about.replace('involving', 'concerning')}",
        "trade-ustr-action": f"US Trade Representative action{about.replace('involving', 'concerning')}",
        "export-controls": f"US export-control rule{about.replace('involving', 'concerning')}",
    }.get(et)
    if not head:
        return rec["headline_seed"]
    if len(head) > 105:
        head = head[:103].rsplit(" ", 1)[0]
    return f"{head} ({year})"


def half_up(x):
    return int(Decimal(str(abs(x))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pink_seed(rec):
    m = re.search(r"a change of ([+\-−]?\d+(?:\.\d+)?)%", " ".join(f["text"] for f in rec["facts"]))
    if not m:
        return rec["headline_seed"]
    return re.sub(r"\b\d+%", f"{half_up(float(m.group(1).replace('−', '-')))}%", rec["headline_seed"], count=1)


def main(done):
    low, cap = vocabulary()
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    stats = collections.Counter()
    for seg in q["segments"]:
        fix = {"fedreg-xp4": lambda r: fedreg_seed(r, low, cap), "pinkannual-xp5": pink_seed}.get(seg["name"])
        if not fix:
            continue
        for name in seg["packets"]:
            if name in done:
                continue
            path = V3 / f"packets/{name}.jsonl.gz"
            rows = [json.loads(x) for x in gzip.open(path, "rt")]
            out = []
            for r in rows:
                new = fix(r)
                if new != r["headline_seed"]:
                    stats[seg["name"]] += 1
                    r = dict(r, headline_seed=new, headline_seed_original=r["headline_seed"])
                out.append(r)
            if out != rows:
                plan.write_packet(name, out, json.loads((V3 / f"packets/{name}.review.json").read_text())["review"])
    print(dict(stats))


if __name__ == "__main__":
    main(set(sys.argv[1:]))
