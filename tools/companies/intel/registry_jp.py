"""Japan National Tax Agency corporate-number register -> registry match file for GLEIF Japanese entities.

Source: https://www.houjin-bangou.nta.go.jp/download/zenken/ (全国, CSV Unicode). Licence: Public Data License v1.0
(CC BY 4.0 compatible). Credit: 出典：国税庁法人番号公表サイト（国税庁）, and state that the data was processed.
Matching: GLEIF registration ID (12-digit 会社法人等番号, or the 13-digit corporate number) = last 12 digits of the
13-digit corporate number. Deterministic.

Usage: python3 tools/companies/intel/registry_jp.py NTA_ZIP GLEIF_L1_JSON OUT_JSON
"""
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timezone

KIND = {"101": "national government body", "201": "local government", "301": "kabushiki kaisha (joint-stock company)",
        "302": "yugen kaisha (limited company)", "303": "gomei kaisha", "304": "goshi kaisha", "305": "godo kaisha (LLC)",
        "399": "other registered corporation", "401": "foreign company", "499": "other"}


def main(nta_zip, l1_json, out_json):
    E = json.load(open(l1_json))["entities"]
    want = {}
    for lei, e in E.items():
        if (e["headquarters"]["country"] or e["registered_office"]["country"]) != "JP":
            continue
        rid = re.sub(r"\D", "", e["registry"]["id"] or "")
        if len(rid) == 12:
            want[rid] = lei
        elif len(rid) == 13:
            want[rid[1:]] = lei
    m = {}
    with zipfile.ZipFile(nta_zip) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        for r in csv.reader(io.TextIOWrapper(z.open(name), encoding="utf-8")):
            lei = want.get(r[1][1:])
            if not lei:
                continue
            m[lei] = {"id": r[1], "name": r[6], "name_en": r[24] or None, "kind": KIND.get(r[8], r[8]), "kind_code": r[8],
                      "address": {"prefecture": r[9], "city": r[10], "street": r[11], "postal": r[15], "city_en": r[26] or None,
                                  "prefecture_en": r[25] or None},
                      "closed": bool(r[18]), "address_role": "registered head office (honten)"}
    sha = hashlib.sha256(open(nta_zip, "rb").read()).hexdigest()
    doc = {"source": "National Tax Agency Corporate Number Publication Site (Japan)", "policy": "NTA Japan", "country": "JP",
           "licence": "Public Data License v1.0 (Japan), compatible with CC BY 4.0",
           "attribution": "出典：国税庁法人番号公表サイト（国税庁）(https://www.houjin-bangou.nta.go.jp/) を加工して作成 / Source: NTA Corporate Number Publication Site, processed by Investedia",
           "retrieved": datetime.now(timezone.utc).isoformat(timespec="seconds"), "file_sha256": sha, "matches": m}
    json.dump(doc, open(out_json, "w"), ensure_ascii=False)
    print("JP GLEIF ids", len(want), "matched", len(m))


if __name__ == "__main__":
    main(*sys.argv[1:4])
