"""Check the licence of every candidate logo (Wikidata P154 -> Wikimedia Commons file) before it can be shown.

  python3 tools/companies/intel/logos.py WORK_DIR OUT_JSON

Reads work/wd-release-extra.json ({qid: {"logo": "File name.svg"}}), asks the Commons API for each file's licence metadata
(50 titles per request, serial, maxlag, honours 429 Retry-After), and classifies:
  ok          public domain (incl. PD-textlogo / ineligible for copyright), CC0, CC BY, CC BY-SA -> may be shown with the
              recorded attribution; trademark rights are separate and noted on every record
  hold        any other or missing licence, file missing, or a non-free tag
Resumable: already checked files are skipped. No downloads of the images themselves.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from wikidata import UA  # noqa: E402

API = "https://commons.wikimedia.org/w/api.php"
OK = re.compile(r"^(public domain|pd\b|pd-|cc0|cc[- ]by(-sa)?[- ]\d|cc[- ]by(-sa)?$)", re.I)


def classify(meta: dict | None) -> tuple[str, str]:
    if not meta:
        return "hold", "file or licence metadata missing"
    lic = (meta.get("LicenseShortName") or {}).get("value", "")
    if (meta.get("NonFree") or {}).get("value") in ("true", True):
        return "hold", "non-free file"
    if OK.match(lic.strip()):
        return "ok", lic
    return "hold", f"licence not on the allow list: {lic or 'none'}"


def fetch(titles: list[str]) -> dict:
    q = urllib.parse.urlencode({"action": "query", "titles": "|".join("File:" + t for t in titles), "prop": "imageinfo",
                                "iiprop": "extmetadata|url", "iiextmetadatafilter": "LicenseShortName|Artist|NonFree|AttributionRequired",
                                "format": "json", "maxlag": "5"})
    for attempt in range(8):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{API}?{q}", headers={"User-Agent": UA}), timeout=60) as r:
                d = json.load(r)
            if "error" in d and d["error"].get("code") == "maxlag":
                time.sleep(10)
                continue
            return d.get("query", {})
        except urllib.error.HTTPError as e:
            time.sleep(int(e.headers.get("Retry-After", "120")) + 1 if e.code == 429 else 15 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError):
            time.sleep(15 * (attempt + 1))
    raise RuntimeError("Commons API unavailable")


def run(work: Path, out_path: Path, batch: int = 50, pause: float = 5.0):
    extra = json.load(open(work / "wd-release-extra.json"))
    files = sorted({v["logo"] for v in extra.values() if v.get("logo")})
    out = json.load(open(out_path)) if out_path.exists() else {}
    todo = [f for f in files if f not in out]
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        q = fetch(part)
        norm = {n["to"]: n["from"] for n in q.get("normalized", [])}
        seen = set()
        for page in q.get("pages", {}).values():
            title = norm.get(page.get("title"), page.get("title", ""))
            name = title.split(":", 1)[-1]
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata")
            status, why = classify(meta if "missing" not in page else None)
            artist = re.sub(r"<[^>]+>", "", (meta or {}).get("Artist", {}).get("value", "")).strip()
            out[name] = {"status": status, "licence": why, "artist": artist or None, "url": info.get("url"),
                         "page": info.get("descriptionurl"), "trademark": "logos may be trademarks; shown to identify the company only"}
            seen.add(name)
        for f in part:
            out.setdefault(f, {"status": "hold", "licence": "file not returned by Commons"})
        json.dump(out, open(out_path, "w"), ensure_ascii=False)
        print(f"  logos {min(i + batch, len(todo))}/{len(todo)}", flush=True)
        time.sleep(pause)
    res = {"files": len(files), "ok": sum(1 for v in out.values() if v["status"] == "ok"),
           "hold": sum(1 for v in out.values() if v["status"] == "hold")}
    print(json.dumps(res))
    return res


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
