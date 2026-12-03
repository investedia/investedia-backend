"""Final audit of v3 historical articles before they count towards the target.

    python tools/historical_v3_audit.py [--write]

An article counts as "final" only when all of these pass:
  editorial  - written by Claude AND accepted by the independent reviewer (rule-built
               fallbacks are not editorially reviewed, so they never count);
  machine    - the generator's machine checks passed;
  zero       - no figure that could be missing data presented as a real zero
               (a level of 0 / 0.0, a fall of 100%, or a change computed from a zero base);
  percent    - every "X% ... from A ... to B" statement in the evidence agrees with A and B
               within the rounding of the printed figures (the true value is computed from
               unrounded source data, so only a gap larger than rounding can explain fails);
  licence    - rights tier A or B with a stated licence basis, and every source has a URL.
Writes data/historical/v3/audit.json with counts and every failing event_id plus reason.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V3 = ROOT / "data/historical/v3"
NUM = r"(-?\d[\d,]*(?:\.\d+)?)"
UNIT = r"(?:\s*(billion|million|thousand|trillion))?"


def value(text, scale):
    v = float(text.replace(",", ""))
    return v * {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}.get(scale or "", 1)


def decimals(text):
    return len(text.split(".")[1]) if "." in text else 0


def _bounds(a_txt, a_sc, b_txt, b_sc):
    a, b = value(a_txt, a_sc), value(b_txt, b_sc)
    ha = 0.5 * 10 ** -decimals(a_txt) * value("1", a_sc)
    hb = 0.5 * 10 ** -decimals(b_txt) * value("1", b_sc)
    if a - ha <= 0:
        return None, None
    if ha / a > 0.05:  # base printed too coarsely (e.g. "US$2 million") to confirm the stated change
        return float("nan"), float("nan")
    c = [(b + sb * hb - (a + sa * ha)) / (a + sa * ha) * 100 for sa in (-1, 1) for sb in (-1, 1)]
    return min(c), max(c)


MONEY = r"(?:US\$|€)?"
# Licensing clearance is separate from factual verification (owner, 4 Dec). Series below are republished by the
# World Bank (WDI/GFDD metadata) but originate with a publisher whose commercial reuse terms are not confirmed.
# Articles citing them stay factually verified and are kept, but are held from publication until cleared.
LICENCE_HOLD = {
    # UN Tourism
    "ST.INT.RCPT.CD": "UN Tourism", "ST.INT.ARVL": "UN Tourism",
    # IMF International Financial Statistics / Balance of Payments / Government Finance / Financial Soundness
    "FP.CPI.TOTL.ZG": "IMF IFS", "PA.NUS.FCRF": "IMF IFS", "FI.RES.TOTL.CD": "IMF IFS", "FR.INR.LEND": "IMF IFS",
    "FS.AST.PRVT.GD.ZS": "IMF IFS", "BN.CAB.XOKA.GD.ZS": "IMF BoP", "BX.KLT.DINV.CD.WD": "IMF BoP",
    "BX.KLT.DINV.WD.GD.ZS": "IMF IFS/BoP", "BX.TRF.PWKR.CD.DT": "IMF BoP", "BX.TRF.PWKR.DT.GD.ZS": "IMF BoP",
    "GC.REV.XGRT.GD.ZS": "IMF GFS", "GC.XPN.TOTL.GD.ZS": "IMF GFS", "GC.DOD.TOTL.GD.ZS": "IMF GFS",
    "FB.AST.NPER.ZS": "IMF FSI", "GFDD.SI.02": "IMF FSI", "GFDD.OI.19": "IMF working paper (Laeven-Valencia)",
    # commercial market-data vendors inside Global Financial Development
    "GFDD.OM.02": "Bloomberg", "GFDD.DM.01": "World Federation of Exchanges / S&P",
}


def licence_holds(article):
    """Publishers whose reuse terms are unconfirmed, for every held series the article cites."""
    held = set()
    for src in article.get("sources", []):
        m = re.search(r"\(([A-Z0-9_.]+)\)", src.get("name", ""))
        if m and m.group(1) in LICENCE_HOLD:
            held.add(f"{m.group(1)} ({LICENCE_HOLD[m.group(1)]})")
    return sorted(held)
DOWN = r"fell|declin|decreas|down|fall|drop|lower"


def percent_checks(text):
    """Yield (stated, lo, hi) for each percentage change stated next to its two levels in one sentence.
    lo/hi bound the change implied by the printed (rounded) levels; percentage-point statements are
    checked as differences. lo is None when the base level could be zero."""
    for sent in re.split(r"(?<=[.;])\s+(?=[A-Z])", text):
        # "was B in Y, up/down P% from A"
        m = re.search(MONEY + NUM + UNIT + r"[^.;%]*?,\s*(up|down) " + NUM + r"% from " + MONEY + NUM + UNIT, sent)
        if m:
            b_txt, b_sc, d, p, a_txt, a_sc = m.groups()
            lo, hi = _bounds(a_txt, a_sc, b_txt, b_sc)
            yield (-float(p) if d == "down" else float(p)), lo, hi
            continue
        # "P points": from A% ... to B% ..., a rise/fall of D percentage points
        m = re.search(r"from " + NUM + r"%[^;]*? to " + NUM + r"%[^;]*?(rise|increase|fall|decline|drop) of " + NUM
                      + r" percentage points", sent)
        if m:
            a_txt, b_txt, d, p = m.groups()
            diff = float(b_txt) - float(a_txt)
            tol = 0.5 * 10 ** -decimals(a_txt) + 0.5 * 10 ** -decimals(b_txt)
            stated = -float(p) if re.match(DOWN, d) else float(p)
            yield stated, diff - tol, diff + tol
            continue
        # "rose/fell P% ... from A ... to B"  or  "from A ... to B ..., a decline/rise of P%"
        p = re.search(r"(rose|fell|grew|declined|increased|decreased|up|down)\s+(?:by\s+)?" + NUM + r"%", sent) \
            or re.search(r"(decline|rise|increase|fall|drop|jump) of " + NUM + r"%", sent)
        m = re.search(r"from " + MONEY + NUM + UNIT + r"(?!\s*%)[^;]*? to " + MONEY + NUM + UNIT + r"(?!\s*%)", sent)
        if p and m and "%" not in sent[m.start():m.end()]:
            a_txt, a_sc, b_txt, b_sc = m.groups()
            lo, hi = _bounds(a_txt, a_sc, b_txt, b_sc)
            yield (-float(p.group(2)) if re.match(DOWN, p.group(1)) else float(p.group(2))), lo, hi


def audit_record(packet_rec, article):
    reasons = []
    if article.get("writer") != "claude":
        reasons.append("editorial:rule-built (not reviewed)")
    rv = article.get("review", {})
    if rv.get("machine_checks") != "pass":
        reasons.append("machine")
    if any(r.startswith("editorial_review") for r in rv.get("reasons", [])):
        reasons.append("editorial:rejected")
    facts = " ".join(f["text"] for f in packet_rec["facts"])
    body = " ".join(article.get("body", [])) + " " + article.get("headline", "")
    for text, where in ((facts, "facts"), (body, "body")):
        if re.search(r"(?:fell|down|decline\w*|drop\w*)\s+(?:by\s+)?100(?:\.0)?%", text):
            reasons.append(f"zero:100% fall in {where}")
        if re.search(r"(?:US\$|€)0(?:\.0+)?(?:\s*(?:million|billion|thousand))?(?![\d.])", text) or \
                re.search(r"(?<![\d.,])0(?:\.0+)? (?:thousand barrels|million metric|billion cubic|billion kilowatt"
                          r"|terawatt|million tonnes|quad)", text):
            reasons.append(f"zero:zero level in {where}")
    for stated, lo, hi in percent_checks(facts):
        if lo is None:
            reasons.append("zero:change from zero or near-zero base")
        elif abs(stated) > 1000 or lo != lo:
            reasons.append(f"percent:imprecise or series break ({stated}%, {lo:.1f}..{hi:.1f})")
        elif not lo - 0.051 <= stated <= hi + 0.051 and not (stated == round(stated) and lo - 0.51 <= stated <= hi + 0.51):
            reasons.append(f"percent:{stated} vs {lo:.2f}..{hi:.2f}")
    rights = article.get("rights", {})
    if rights.get("tier") not in ("A", "B") or not rights.get("basis"):
        reasons.append("licence:tier/basis")
    if any(not s.get("url") for s in article.get("sources", [])) or not article.get("sources"):
        reasons.append("licence:source url")
    return sorted(set(reasons))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    counts, fails, final, cleared, holds = Counter(), {}, 0, 0, {}
    for path in sorted(glob.glob(str(V3 / "articles/*.jsonl.gz"))):
        packet = Path(path).name.replace(".jsonl.gz", "")
        recs = {}
        with gzip.open(V3 / "packets" / f"{packet}.jsonl.gz", "rt") as fh:
            for line in fh:
                r = json.loads(line)
                recs[r["id"]] = r
        with gzip.open(path, "rt") as fh:
            for line in fh:
                art = json.loads(line)
                rec = recs.get(art["id"])
                counts["articles"] += 1
                if rec is None:
                    fails[art["id"]] = ["missing evidence record"]
                    continue
                reasons = audit_record(rec, art)
                for r in reasons:
                    counts[r.split(":")[0] + (":" + r.split(":")[1] if r.startswith(("editorial", "zero")) else "")] += 1
                if reasons:
                    if any(not r.startswith("editorial:rule-built") for r in reasons):
                        fails[rec["event_id"]] = reasons
                else:
                    final += 1
                    held = licence_holds(art)
                    if held:
                        holds[art["draft_id"]] = held
                        for h in held:
                            counts["licence_hold:" + h.split(" ")[0]] += 1
                    else:
                        cleared += 1
    out = {"final_articles": final, "factually_verified": final, "licence_cleared": cleared,
           "licence_held": len(holds), "counts": dict(counts), "failures": fails, "licence_holds": holds}
    if args.write:
        (V3 / "audit.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(json.dumps({"final_articles": final, "licence_cleared": cleared, "licence_held": len(holds),
                      "failing_events": len(fails)}, indent=1))


if __name__ == "__main__":
    main()
