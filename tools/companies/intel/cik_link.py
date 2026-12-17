"""SEC CIK identifiers, listing crosswalk and corporate-event links (identifiers only, no name matching).

  python3 tools/companies/intel/cik_link.py CROSSWALK_JSON WD_CIK_TSV SEC_TICKERS_EXCHANGE_JSON FRONTEND_DIR EVENTS_JSON OUT_DIR

- cik:<10 digits> aliases come from Wikidata P5531 (CC0) on an item already in the crosswalk (by QID or its LEI).
- EQ:<MIC>:<ticker> listings come from SEC company_tickers_exchange.json (US public domain): ticker -> CIK -> canonical.
- Corporate events link by lei, then wikidata QID, then CIK. Name-only matches are never made.
- Listing audit: a frontend listing labelled "US listing" whose ticker belongs to a different SEC registrant (CIK not
  linked to that company) is reported as a collision; corrections are proposals for the frontend owner.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

MIC = {"NYSE": "XNYS", "Nasdaq": "XNAS", "OTC": "OTCM", "CBOE": "BATS", "NYSE American": "XASE", "NYSE Arca": "ARCX"}


def cik10(v) -> str:
    return str(int(v)).zfill(10)


def run(xw_p, wd_p, sec_p, fe, ev_p, out):
    xw = json.load(open(xw_p))
    canon, alias = xw["entities"], xw["aliases"]
    lei2c = {e["lei"]: k for k, e in canon.items() if e.get("lei")}

    def resolve_q(q):
        return alias.get(f"q:{q}") or (f"q:{q}" if f"q:{q}" in canon else None)

    cik2c, src = {}, {}
    for line in Path(wd_p).read_text().splitlines()[1:]:
        p = line.split("\t") + ["", ""]
        q, cik, lei = p[0].strip("<>").rsplit("/", 1)[-1], p[1].strip('"'), p[2].strip('"')
        if not cik.isdigit():
            continue
        c = resolve_q(q) or (lei2c.get(lei) if lei else None)
        if c:
            if cik10(cik) in cik2c and cik2c[cik10(cik)] != c:
                cik2c[cik10(cik)] = None  # ambiguous: one CIK on two entities -> no link
            else:
                cik2c.setdefault(cik10(cik), c)
    cik2c = {k: v for k, v in cik2c.items() if v}
    for k, e in canon.items():  # SEC registrants verified into the registry carry their CIK directly
        if e.get("cik"):
            cik2c.setdefault(e["cik"], k)
    sec = json.load(open(sec_p))
    f = sec["fields"]
    t2cik, listings = {}, {}
    for row in sec["data"]:
        r = dict(zip(f, row))
        t2cik[r["ticker"].upper()] = (cik10(r["cik"]), r["name"])
        c = cik2c.get(cik10(r["cik"]))
        if c and r.get("exchange"):
            listings[f"EQ:{MIC.get(r['exchange'], r['exchange'])}:{r['ticker'].upper()}"] = c
    new_alias = {f"cik:{k}": v for k, v in cik2c.items()}
    new_alias.update(listings)
    # corporate events
    R = json.load(open(ev_p))
    links, method = {}, collections.Counter()
    R = [r for r in R if r.get("release_eligible") is not False]  # only events the owning session marks releasable
    for r in R:
        i = r.get("ids") or {}
        c, how = None, None
        rid = i.get("registry_id")
        if rid and (rid in canon or rid in alias):
            c, how = alias.get(rid, rid), "registry_id"
        elif i.get("lei") and i["lei"] in lei2c:
            c, how = lei2c[i["lei"]], "lei"
        elif i.get("wikidata") and resolve_q(i["wikidata"]):
            c, how = resolve_q(i["wikidata"]), "wikidata"
        elif i.get("cik") and cik10(i["cik"]) in cik2c:
            c, how = cik2c[cik10(i["cik"])], "cik"
        method[how or "unlinked"] += 1
        if c:
            links[r["event_id"]] = {"company_id": c, "via": how, "date": r.get("date"), "family": r.get("family")}
    # listing audit
    slug2c = {k.split(":", 1)[1]: v for k, v in alias.items() if k.startswith("company:")}
    audit = []
    for co in json.load(open(Path(fe) / "data/companies.json"))["companies"]:
        for l in co.get("listings") or []:
            if l.get("exchange") != "US listing":
                continue
            t = (l.get("s") or "").upper()
            own = slug2c.get(co["slug"])
            hit = t2cik.get(t)
            if hit is None:
                status = "not an SEC ticker (likely home-market symbol mislabelled as US listing)"
            elif own and cik2c.get(hit[0]) == own:
                continue
            elif l.get("cur") != "USD":
                status = f"collision: SEC ticker {t} belongs to {hit[1]} (CIK {hit[0]}); listing is in {l.get('cur')} -> home-market symbol"
            else:
                status = f"unverified: SEC ticker {t} = {hit[1]} (CIK {hit[0]}), no identifier link to this company"
            audit.append({"slug": co["slug"], "name": co["name"], "ticker": t, "currency": l.get("cur"), "country": co.get("country"),
                          "finding": status})
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    json.dump({"schema": "investedia.id-aliases-sec/v1", "sources": {"cik": "Wikidata P5531 (CC0)", "listings": "SEC company_tickers_exchange.json (public domain)"},
               "aliases": dict(sorted(new_alias.items()))}, open(out / "aliases-sec.json", "w"), separators=(",", ":"))
    json.dump({"schema": "investedia.corporate-event-links/v1", "rule": "lei, then Wikidata QID, then CIK; no name matching",
               "links": links}, open(out / "links-corporate-events.json", "w"), separators=(",", ":"))
    json.dump({"schema": "investedia.listing-audit/v1", "findings": audit}, open(out / "listing-audit.json", "w"), ensure_ascii=False, indent=1)
    res = {"cik_aliases": len(cik2c), "listing_aliases": len(listings), "events": len(R), "events_linked": len(links),
           "by_method": dict(method), "listing_findings": collections.Counter(a["finding"].split(":")[0] for a in audit)}
    print(json.dumps(res, default=dict))
    return res


if __name__ == "__main__":
    run(*sys.argv[1:7])
