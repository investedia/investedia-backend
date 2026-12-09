"""Deterministic validator (free, runs before any model verification).

Blocking rules: N1 numbers trace to cited rows or the computed list · T1 time layers · C1 causal wording only in an
attributed event paragraph · S1 stock AI phrasing · R1 citations and links resolve · X0/X1 structure.
Warning: W1 length outside the tier target.
"""
import re

LAYERS = ("event", "before", "context", "later", "retro")
BLOCKING = ("N1", "T1", "C1", "R1", "S1", "X0", "X1")

CAUSAL = re.compile(r"\b(because|due to|led to|leads? to|caused|causing|triggered|driven by|as a result|sparked|"
                    r"fuell?ed|thanks to|on the back of|in response to)\b", re.I)
ATTRIB = re.compile(r"\b(reported|said|says|according to|the report|linked|attributed|described)\b", re.I)
AI_STOCK = re.compile(r"\b(amid|underscor\w+|highlight(s|ing|ed)? the|landscape|navigat\w+|pivotal|testament|"
                      r"delve\w*|crucial|notably|in conclusion|it is worth noting|pla(y|ys|yed|ying) an? (key|vital|crucial|pivotal|major|significant|central) role|"
                      r"a reminder that|sends? shockwaves|soar\w*|plung\w+|skyrocket\w*|rattl\w+|"
                      r"in the wake of|pav(e|es|ed|ing) the way|game[- ]changer|robust|seamless\w*|bolster\w*|"
                      r"mark(s|ed|ing)? a (significant|pivotal|turning)|signal(s|ed|ing)? (a|that)|reflects? (a|the))\b", re.I)
NUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![\w])")
WORDNUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "twelve": 12, "half": 0.5, "quarter": 0.25}
TARGET = {"T3-full": (250, 500), "T2-context": (180, 320), "T1-brief+": (90, 200), "T0-keep": (0, 120)}
LATER_MARK = re.compile(r"\b(later|afterwards|subsequently|since then|in the (weeks|months|years) (after|that followed)|twelve months later|a year later)\b", re.I)


def nums(text):
    return [float(m.replace(",", "")) for m in NUM.findall(text or "")]


def matches(v, pool):
    for p in pool:
        if abs(v - p) < 1e-9:
            return True
        # rounded from a more precise source value: 0.683029 -> 0.683, 37.9 -> 38, 6,863 -> 6,863
        for nd in range(0, 4):
            if round(p, nd) == v or (nd == 0 and abs(round(p) - v) < 1e-9):
                return True
        # billions/millions written differently (4.5b vs 4,500 million) are not auto-matched on purpose
    return False


def check(pack, art):
    rows = pack["evidence"]
    by_rec = {}
    for r in rows:
        by_rec.setdefault(r["record"], []).append(r)
    computed = [float(re.sub(r"[^\d.\-]", "", c["result"])) for c in art.get("computed", [])]
    computed += [abs(x) for x in computed]
    out, words = [], 0
    if not art.get("paragraphs"):
        return 0, [("X0", -1, "no paragraphs")]
    seen_later = False
    for i, p in enumerate(art["paragraphs"]):
        if p.get("l") not in LAYERS:
            out.append(("X1", i, f"unknown layer {p.get('l')!r}")); continue
        if not p.get("c"):
            out.append(("R1", i, "paragraph cites no record")); 
        if p["l"] in ("later", "retro"):
            seen_later = True
        elif seen_later:
            out.append(("T1", i, f"'{p['l']}' paragraph after the later section"))
        if not (p.get("t") or "").strip():
            out.append(("X0", i, "empty paragraph")); continue
        t, lay = p["t"], p["l"]
        words += len(t.split())
        cited = [r for rec in p["c"] for r in by_rec.get(rec, [])]
        for rec in p["c"]:
            if rec not in by_rec:
                out.append(("R1", i, f"cited record {rec} is not in the pack"))
        pool = []
        for r in cited:
            pool += nums(r["text"]) + nums(r.get("date", "").replace("-", " ")) + nums((r.get("source") or {}).get("name"))
            if r.get("value") is not None:
                pool.append(float(r["value"]))
        pool += computed
        for v in nums(t):
            if 1900 <= v <= 2100 and v == int(v):
                ok = matches(v, pool) or any(str(int(v)) in (r["text"] + r["date"] + ((r.get("source") or {}).get("name") or "")) for r in cited)
            elif v <= 31 and v == int(v) and re.search(rf"\b{int(v)} (January|February|March|April|May|June|July|August|September|October|November|December)\b", t):
                ok = True  # day of month; checked against cited row dates below
                ok = any(r["date"].endswith(f"-{int(v):02d}") or re.search(rf"\b{int(v)}\b", r["text"]) for r in cited)
            else:
                ok = matches(v, pool)
            if not ok:
                out.append(("N1", i, f"number {v:g} not found in cited evidence or computed list"))
        # judge each cited record by its best-fitting row: a record with an at-time row and a 12-month
        # follow-up row is fine in a "before" paragraph as long as the text doesn't use the follow-up figure
        times = set()
        for rec in p["c"]:
            ts = {r["time"] for r in by_rec.get(rec, []) if r["kind"] != "registry"}
            if lay in ("event", "before", "context") and "at_time" in ts:
                ts = {"at_time"}
            elif lay in ("later", "retro") and ts & {"after", "retro"}:
                ts = ts & {"after", "retro"}
            times |= ts
        if lay in ("event", "before", "context") and times - {"at_time"} and not LATER_MARK.search(t):
            out.append(("T1", i, f"'{lay}' paragraph cites rows that are {sorted(times - {'at_time'})} without a 'later' marker"))
        if lay == "later" and times and not times & {"after", "retro"}:
            out.append(("T1", i, "'later' paragraph cites only rows known at the time"))
        if lay == "retro" and times and not times & {"retro", "after"}:
            out.append(("T1", i, "'retro' paragraph cites only rows known at the time"))
        for m in CAUSAL.finditer(t):
            if not (lay == "event" and ATTRIB.search(t)):
                out.append(("C1", i, f"causal wording '{m.group(0)}' outside an attributed event paragraph"))
        for m in AI_STOCK.finditer(t):
            out.append(("S1", i, f"stock phrasing '{m.group(0)}'"))
    lo, hi = TARGET.get(art.get("tier") or pack["tier"], (0, 9999))
    if not lo <= words <= hi:
        out.append(("W1", -1, f"{words} words; target for {art.get('tier') or pack['tier']} is {lo}-{hi}"))
    known = {r["record"] for r in rows} | {f"{l['kind']}:{l['id']}" for l in pack["links"]}
    for l in art.get("links", []):
        if l not in known and l.split(":", 1)[-1] not in known:
            out.append(("R1", -1, f"link {l} not resolvable from the pack"))
    return words, out



def blocking(issues):
    return [x for x in issues if x[0] in BLOCKING]
