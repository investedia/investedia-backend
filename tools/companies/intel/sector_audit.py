"""Audit sector labels of existing Investedia companies (assets/globe/companies-wd.json) against their own Wikidata
industry (field i) and description (field d), both CC0.

  python3 tools/companies/intel/sector_audit.py COMPANIES_WD_JSON OUT_JSON [--apply]

A record is flagged when its industry AND its description both point to one other sector (strong), or only one of them
does (review). --apply rewrites only strong cases, and records old value, new value and evidence for each change.
"""
from __future__ import annotations

import json
import re
import sys

RULES = [  # (sector, pattern) checked in order; first hit wins
    ("Insurance", r"\b(re)?insur|assurance\b|\bassurances\b|versicherung|seguros?\b|takaful"),
    ("Real estate", r"real estate|property develop|\breit\b|immobili"),
    ("Semiconductors", r"semiconductor|integrated circuit|\bchip(s|maker)?\b"),
    ("Airlines", r"\bairlines?\b|\bair carrier|\baviation company"),
    ("Airports & ports", r"\bairport operator|\bport operator|\bseaport|container terminal"),
    ("Telecoms", r"telecom|mobile network operator|\bisp\b|internet service provider"),
    ("Oil & gas", r"\boil\b|petroleum|natural gas|\blng\b"),
    ("Mining & metals", r"\bmining\b|\bmines?\b|\bsteel\b|aluminium|aluminum|copper|\bgold\b"),
    ("Healthcare & pharma", r"pharmaceutic|biotech|hospital|health ?care|medical device"),
    ("Hotels & tourism", r"\bhotels?\b|hospitality|tourism|travel agency"),
    ("Banking & fintech", r"\bbank(ing)?\b|asset management|stock exchange|payment|fintech|brokerage"),
]
SECTOR_SET = {s for s, _ in RULES}


EXCLUDE = r"cryptocurrency mining|bitcoin mining|agricultur|agrochemical|seed"


def guess(text: str) -> str | None:
    t = (text or "").lower()
    if re.search(EXCLUDE, t):
        return None
    return next((s for s, p in RULES if re.search(p, t)), None)


def audit(companies: list[dict]) -> list[dict]:
    out = []
    for c in companies:
        gi, gd = guess(c.get("i") or ""), guess(c.get("d") or "")
        cur = c.get("s")
        cand = gi or gd
        if not cand or cand == cur:
            continue
        # financial-services wording next to insurance is common; banks that also sell insurance stay banks
        if cand == "Insurance" and gd == "Banking & fintech":
            continue
        strong = gi is not None and gi == gd
        out.append({"q": c["q"], "name": c["n"], "country": c.get("c"), "current": cur, "proposed": cand,
                    "strength": "strong" if strong else "review", "wd_industry": c.get("i"), "wd_description": c.get("d")})
    return out


def main(path, out, apply=False):
    d = json.load(open(path))
    rows = audit(d["companies"])
    if apply:
        by = {r["q"]: r for r in rows if r["strength"] == "strong"}
        for c in d["companies"]:
            if c["q"] in by:
                c["s"] = by[c["q"]]["proposed"]
        json.dump(d, open(path, "w"), ensure_ascii=False, separators=(",", ":"))
    res = {"schema": "investedia.sector-audit/v1", "checked": len(d["companies"]), "flagged": len(rows),
           "strong": sum(r["strength"] == "strong" for r in rows), "applied": apply,
           "rule": "Wikidata industry (P452) and description agree on one other sector = strong; one signal = review",
           "rows": rows}
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=1)
    print({k: v for k, v in res.items() if k != "rows"})


if __name__ == "__main__":
    a = sys.argv[1:]
    main(a[0], a[1], "--apply" in a)
