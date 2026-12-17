"""Before/after coverage maps (PNG, Pillow) and sample profiles (Markdown) for owner review. Deterministic.

Usage: python3 tools/companies/intel/report.py CI_DIR FONT_WOFF2
"""
from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 2400, 1200


def xy(la, lo):
    return ((lo + 180) / 360 * W, (90 - la) / 180 * H)


def maps(S: Path, font: str):
    F = lambda n: ImageFont.truetype(font, n)  # noqa: E731
    base = Image.new("RGB", (W, H), (10, 10, 11)); d = ImageDraw.Draw(base)
    with zipfile.ZipFile(S / "dl/cities1000.zip") as z:
        for r in csv.reader(io.TextIOWrapper(z.open("cities1000.txt"), encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
            d.point(xy(float(r[4]), float(r[5])), fill=(34, 34, 38))
    old = [(x["la"], x["lo"]) for x in json.load(open(S / "raw/companies-wd.json"))["companies"] if x.get("la") is not None]
    old += [(x["lat"], x["lon"]) for x in json.load(open(S / "raw/companies-more.json"))["companies"] if x.get("lat") is not None]
    new = [(r["hq"]["lat"], r["hq"]["lon"]) for r in json.load(open(S / "out/milestone-1.json"))["companies"]]

    def dots(img, pts, col, r):
        dd = ImageDraw.Draw(img)
        for la, lo in pts:
            x, y = xy(la, lo); dd.ellipse((x - r, y - r, x + r, y + r), fill=col)

    def title(img, t, sub):
        dd = ImageDraw.Draw(img); dd.text((40, 30), t, fill=(244, 244, 242), font=F(44)); dd.text((40, 90), sub, fill=(160, 160, 170), font=F(26))
    (S / "maps").mkdir(exist_ok=True)
    b = base.copy(); dots(b, old, (200, 200, 205), 2.2)
    title(b, "Before · companies on Investedia today", "11,097 unique companies (live globe + draft PR #291 + profiles); headquarters where known"); b.save(S / "maps/coverage-before.png")
    a = base.copy(); dots(a, old, (90, 90, 96), 2.2); dots(a, new, (255, 122, 26), 3.4)
    title(a, f"After milestone 1 · +{len(new):,} verified companies (orange)", "Grey = existing · Orange = new: official registry/exchange identity + second source · not published yet")
    a.save(S / "maps/coverage-after-milestone1.png")


def samples(S: Path, want=("BR", "BR", "TR", "TR", "PH", "SG", "CZ", "PL", "EE", "AU", "NZ", "RO", "AE", "LV", "SK", "NA")):
    M = json.load(open(S / "out/milestone-1.json"))["companies"]
    used, out = set(), []
    for cc in want:
        for r in sorted([r for r in M if r["iso2"] == cc], key=lambda r: (-r["relevance"], r["id"])):
            if r["id"] not in used:
                used.add(r["id"]); out.append(r); break
    L = ["# Sample company profiles: milestone 1 (for owner review)\n",
         "Deterministic pipeline output, 2 Dec 2026. Nothing is published. No AI text: descriptions stay empty until approved.\n"]
    for r in out:
        h, ids, ro, rel = r["hq"], r["ids"], r.get("registered_office") or {}, r.get("relationships") or {}
        L.append(f"## {r['name']} ({r['country']})")
        L.append(f"- **Legal name:** {r['legal_name']}")
        L.append(f"- **Status:** {r['status']} · relevance {r['relevance']} · class {r['class']}")
        L.append(f"- **IDs:** LEI {ids.get('lei') or '-'} · Wikidata {ids.get('wikidata') or '-'} · CNPJ {ids.get('cnpj') or '-'} · CVM {ids.get('cvm') or '-'} · ISINs {ids.get('isin_count')}")
        L.append(f"- **Headquarters:** {h.get('city') or h.get('matched')} ({h.get('lat')}, {h.get('lon')}) · {h.get('source')} · {h.get('confidence')}")
        if ro:
            L.append(f"- **Registered office:** {ro.get('city')}, {ro.get('country')} {ro.get('postal') or ''}")
        if r["listings"]:
            L.append("- **Listings:** " + "; ".join(f"{x['exchange']}{' · ' + x['ticker'] if x.get('ticker') else ''}" for x in r["listings"][:3]))
        if r.get("industry"):
            L.append(f"- **Industry:** {', '.join(r['industry'][:3])}")
        if r.get("website"):
            L.append(f"- **Website:** {r['website']}")
        if r.get("employees"):
            L.append(f"- **Employees:** {r['employees']:,}")
        if rel.get("gleif_direct_parent") or (rel.get("gleif_children") or {}).get("direct"):
            L.append(f"- **Group:** parent LEI {rel.get('gleif_direct_parent') or '-'} · direct subsidiaries in GLEIF {(rel.get('gleif_children') or {}).get('direct', 0)}")
        L.append("- **Evidence:** " + "; ".join(f"{e['source']} ({e.get('id')})" for e in r["evidence"]))
        L.append(f"- **Rights:** {r['rights']['identity']}{' · ' + r['rights']['cvm'] if r['rights'].get('cvm') else ''} · coordinates: {r['rights'].get('coordinates')}\n")
    (S / "out/SAMPLE-PROFILES.md").write_text("\n".join(L))


if __name__ == "__main__":
    S = Path(sys.argv[1]); maps(S, sys.argv[2]); samples(S); print("ok")
