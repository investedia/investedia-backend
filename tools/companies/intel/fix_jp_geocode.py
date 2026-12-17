"""Correct Japanese HQ points placed on a same-named ward elsewhere (8 Dec 2026).

The old geocoder dropped the city from "prefecture city-市 ward-区" addresses, so 大阪市北区 (Osaka, Kita ward) matched Tokyo's Kita.
Only addresses written in Japanese script that name a city are corrected, and only when the fixed geocoder returns a unique match;
romanised ward names without a city stay as they are. Every change is logged with old and new point.

    python3 fix_jp_geocode.py CITIES1000_ZIP LOG_JSON RELEASE_JSON...
"""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipeline import Geo  # noqa

JP_CITY = re.compile(r"[぀-ヿ一-鿿]")


def main(zp, log_p, *files):
    G, log = Geo(zp), []
    for f in files:
        d = json.load(open(f))
        n = 0
        for c in d["companies"]:
            h = c.get("hq") or {}
            if c.get("iso2") != "JP" or h.get("lat") is None or not JP_CITY.search(h.get("city") or "") or not re.search(r"[市県府都道]", h["city"]):
                continue
            g = G.city("JP", h["city"])
            if not g or g["confidence"] != "unique" or (abs(g["lat"] - h["lat"]) <= 0.3 and abs(g["lon"] - h["lon"]) <= 0.3):
                continue
            log.append({"file": Path(f).name, "id": c["id"], "city": h["city"], "old": [h["lat"], h["lon"], h.get("matched")],
                        "new": [g["lat"], g["lon"], g["matched"]]})
            h.update({k: g[k] for k in ("lat", "lon", "geonames_id", "matched", "precision", "confidence")})
            h["correction"] = "2026-12-08: city taken from the Japanese address (previously matched a same-named ward elsewhere)"
            n += 1
        if n:
            json.dump(d, open(f, "w"), ensure_ascii=False)
        print(Path(f).name, n)
    json.dump({"note": __doc__.strip().split("\n")[0], "changes": log}, open(log_p, "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:])
