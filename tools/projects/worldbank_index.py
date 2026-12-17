"""Light index of all World Bank projects (CC BY 4.0) for the shared ID crosswalk: wb:<project id> -> name, country, status.

  python3 tools/projects/worldbank_index.py OUT_JSON

Same API and politeness as worldbank_projects.py (500 rows per request, 3 s pause). No coordinates in the source.
Borrower / implementing agency names are kept as text only; they become company links only through an identifier.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from worldbank_projects import get  # noqa: E402

FL = "id,project_name,countrycode,countryshortname,status,boardapprovaldate,closingdate,borrower,impagency,url"


def run(out: Path):
    rows, os_ = {}, 0
    while True:
        d = get({"format": "json", "rows": 500, "os": os_, "fl": FL, "srt": "id", "order": "asc"})
        page = list((d.get("projects") or {}).values())
        if not page:
            break
        for p in page:
            cc = p.get("countrycode")
            rows[p["id"]] = {"name": p.get("project_name"), "iso2": cc[0] if isinstance(cc, list) and len(cc) == 1 else None,
                             "country": p.get("countryshortname"), "status": p.get("status"),
                             "approved": (p.get("boardapprovaldate") or "")[:10] or None, "closing": (p.get("closingdate") or "")[:10] or None,
                             "borrower": p.get("borrower"), "implementing_agency": p.get("impagency"), "url": p.get("url")}
        os_ += 500
        print(f"  {len(rows)}/{d.get('total')}", flush=True)
        if os_ >= int(d.get("total") or 0):
            break
        time.sleep(3)
    json.dump({"schema": "investedia.wb-project-index/v1", "count": len(rows), "licence": "CC BY 4.0",
               "attribution": "World Bank Projects & Operations (CC BY 4.0)", "retrieved": time.strftime("%Y-%m-%d"), "projects": rows},
              open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(len(rows))


if __name__ == "__main__":
    run(Path(sys.argv[1]))
