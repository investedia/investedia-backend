"""One-year statistical change of 75% or more = possible source break (Final Review gate, 8 Dec 2026).
Used to move such records from unrun packets to data/historical/v3/holds/large-change-review.jsonl.gz
(EIA, FAOSTAT, WDI, Ember, BIS; not SEC, Federal Register or commodity prices). Levels ("rose to 80%") are not changes."""
import re
CHG=re.compile(r"([+\-−]?\d[\d,]*(?:\.\d+)?)\s?(?:%|per ?cent)(?!\s*(?:of|share))", re.I)
WORD=re.compile(r"\b(higher|lower|more|less|up|down|rise|rose|risen|fell|fall|fallen|increase\w*|decrease\w*|jump\w*|drop\w*|surg\w*|slump\w*|grew|growth|declin\w*|change\w*|climb\w*|plung\w*|than|from|year earlier|previous year|a year)\b",re.I)
def big_change(rec, limit=75):
    if rec.get("source_key") in ("sec","fedreg"): return None
    for f in rec.get("facts",[]):
        t=f["text"]
        for m in CHG.finditer(t):
            v=abs(float(m.group(1).replace(",","").replace("−","-")))
            ctx=t[max(0,m.start()-80):m.end()+60]
            if re.search(r"\b(?:to|at|of|reached|above|below)\s+$", t[max(0,m.start()-12):m.start()]): continue
            if v>=limit and WORD.search(ctx) and not re.search(r"percentage points?",t[m.end():m.end()+25]):
                return v, t
    return None
