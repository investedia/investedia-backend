"""Rebuild backfill16 SEC annual-results records from the ORIGINAL annual report (8 Dec 2026).

Problem fixed: the SEC adapter took each figure from the XBRL *frames* API. For a calendar year, frames return the
value from the latest filing that reported that period, which is often a restated comparative in a later 10-K. The
records then cited that later accession with the original report's filing date and document name, so the link was
broken and the figure could differ from what the company originally reported.

This tool, per record in the generation packets (never the hold files):
* finds the original annual report (first 10-K/20-F/40-F/10-KT filed after the fiscal year end), from EDGAR submissions;
* reads current AND prior-year revenue and net income from XBRL companyfacts entries whose accession is that report;
* re-applies the adapter's thresholds (revenue change >= 25% from unrounded values; net-income sign change with
  |value| >= $50m in both years);
* rewrites facts (event fact plus up to two context facts, all from the same filing) and cites the correct accession.

Records that no longer qualify, or now need editorial review (rise >= 100% or fall >= 60%), move out of the packets
into new files under backfill16/holds/ (kept, never deleted). Deterministic; no models.
"""
from __future__ import annotations

import collections
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import backfill16_sec as sec  # noqa: E402
import historical_v3_common as common  # noqa: E402

V3 = ROOT / "data/historical/v3"
ANNUAL = {"revenue-surge", "revenue-slump", "earnings-loss", "earnings-turnaround"}
FORMS = {"10-K", "20-F", "40-F", "10-KT"}
STATS = collections.Counter()
_facts, _subs = {}, {}


def companyfacts(cik):
    if cik not in _facts:
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        try:
            full, sha, at = sec.get_json(url)
            # keep only the revenue and net-income tags: full companyfacts files are large and exhausted memory
            keep = {t for _, t in sec.REV_TAGS + sec.NI_TAGS}
            data = {"facts": {tax: {t: v for t, v in tags.items() if t in keep}
                              for tax, tags in full.get("facts", {}).items()}}
            del full
        except Exception:  # noqa: BLE001
            data, sha, at = None, None, None
        _facts[cik] = (data, url, sha, at)
    return _facts[cik]


def subs(cik):
    if cik not in _subs:
        try:
            data, rows, ref = sec.submissions(cik)
            _subs[cik] = ({"name": data.get("name")}, [r for r in rows if r["form"] in FORMS], ref)
        except Exception:  # noqa: BLE001
            _subs[cik] = None
    return _subs[cik]


def values_in(data, tags, accn):
    """{end: value} for one tag, using only annual-duration entries filed in this accession (first tag with 2 ends)."""
    for taxonomy, tag in tags:
        units = (data.get("facts", {}).get(taxonomy, {}).get(tag, {}).get("units", {}).get("USD") or [])
        got = {}
        for e in units:
            if e.get("accn") != accn or not e.get("start"):
                continue
            days = (common.date.fromisoformat(e["end"]) - common.date.fromisoformat(e["start"])).days
            if 350 <= days <= 380:
                got.setdefault(e["end"], e["val"])
        if len(got) >= 2:
            return f"{taxonomy}:{tag}", got
    return None, {}


def word(v):
    return "profit" if v > 0 else "loss"


def rebuild(rec):
    cik = int(rec["entity"]["cik"])
    got = subs(cik)
    data, cf_url, cf_sha, cf_at = companyfacts(cik)
    if not got or not data:
        return None, "source unavailable"
    sub, rows, (s_url, s_sha, s_at) = got
    row = next((r for r in rows if r["filingDate"] == rec["date"] and r["form"] in FORMS), None)
    if not row:
        return None, "original annual report not found for the record date"
    accn = row["accessionNumber"]
    rtag, rev = values_in(data, sec.REV_TAGS, accn)
    ntag, ni = values_in(data, sec.NI_TAGS, accn)
    ends = sorted(set(rev) | set(ni))
    if len(ends) < 2:
        return None, "original filing lacks two annual periods in XBRL"
    cur_end = ends[-1]
    prev_end = max((e for e in ends if e < cur_end and 330 <= (common.date.fromisoformat(cur_end)
                                                                - common.date.fromisoformat(e)).days <= 400),
                   default=None)
    if not prev_end:
        return None, "no prior-year comparative in the original filing"
    rc, rp, nc, np_ = rev.get(cur_end), rev.get(prev_end), ni.get(cur_end), ni.get(prev_end)
    et = rec["event_type"]
    name = rec["entity"]["name"]
    day, form = rec["date"], row["form"]
    d_cur, d_prev = common.human_date(cur_end), common.human_date(prev_end)
    facts, conf = [], "high"
    if et in ("revenue-surge", "revenue-slump"):
        if rc is None or not rp or rp <= 0:
            return None, "revenue missing in original filing"
        chg = (rc - rp) / rp
        if abs(chg) < 0.25 or (chg > 0) != (et == "revenue-surge"):
            return None, f"original figures do not meet the threshold ({chg * 100:.1f}%)"
        if chg >= 1.0 or chg <= -0.6:
            conf = "review"
        facts.append(common.fact("F1", f"{name} reported revenue of {sec.fmt_usd(rc)} for the fiscal year ended "
                                       f"{d_cur} in its {form} filed with the SEC on {common.human_date(day)}.", "S2"))
        facts.append(common.fact("F2", f"That was {abs(chg) * 100:.1f}% {'higher' if chg > 0 else 'lower'} than the "
                                       f"{sec.fmt_usd(rp)} reported for the previous fiscal year, which ended {d_prev}.",
                                 "S2", "context"))
        if nc is not None and np_ is not None and nc != 0 and np_ != 0:
            facts.append(common.fact("F3", f"The same filing reported a net {word(nc)} of {sec.fmt_usd(abs(nc))} for "
                                           f"the year, against a net {word(np_)} of {sec.fmt_usd(abs(np_))} a year "
                                           f"earlier.", "S2", "context"))
        head = f"{name} revenue {'jumps' if chg > 0 else 'drops'} {abs(chg) * 100:.0f}% to {sec.fmt_usd(rc)}"
    else:
        if nc is None or np_ is None:
            return None, "net income missing in original filing"
        if not (abs(nc) >= sec.NI_MIN and abs(np_) >= sec.NI_MIN and (nc > 0) != (np_ > 0)) or \
                (nc > 0) != (et == "earnings-turnaround"):
            return None, "original figures do not show the sign change"
        facts.append(common.fact("F1", f"{name} reported a net {word(nc)} of {sec.fmt_usd(abs(nc))} for the fiscal "
                                       f"year ended {d_cur} in its {form} filed with the SEC on "
                                       f"{common.human_date(day)}.", "S2"))
        facts.append(common.fact("F2", f"For the previous fiscal year, which ended {d_prev}, the company had reported "
                                       f"a net {word(np_)} of {sec.fmt_usd(abs(np_))}.", "S2", "context"))
        if rc is not None and rp:
            facts.append(common.fact("F3", f"Revenue in the same filing was {sec.fmt_usd(rc)}, compared with "
                                           f"{sec.fmt_usd(rp)} a year earlier.", "S2", "context"))
        head = f"{name} swings to a {sec.fmt_usd(abs(nc))} net {word(nc)}"
    new = dict(rec)
    new["facts"] = facts
    new["sources"] = [
        sec.sec_source("S1", f"SEC EDGAR, {form} filed {day} (accession {accn})",
                       sec.filing_url(cik, accn, row["primaryDocument"]), s_sha, s_at),
        sec.sec_source("S2", f"SEC EDGAR XBRL companyfacts, CIK {cik}, accession {accn}"
                             f" ({', '.join(t for t in (rtag, ntag) if t)})", cf_url, cf_sha, cf_at)]
    new["headline_seed"] = head[:117].rsplit(" ", 1)[0] if len(head) > 120 else head
    new["confidence"] = conf
    new["original_filing"] = {"accession": accn, "period_end": cur_end, "prior_end": prev_end}
    return new, None


def save_holds(moved_review, moved_drop):
    """Write the moved records before the packet that lost them is rewritten (crash-safe, idempotent by event_id)."""
    for name, recs in (("sec-original-review", moved_review), ("sec-original-not-qualifying", moved_drop)):
        p = V3 / f"backfill16/holds/{name}.jsonl.gz"
        prev = {json.loads(x)["event_id"]: json.loads(x) for x in gzip.open(p, "rt")} if p.exists() else {}
        for r in recs:
            prev[r["event_id"]] = r
        with gzip.open(p, "wt") as f:
            for r in prev.values():
                f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    moved_review, moved_drop = [], []
    for packet in sorted(seg["packets"]):
        path = V3 / f"packets/{packet}.jsonl.gz"
        rows = [json.loads(x) for x in gzip.open(path, "rt")]
        out = []
        for r in rows:
            if r.get("source_key") != "sec" or r["event_type"] not in ANNUAL or r.get("original_filing"):
                out.append(r)
                continue
            new, why = rebuild(r)
            if why:
                STATS["moved: " + why.split(" (")[0]] += 1
                moved_drop.append(dict(r, hold_reason=f"SEC original-filing check: {why}"))
            elif new["confidence"] == "review":
                STATS["moved: review"] += 1
                moved_review.append(dict(new, hold_reason="SEC original-filing check: change >= 100% or <= -60%"))
            else:
                old = r["facts"][0]["text"]
                STATS["rebuilt"] += 1
                STATS["figures changed"] += not all(x in old for x in common.re.findall(r"\$[\d.,]+ (?:billion|million)",
                                                                                         new["facts"][0]["text"]))
                out.append(new)
        save_holds(moved_review, moved_drop)
        if out != rows:
            with gzip.open(path, "wt") as f:
                for r in out:
                    f.write(json.dumps(r, sort_keys=True) + "\n")
        seg["packets"][packet] = len(out)
        seg["events"] = sum(seg["packets"].values())
        (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
        print(packet, dict(STATS), flush=True)
    seg["events"] = sum(seg["packets"].values())
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
    print(json.dumps(dict(STATS), indent=1), "packet events now", seg["events"])


if __name__ == "__main__":
    main()
