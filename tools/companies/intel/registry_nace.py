"""Official activity codes (NACE) for Czech and Polish registry entities, by registry identifier only.

  python3 tools/companies/intel/registry_nace.py REGISTRY_DIR CI_DIR OUT_JSON
CZ: ARES REST (ares.gov.cz) by ICO = GLEIF registration id (authority RA000163). Fields kept: czNace2008, datumVzniku, seat municipality.
PL: KRS open API (api-krs.ms.gov.pl) by KRS number = GLEIF registration id (authority RA000484). Main PKD activity (NACE-based).
Resumable, 0.5 s pause. Only entities without a sector are queried.
"""
import json, sys, time, urllib.request, urllib.error
from pathlib import Path

def get(url):
    for a in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "InvestediaCompanyIntel/1.0", "Accept": "application/json"}), timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (404, 400):
                return None
            time.sleep(10 * (a + 1))
        except Exception:
            time.sleep(10 * (a + 1))
    return None

def main(reg, ci, out):
    E = json.load(open(Path(reg) / "entities.json"))["entities"]
    L = json.load(open(Path(ci) / "work/gleif-l1.json"))["entities"]
    res = json.load(open(out)) if Path(out).exists() else {}
    n = 0
    for e in E:
        lei = e["ids"].get("lei")
        if e.get("sector") or lei in res or e["iso2"] not in ("CZ", "PL"):
            continue
        r = (L.get(lei) or {}).get("registry") or {}
        if e["iso2"] == "CZ" and r.get("authority") == "RA000163":
            d = get(f"https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty/{r['id'].zfill(8)}")
            res[lei] = d and {"src": "ARES", "id": r["id"], "nace": d.get("czNace2008") or [], "founded": d.get("datumVzniku"),
                              "seat": (d.get("sidlo") or {}).get("nazevObce"), "name": d.get("obchodniJmeno")}
        elif e["iso2"] == "PL" and r.get("authority") == "RA000484":
            d = get(f"https://api-krs.ms.gov.pl/api/krs/OdpisAktualny/{r['id'].zfill(10)}?rejestr=P&format=json")
            if d:
                o = d["odpis"]["dane"]
                m = (o.get("dzial3", {}).get("przedmiotDzialalnosci") or {}).get("przedmiotPrzewazajacejDzialalnosci") or []
                res[lei] = {"src": "KRS", "id": r["id"], "nace": [x["kodDzial"] + x["kodKlasa"] for x in m],
                            "nace_desc": [x["opis"] for x in m], "name": o["dzial1"]["danePodmiotu"]["nazwa"]}
            else:
                res[lei] = None
        else:
            continue
        n += 1
        if n % 50 == 0:
            json.dump(res, open(out, "w"), ensure_ascii=False)
        time.sleep(0.5)
    json.dump(res, open(out, "w"), ensure_ascii=False)
    print(len(res), sum(1 for v in res.values() if v and v["nace"]))

if __name__ == "__main__":
    main(*sys.argv[1:4])
