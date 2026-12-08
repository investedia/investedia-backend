"""Connect registry entities to Investedia news, Globe connections and historical events by verified identifiers only.

  python3 tools/companies/intel/links_ids.py REGISTRY_DIR WD_DETAILS_JSON FRONTEND_DIR [--events EVENTS_JSON]

Chain of identifiers (no name matching):
  entity LEI --(GLEIF/Wikidata P1278, CC0)--> Wikidata item --(P414 exchange + P249 ticker, CC0)--> listing (country, symbol)
  news entity --(Investedia asset registry: resolved asset id EQ:<MIC>:<symbol>, ticker suffix)--> listing (country, symbol)
A link is written only when the listing country and the symbol agree exactly. Unlisted subsidiaries inherit nothing: the
group view can show the parent's news, but the link stays on the parent's ID.
Historical events: an event's `companies` list may hold registry IDs (lei:/q:); this writes the reverse index so the
Historical Intelligence workstream can attach companies by ID (no automatic assignment from text).
Outputs REGISTRY_DIR/links-news.json and REGISTRY_DIR/links-events.json.
"""
from __future__ import annotations

import collections
import glob
import json
import re
import sys
from pathlib import Path

# ISO 10383 MIC -> ISO country (venues that appear in Investedia's asset registry)
MIC_CC = {"XHKG": "HK", "XSHG": "CN", "XSHE": "CN", "XTKS": "JP", "XNSE": "IN", "XBOM": "IN", "XKRX": "KR", "XKOS": "KR",
          "XTAI": "TW", "XSES": "SG", "XKLS": "MY", "XIDX": "ID", "XBKK": "TH", "XPHS": "PH", "XSTC": "VN", "XASX": "AU",
          "XNZE": "NZ", "XJSE": "ZA", "XNGS": "US", "XNYS": "US", "XLON": "GB", "XPRA": "CZ", "XWAR": "PL", "XBUD": "HU",
          "XBSE": "RO", "XLJU": "SI", "XZAG": "HR", "XTAL": "EE", "XRIS": "LV", "XLIT": "LT", "XIST": "TR", "XTAE": "IL",
          "XSAU": "SA", "XADS": "AE", "XDFM": "AE", "DSMD": "QA", "XKUW": "KW", "XMEX": "MX", "BVMF": "BR", "XBUE": "AR",
          "XSGO": "CL", "XBOG": "CO", "XLIM": "PE", "XCAI": "EG", "XCAS": "MA", "XNAI": "KE", "XLAG": "NG"}
SUFFIX_CC = {"HK": "HK", "SS": "CN", "SZ": "CN", "T": "JP", "NS": "IN", "BO": "IN", "KS": "KR", "KQ": "KR", "TW": "TW",
             "SI": "SG", "KL": "MY", "JK": "ID", "BK": "TH", "PS": "PH", "AX": "AU", "NZ": "NZ", "JO": "ZA", "L": "GB",
             "PR": "CZ", "WA": "PL", "BD": "HU", "RO": "RO", "IS": "TR", "TA": "IL", "SR": "SA", "MX": "MX", "SA": "BR",
             "BA": "AR", "SN": "CL", "CA": "EG", "IL": "GB"}
# Wikidata exchange labels -> country (CC0 labels as stored in wd-details listings)
EXCHANGE_CC = [(r"hong kong", "HK"), (r"shanghai", "CN"), (r"shenzhen", "CN"), (r"tokyo|japan exchange", "JP"),
               (r"national stock exchange of india|bombay|bse ", "IN"), (r"korea", "KR"), (r"taiwan", "TW"), (r"singapore", "SG"),
               (r"bursa malaysia", "MY"), (r"indonesia", "ID"), (r"thailand", "TH"), (r"philippine", "PH"),
               (r"australian securities", "AU"), (r"new zealand", "NZ"), (r"johannesburg", "ZA"), (r"london", "GB"),
               (r"prague", "CZ"), (r"warsaw", "PL"), (r"budapest", "HU"), (r"bucharest", "RO"), (r"ljubljana", "SI"),
               (r"zagreb", "HR"), (r"tallinn", "EE"), (r"riga", "LV"), (r"vilnius", "LT"), (r"istanbul", "TR"),
               (r"tel aviv", "IL"), (r"saudi|tadawul", "SA"), (r"abu dhabi", "AE"), (r"dubai financial", "AE"), (r"qatar", "QA"),
               (r"mexican|bolsa mexicana", "MX"), (r"b3|bovespa|são paulo", "BR"), (r"buenos aires|bolsas y mercados argentinos", "AR"),
               (r"santiago", "CL"), (r"colombia", "CO"), (r"lima", "PE"), (r"egyptian", "EG"), (r"casablanca", "MA"),
               (r"nairobi", "KE"), (r"nigerian", "NG"), (r"nasdaq", "US"), (r"new york stock", "US")]


def norm_sym(s: str | None) -> str:
    s = (s or "").upper().split(".")[0]
    return s.lstrip("0") or s


def exchange_cc(label: str) -> str | None:
    lab = (label or "").lower()
    return next((cc for pat, cc in EXCHANGE_CC if re.search(pat, lab)), None)


def news_listing(ent: dict) -> tuple[str, str] | None:
    a = ent.get("asset") or {}
    aid = a.get("id") or ""
    m = re.match(r"^EQ:([A-Z0-9]{4}):(.+)$", aid)
    if m and m.group(1) in MIC_CC:
        return MIC_CC[m.group(1)], norm_sym(m.group(2))
    t = ent.get("ticker") or ""
    if "." in t and t.rsplit(".", 1)[1] in SUFFIX_CC:
        return SUFFIX_CC[t.rsplit(".", 1)[1]], norm_sym(t)
    return None


def entity_listings(qid: str | None, wd: dict) -> set[tuple[str, str]]:
    out = set()
    for ex, tick in (wd.get(qid) or {}).get("listings", []) if qid else []:
        cc = exchange_cc(ex)
        if cc and tick:
            out.add((cc, norm_sym(tick)))
    return out


def news_items(frontend: Path) -> list[dict]:
    items, seen = [], set()
    for f in ["assets/globe/news-archive.json", "assets/globe/news-live.json", "assets/globe/news-48h.json"]:
        p = frontend / f
        if not p.exists():
            continue
        d = json.load(open(p))
        rows = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
        for a in rows:
            if isinstance(a, dict) and a.get("id") and a["id"] not in seen:
                seen.add(a["id"])
                items.append(a)
    return items


def link(registry: Path, wd_details: Path, frontend: Path, events: Path | None = None) -> dict:
    ents = json.load(open(registry / "entities.json"))["entities"]
    wd = json.load(open(wd_details))
    wd.pop("_meta", None)
    groups = json.load(open(registry / "groups.json"))["groups"]
    by_listing = collections.defaultdict(set)
    for e in ents:
        for lst in entity_listings(e["ids"].get("wikidata"), wd):
            by_listing[lst].add(e["id"])
    for g in groups:  # parents outside the release (e.g. existing Investedia companies) keep their own ID
        p = g.get("parent") or {}
        for lst in entity_listings(p.get("wikidata"), wd):
            by_listing[lst].add(p.get("investedia_id") or p.get("id"))
    links = collections.defaultdict(list)
    for a in news_items(frontend):
        for ent in a.get("entities") or []:
            if not isinstance(ent, dict) or ent.get("kind") != "company":
                continue
            lst = news_listing(ent)
            for eid in sorted(by_listing.get(lst, ())) if lst else []:
                links[eid].append({"article": a["id"], "published_at": a.get("published_at"), "via": f"listing {lst[0]}:{lst[1]}",
                                   "rule": "Wikidata P414/P249 listing = Investedia resolved asset"})
    out_news = {"schema": "investedia.company-news-links/v1", "entities_linked": len(links), "links": len(sum(links.values(), [])),
                "by_entity": {k: sorted(v, key=lambda x: x["published_at"] or "", reverse=True) for k, v in sorted(links.items())}}
    json.dump(out_news, open(registry / "links-news.json", "w"), ensure_ascii=False)
    ev_index = collections.defaultdict(list)
    ids = {e["id"] for e in ents} | {(g.get("parent") or {}).get("investedia_id") for g in groups} | {g["group_id"] for g in groups}
    n_events = 0
    if events and events.exists():
        d = json.load(open(events))
        rows = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
        n_events = len(rows)
        for ev in rows:
            for cid in ev.get("companies") or []:
                cid = cid if isinstance(cid, str) else (cid or {}).get("id") or ""
                targets = [cid] if cid in ids else []
                m = re.match(r"^EQ:([A-Z0-9]{4}):(.+)$", cid)
                if m and m.group(1) in MIC_CC:  # exchange-qualified listing -> entities with that exact Wikidata listing
                    targets = sorted(by_listing.get((MIC_CC[m.group(1)], norm_sym(m.group(2))), ()))
                for t in targets:
                    ev_index[t].append({"event_id": ev.get("event_id") or ev.get("id"), "date": ev.get("date"),
                                        "title": ev.get("title"), "via": cid})
    json.dump({"schema": "investedia.company-event-links/v1", "events_read": n_events, "accepted_id_prefixes": ["lei:", "q:", "EQ:<MIC>:<symbol>"],
               "not_accepted": "bare tickers (ambiguous across exchanges)",
               "by_entity": dict(sorted(ev_index.items()))}, open(registry / "links-events.json", "w"), ensure_ascii=False)
    res = {"news_entities_linked": out_news["entities_linked"], "news_links": out_news["links"], "events_read": n_events,
           "event_links": sum(len(v) for v in ev_index.values()), "listings_indexed": len(by_listing)}
    print(json.dumps(res))
    return res


if __name__ == "__main__":
    a = sys.argv[1:]
    ev = None
    if "--events" in a:
        i = a.index("--events"); ev = Path(a[i + 1]); del a[i:i + 2]
    link(Path(a[0]), Path(a[1]), Path(a[2]), ev)
