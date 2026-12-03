"""INEGI DENUE (Mexico) -> large manufacturing establishments (factories) for the Facilities layer.

  python3 tools/facilities/denue_mx.py DENUE_CSV... OUT_JSON [--min-band 251]

Source: Directorio Estadistico Nacional de Unidades Economicas (DENUE) 11/2026, INEGI, sector 31-33 (manufacturing).
Licence: Terminos de Libre Uso de la Informacion del INEGI (free use incl. commercial; cite INEGI as the source).
DENUE lists businesses active at the update date, so status = "active (DENUE 11/2026)", a dated official record.
Only establishments with 251+ persons employed are kept (DENUE size band). Telephone, e-mail and street detail are not copied.
The legal name (razon social) is kept as an operator *name*; company links need an identifier match and are not made here.
"""
from __future__ import annotations

import collections
import csv
import json
import sys
from pathlib import Path

BANDS = {"251 y más personas": 251, "101 a 250 personas": 101, "51 a 100 personas": 51, "31 a 50 personas": 31}
# (activity-code prefix, kind, minimum employees band); first match wins; anything else uses --min-band as kind "factory"
RULES = [("488112", "airport", 31), ("488310", "port", 31), ("488320", "port", 31), ("482110", "railway", 51),
         ("4931", "logistics hub", 251), ("21", "mine", 51), ("31", "factory", None), ("32", "factory", None), ("33", "factory", None)]


def run(srcs: list[Path], out: Path, min_band: int = 251):
    rows, by_state, by_act = [], collections.Counter(), collections.Counter()
    for src in srcs:
      with open(src, encoding="latin-1", newline="") as f:
          for r in csv.DictReader(f):
              band = BANDS.get(r["PER_OCU"].strip())
              rule = next((x for x in RULES if r["CODIGO_ACT"].startswith(x[0])), None)
              if not rule or not band or band < (rule[2] or min_band):
                  continue
              kind = rule[1]
              try:
                  la, lo = float(r["LATITUD"]), float(r["LONGITUD"])
              except ValueError:
                  continue
              act3 = r["CODIGO_ACT"][:3]
              rows.append({"id": f"denue:{r['CLEE']}", "name": r["NOM_ESTAB"].strip().title(),
                           "operator_name": (r["RAZ_SOCIAL"] or "").strip() or None, "activity_code": r["CODIGO_ACT"],
                           "activity": r["NOMBRE_ACT"], "employees_band": r["PER_OCU"], "iso2": "MX", "state": r["ENTIDAD"],
                           "municipality": r["MUNICIPIO"], "la": round(la, 5), "lo": round(lo, 5), "listed_since": r["FECHA_ALTA"] or None,
                           "kind": kind, "location_note": "location of the operating establishment (DENUE)", "status": "active", "status_display": "Active (INEGI DENUE, Nov 2026)",
                           "last_verified": "2026-11"})
              by_state[r["ENTIDAD"]] += 1
              by_act[kind] += 1
    res = {"schema": "investedia.facilities-denue/v1", "country": "MX", "count": len(rows), "min_employees_band": min_band,
           "attribution": "Fuente: INEGI, Directorio Estadistico Nacional de Unidades Economicas (DENUE) 11/2026",
           "licence": "Terminos de Libre Uso de la Informacion del INEGI", "by_state": dict(by_state.most_common()),
           "by_kind": dict(by_act.most_common()), "facilities": rows}
    json.dump(res, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: v for k, v in res.items() if k not in ("facilities", "by_state")}, ensure_ascii=False)[:900])


if __name__ == "__main__":
    a = sys.argv[1:]
    mb = 251
    if "--min-band" in a:
        i = a.index("--min-band"); mb = int(a[i + 1]); del a[i:i + 2]
    run([Path(x) for x in a[:-1]], Path(a[-1]), mb)
