"""Release verification: sort validated companies into publication lanes and re-check them against a fresh GLEIF Golden Copy.

  python3 tools/companies/intel/release.py GLEIF_L1_JSON OUT_DIR data/company-intel/milestone-1.json data/company-intel/milestone-2.json ...

Lanes (one per record, first match wins):
  hold-registry      LEI no longer ISSUED, no longer FULLY_CORROBORATED, missing from the fresh Golden Copy, or HQ country changed
  hold-vehicle       a subsidiary (Tier D) whose name marks a holding, financing, leasing or securities vehicle rather than an
                     operating business (e.g. "BSREP III Knight Holdings (DIFC) Limited")
  hold-issuer-only   Tier B with no signal beyond issuing securities (an ISIN issuer is not proof of a listing or of significance)
  hold-parent        a subsidiary whose parent cannot be resolved to a named GLEIF record (no verifiable relationship)
  ready              Tier A/B/C: registry + an independent publishable source; or Tier D subsidiary with a resolved GLEIF parent
                     (owner approved group units on 3 Dec 2026; they are published inside their group, not as independents)

Flags (do not change the lane): needs-latin-name, sector-missing, sector-inherited, logo-licence-pending, single-source-hq.
No network, no AI. Deterministic.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

VEHICLE = re.compile(
    r"\b(holdings?|holdco|topco|midco|bidco|finance|financing|funding|capital markets?|securities|leasing|nominees?|"
    r"investments?|investment management|asset management|treasury|credit|acquisitions?|properties|property|"
    r"real estate holdings?|spv|trustees?|custod\w*|gp|general partner|fund|funds|feeder|carry|co-?invest\w*|lp)\b|\(difc\)|\b[ivx]{1,4}\b(?= \w)", re.I)
# Tier B (registry + securities issuance, no Wikidata item): bond-issuing vehicles carry these words; banks/insurers do not count
ISSUER_VEHICLE = re.compile(r"\b(finance|financing|funding|treasury|capital markets?|securiti[sz]ation|issuer|receivables)\b(?!.*\b(bank|insurance|assurance)\b)", re.I)
PROJECT_SPV = re.compile(r"\b(project|projects|highways?|expressways?|tollways?|toll road|road|ham|spv|solar park|"
                         r"windfarm|wind farm|transmission)\b.*\b(private limited|pvt|ltd|limited|s\.?a\.?s?)\b|\bspv\b", re.I)
NONLATIN_VEHICLE = re.compile(r"(هولدنج|القابضة|холдинг|финанс|ホールディングス|控股|투자)", re.I)
LATIN = re.compile(r"^[\u0000-ɏḀ-ỿ -⁯\s]*$")


def latin_alternative(entity: dict | None) -> str | None:
    for n in (entity or {}).get("other_names") or []:
        if n and LATIN.match(n) and re.search(r"[A-Za-z]{3}", n):
            return n
    return None


MANUAL_HOLDS_FILE = Path(__file__).resolve().parents[3] / "data/company-intel/release/manual-holds.json"
MANUAL_HOLDS = ({(h["name"].casefold(), h.get("iso2")): h["reason"] for h in json.load(open(MANUAL_HOLDS_FILE))["holds"]}
                if MANUAL_HOLDS_FILE.exists() else {})


def manual_hold(r: dict) -> str | None:
    for n in (r.get("name"), r.get("legal_name")):
        k = (n or "").casefold()
        if (k, r.get("iso2")) in MANUAL_HOLDS or (k, None) in MANUAL_HOLDS:
            return MANUAL_HOLDS.get((k, r.get("iso2"))) or MANUAL_HOLDS.get((k, None))
    return None


def lane(r: dict, e: dict | None, known_parents: dict | None = None) -> tuple[str, str]:
    mh = manual_hold(r)
    if mh:
        return "hold-review", mh
    if e is None:
        return "hold-registry", "LEI not in the fresh GLEIF Golden Copy for target countries"
    if e.get("lei_status") != "ISSUED":
        return "hold-registry", f"LEI status {e.get('lei_status')}"
    if e.get("validation") != "FULLY_CORROBORATED" and not (r.get("validation_note") and e.get("validation") == "PARTIALLY_CORROBORATED"):
        return "hold-registry", f"GLEIF validation {e.get('validation')}"
    hq_cc = e["headquarters"]["country"] or e["registered_office"]["country"]
    if hq_cc != r["iso2"]:
        return "hold-registry", f"HQ country now {hq_cc}"
    tier = (r.get("tier") or "?")[:1]
    if tier in ("D", "E"):
        names = [r["name"], r.get("legal_name") or ""] + list((e or {}).get("other_names") or [])
        if any(VEHICLE.search(n) or NONLATIN_VEHICLE.search(n) for n in names):
            return "hold-vehicle", "subsidiary named as a holding/financing/securities vehicle"
        if tier == "E" and any(PROJECT_SPV.search(n) for n in names):
            return "hold-vehicle", "single-project company (concession/SPV); candidate link to a project, not a company profile"
        rel = r.get("relationships") or {}
        pl = rel.get("gleif_ultimate_parent") or rel.get("gleif_direct_parent") or (r.get("parent") or {}).get("lei")
        if not pl or (known_parents is not None and pl not in known_parents and not (r.get("parent") or {}).get("name")):
            return "hold-parent", "parent not resolvable to a named GLEIF record"
        return "ready", f"Tier {tier}: subsidiary with a resolved GLEIF parent"
    if tier == "B" and ISSUER_VEHICLE.search(r["name"]) and not re.search(r"\b(bank|insurance|assurance)\b", r["name"], re.I):
        return "hold-vehicle", "securities issuer named as a financing vehicle, no Wikidata item"
    if tier == "B" and (r.get("relevance") or 0) <= 4:
        return "hold-issuer-only", "only registry + securities issuance: needs a second relevance signal (Wikidata, website, size, subsidiaries)"
    if tier == "C":
        ssic = [c for c, _ in ((r.get("registry") or {}).get("ssic") or [])]
        names = [r["name"], r.get("legal_name") or ""] + list((e or {}).get("other_names") or [])
        if any(c.startswith(("642", "643", "6499", "6630")) for c in ssic) or any(VEHICLE.search(n) or NONLATIN_VEHICLE.search(n) for n in names):
            return "hold-vehicle", "registered as a holding company, fund or financing vehicle"
    if tier in "ABC":
        return "ready", f"Tier {tier}"
    return "hold-registry", "no tier"


def flags(r: dict, e: dict | None) -> list[str]:
    f = []
    if not LATIN.match(r["name"]):
        f.append("needs-latin-name")
    if not r.get("sector"):
        f.append("sector-missing")
    elif "inherited" in (r.get("sector_source") or ""):
        f.append("sector-inherited")
    if r.get("logo"):
        f.append("logo-licence-pending")
    if (r.get("hq") or {}).get("verification", {}).get("state") == "single-source":
        f.append("single-source-hq")
    return f


RESTRICTED = ("Borsa Istanbul", "ASX directory", "Nigerian Exchange", "BRVM", "NSE Kenya", "GSE Ghana")


def main(l1_path: Path, out: Path, batches: list[Path], fresh: Path | None = None, parents: Path | None = None):
    L1 = json.load(open(l1_path))["entities"]
    KP = json.load(open(parents)) if parents and parents.exists() else None
    FRESH = {r["id"] for r in json.load(open(fresh))["companies"] if r["status"] == "publication_ready"} if fresh else None
    out.mkdir(parents=True, exist_ok=True)
    rows, lanes, fl = [], collections.Counter(), collections.Counter()
    by_country = collections.defaultdict(collections.Counter)
    for b in batches:
        for r in json.load(open(b))["companies"]:
            lei = r["ids"]["lei"]
            e = L1.get(lei)
            ln, why = lane(r, e, KP)
            fg = flags(r, e)
            if FRESH is not None and r["id"] not in FRESH and ln != "hold-registry":
                if any((x.get("source") or "").startswith(RESTRICTED) for x in r.get("internal_evidence") or []):
                    ln, why = "hold-rights", "relevance relied on a restricted exchange directory (not permitted as evidence)"
                else:
                    fg.append("not-reproduced-3dec")
            alt = latin_alternative(e) if "needs-latin-name" in fg else None
            if alt:
                fg.append("latin-name-available")
            lanes[ln] += 1
            by_country[r["iso2"]][ln] += 1
            for x in fg:
                fl[(ln, x)] += 1
            rows.append({"id": r["id"], "name": r["name"], "latin_name": alt, "iso2": r["iso2"], "tier": r.get("tier"), "batch": b.stem,
                         "lane": ln, "reason": why, "flags": fg, "lei_status": (e or {}).get("lei_status"),
                         "gleif_updated": (e or {}).get("lei_updated")})
    rows.sort(key=lambda x: (x["lane"], x["iso2"], x["name"]))
    summary = {"schema": "investedia.company-intel-release/v1", "gleif_publish": json.load(open(l1_path)).get("schema"),
               "records": len(rows), "lanes": dict(lanes),
               "flags_by_lane": {f"{a}|{b}": n for (a, b), n in sorted(fl.items())},
               "countries_ready": sum(1 for c in by_country.values() if c["ready"]),
               "by_country": {k: dict(v) for k, v in sorted(by_country.items())}}
    json.dump(summary, open(out / "release-summary.json", "w"), indent=1, ensure_ascii=False)
    json.dump(rows, open(out / "release-lanes.json", "w"), ensure_ascii=False)
    print(json.dumps({k: summary[k] for k in ("records", "lanes", "countries_ready")}, indent=1))
    return summary


if __name__ == "__main__":
    args = sys.argv[1:]
    fresh = None
    if "--fresh" in args:
        i = args.index("--fresh"); fresh = Path(args[i + 1]); del args[i:i + 2]
    parents = None
    if "--parents" in args:
        i = args.index("--parents"); parents = Path(args[i + 1]); del args[i:i + 2]
    main(Path(args[0]), Path(args[1]), [Path(x) for x in args[2:]], fresh, parents)
