"""Run the unchanged priority producer in disposable storage; never publish."""
import argparse
import gzip
import hashlib
import math
import io
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit, parse_qs
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = Path(__file__).resolve().parents[2]
LIMIT = 32 * 1024 * 1024
EXPANDED_LIMIT = 128 * 1024 * 1024
INDEX_SOURCES = ("workers/news-trial/index_job.py", ".local/cloudflare-library-index/baseline.json",
                 ".local/cloudflare-library-index/all.json", ".local/cloudflare-library-index/news_library_index.py")
STATE_NAMES = {"news-live.json", "news-archive.json", "news-48h.json", "news-seen.json",
               "news-status.json", "threads.json", "photos/index.json", "photos/blocked.json"}
SOURCES = ("update_globe_news.py", "news_core.py", "registry.py", "events.py", "tools/news_library.py",
           "tools/globe-news/connections.py", "tools/projects/news_links.py", "tools/globe-news/iso.json", "tools/globe-news/wb-countries.json",
           "tools/push-news-to-worker.py", "tools/push-connections-to-worker.py",
           "data/registry.json", "assets/quotes.js", "assets/globe/countries-50m.json",
           "assets/globe/iso.json", "assets/globe/markets.json", "assets/globe/projects.json")


def allowed(name):
    return name in STATE_NAMES or bool(re.fullmatch(r"events/[0-9]{4}-[0-9]{2}-[0-9]{2}\.json|library/[A-Za-z0-9_-]+\.json", name))


class StaleState(ValueError):
    def __init__(self):
        super().__init__("stale_state")


def check_news_age(status, now, allow_stale=False):
    # Both tiers advance the same state. Attempts, article dates and upload time do not.
    tiers = status.get("tiers") if isinstance(status, dict) else None
    successes = []
    for tier in ("priority", "broad"):
        entry = tiers.get(tier) if isinstance(tiers, dict) else None
        stamp = entry.get("last_success") if isinstance(entry, dict) else None
        if stamp is None:
            continue
        if not isinstance(stamp, str):
            raise StaleState()
        try:
            success = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            raise StaleState() from None
        if success.tzinfo is None or success > now:
            raise StaleState()
        successes.append(success)
    if not successes or (not allow_stale and now - max(successes) > timedelta(hours=12)):
        raise StaleState()


def validate(state):
    if not isinstance(state, dict) or not isinstance(state.get("files"), dict):
        raise ValueError("Invalid trial state")
    for name, value in state["files"].items():
        if not allowed(name) or not isinstance(value, (dict, list)):
            raise ValueError("Disallowed trial state file")
    for name in ("news-live.json", "news-archive.json", "news-seen.json", "news-status.json", "photos/index.json"):
        if name not in state["files"]:
            raise ValueError("Missing required trial state")
    for name in ("news-live.json", "news-archive.json"):
        feed = state["files"][name]
        if not isinstance(feed, dict) or not isinstance(feed.get("stories"), list):
            raise ValueError("Invalid saved feed")
    return state


def pack(root, include_library=True):
    g = root / "assets/globe"
    paths = [g / name for name in STATE_NAMES if (g / name).is_file()]
    paths += list((g / "events").glob("*.json"))
    if include_library:
        paths += list((g / "library").glob("*.json"))
    files = {f.relative_to(g).as_posix(): json.loads(f.read_text(encoding="utf-8")) for f in paths}
    return validate({"files": files})


def encode_bundle(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > EXPANDED_LIMIT:
        raise ValueError("Expanded trial state exceeds 128 MiB")
    body = gzip.compress(raw, compresslevel=6, mtime=0)
    if len(body) > LIMIT:
        raise ValueError("Compressed trial state exceeds 32 MiB")
    return body


def decode_bundle(body, validator=validate):
    if len(body) > LIMIT:
        raise ValueError("Trial transfer exceeds 32 MiB")
    if body.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as source:
            body = source.read(EXPANDED_LIMIT + 1)
        if len(body) > EXPANDED_LIMIT:
            raise ValueError("Expanded trial state exceeds 128 MiB")
    return validator(json.loads(body))


class GenerationFailed(ValueError):
    def __init__(self, status):
        super().__init__("News generation did not report a fresh success")
        self.diagnostic = {
            "fetched": int(status.get("fetched") or 0),
            "candidates": int(status.get("candidates") or 0),
            "gemini_ok": status.get("gemini_ok") is True,
            "failed_source_count": len(status.get("failed_sources") or []),
            "http_statuses": sorted({int(code) for message in status.get("errors", []) for code in re.findall(r"HTTP\s+(\d{3})", str(message))})[:10],
        }


def live_outputs(root, tier):
    def module(name):
        spec = importlib.util.spec_from_file_location(name.replace('-', '_'), root / 'tools' / (name + '.py'))
        value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value); return value
    news = module('push-news-to-worker')
    outputs = {'news': news.payload(root=root, limit=80 if tier == 'broad' else 40),
               'connections': module('push-connections-to-worker').payload(root / 'assets/globe/connections.json')}
    days = news.library_days(root)
    if days: outputs['library'] = {'days': days}
    return outputs


def rebuild_outputs(result, base=BASE):
    # Reuse the same adapters from saved bytes. Never run either producer on replay.
    with tempfile.TemporaryDirectory(prefix="news-export-") as tmp:
        root = Path(tmp)
        for name in ("tools/push-news-to-worker.py", "tools/push-connections-to-worker.py"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / name, root / name)
        g = root / "assets/globe"
        (g / "events").mkdir(parents=True)
        for name, value in result["files"].items():
            if name == "news-live.json" or name.startswith("events/"):
                (g / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        (g / "connections.json").write_text(json.dumps(result["connections"], ensure_ascii=False), encoding="utf-8")
        outputs = live_outputs(root, result["summary"]["tier"])
        outputs["news"]["stats"]["projects"] = result["project_count"]
        if not outputs["news"]["generated_at"]:
            raise ValueError("Missing original feed timestamp")
        return {key: json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
                for key, value in outputs.items()}


def run(state, base=BASE, tier="priority", export_live=False, azure_enabled=False, allow_stale=False):
    if tier not in ("priority", "broad"):
        raise ValueError("Unknown news tier")
    files = state.get("files") if isinstance(state, dict) else None
    status = files.get("news-status.json") if isinstance(files, dict) else None
    check_news_age(status, datetime.now(timezone.utc), allow_stale)
    validate(state)
    # Caller cannot supply commands, environment variables, URLs or filesystem paths.
    with tempfile.TemporaryDirectory(prefix="news-trial-") as tmp:
        root = Path(tmp)
        for name in SOURCES:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / name, target)
        g = root / "assets/globe"
        (root / "docs/assets/globe").mkdir(parents=True)
        for name, value in state["files"].items():
            target = g / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        started = datetime.now(timezone.utc)
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "NEWS_TIER": tier, "GEMINI_API_KEY": "trial-proxy", "PIXABAY_KEY": "",
               "SSL_CERT_FILE": "/etc/cloudflare/certs/cloudflare-containers-ca.crt"}
        if azure_enabled:
            # The proxy injects the existing backup credential; the producer gets placeholders only.
            env.update(AZURE_OPENAI_ENDPOINT="https://azure-backup.invalid", AZURE_OPENAI_API_KEY="trial-proxy")
        # Never relay producer logs: upstream errors can include request details.
        for script in ("update_globe_news.py", "tools/globe-news/connections.py"):
            subprocess.run([sys.executable, str(root / script)], cwd=root, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=720)
            if script == "update_globe_news.py":
                status = json.loads((g / "news-status.json").read_text(encoding="utf-8"))
                tier_status = status.get("tiers", {}).get(tier, {})
                success = tier_status.get("last_success")
                if (not success or success != status.get("ran_at") or success != tier_status.get("last_run")
                        or datetime.fromisoformat(success.replace("Z", "+00:00")) < started.replace(microsecond=0)):
                    raise GenerationFailed(status)
                if not status.get("fetched"):
                    raise ValueError("No sources fetched; trial cannot count as a successful comparison")
        result = pack(root)
        if export_live:
            # Snapshot the sole static input so an image change cannot change replay totals.
            result["project_count"] = len(json.loads((g / "projects.json").read_bytes())["projects"])
        result["connections"] = json.loads((g / "connections.json").read_text(encoding="utf-8"))
        result["summary"] = {"trial": True, "tier": tier, "started_at": started.isoformat(),
                             "finished_at": datetime.now(timezone.utc).isoformat(),
                             "articles": len(result["files"]["news-live.json"]["stories"]),
                             "failed_sources": status.get("failed_sources", []),
                             "new_articles": status.get("new_stories", 0)}
        return result


CALENDAR_SOURCES = ("update_calendar.py", "calendar_fred.py", "calendar_official.py", "calendar_central_banks.py", "workers/news-trial/calendar_job.py")


def validate_calendar(state):
    if not isinstance(state, dict) or not isinstance(state.get("files"), dict) or set(state.get("files", {})) != {"calendar-live.json"}:
        raise ValueError("Invalid calendar trial state")
    data = state["files"]["calendar-live.json"]
    if not isinstance(data, dict) or not all(isinstance(data.get(key), list) for key in ("events", "earnings")):
        raise ValueError("Invalid saved calendar")
    return state


def run_calendar(state, base=BASE, fred_enabled=False):
    validate_calendar(state)
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="calendar-trial-") as tmp:
        root = Path(tmp)
        for name in CALENDAR_SOURCES:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / name, target)
        (root / "assets").mkdir(exist_ok=True)
        (root / "assets/calendar-live.json").write_text(json.dumps(state["files"]["calendar-live.json"]), encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "CALENDAR_UNLICENSED": "off", "FRED_API_KEY": "trial-proxy" if fred_enabled else "",
               "SSL_CERT_FILE": "/etc/cloudflare/certs/cloudflare-containers-ca.crt"}
        subprocess.run([sys.executable, str(root / "workers/news-trial/calendar_job.py")], cwd=root, env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=360)
        data = json.loads((root / "assets/calendar-live.json").read_text(encoding="utf-8"))
        status = json.loads((root / "calendar-trial-status.json").read_text(encoding="utf-8"))
        if not status.get("official_events") or datetime.fromisoformat(data["updated_at"].replace("Z", "+00:00")) < started.replace(microsecond=0):
            raise ValueError("No fresh official calendar result")
        result = validate_calendar({"files": {"calendar-live.json": data}})
        result["summary"] = {"trial": True, "job": "calendar", "started_at": started.isoformat(),
                             "finished_at": datetime.now(timezone.utc).isoformat(), "events": len(data["events"]),
                             "earnings": len(data["earnings"]), **status}
        return result


DATA_JOBS = ("markets", "fx", "economy-history", "country-basics", "hist-data", "news-prices")
FRONTEND = ".local/cloudflare-frontend/"
DATA_SOURCES = {
    "news-prices": ("update_news_prices.py",),
    "hist-data": tuple(FRONTEND + name for name in ("scripts/update_hist.py", "scripts/update_markets.py",
                        "data/registry.json", "assets/globe/markets.json", "assets/globe/price-map.json")),
    "markets": (FRONTEND + "scripts/update_markets.py", FRONTEND + "data/registry.json"),
    "fx": (FRONTEND + "scripts/fx_ecb.py",),
    "economy-history": (FRONTEND + "scripts/economy_history.py",),
    "country-basics": ("tools/coverage/country_basics.py", "assets/globe/iso.json", "assets/globe/economy.json",
                       "data/market-country-facts.json", "assets/globe/countries-50m.json"),
}


# Pin the complete Yahoo universe at the staged frontend revision. FRED and
# the single-observation TASI file stay static.
HIST_SYMBOLS = "08932839ae1d8836b791d513b35fd3d456e7dc96b6958a682f2819cdb71c6d39"


def validate_history(files):
    symbols = sorted(name[:-5] for name in files)
    if hashlib.sha256(",".join(symbols).encode()).hexdigest() != HIST_SYMBOLS:
        raise ValueError("Incomplete history universe")
    for name, chart in files.items():
        if chart.get("s") != name[:-5] or chart.get("src") != "Yahoo Finance" or chart.get("held"):
            raise ValueError("Wrong chart")
        for field, minimum in (("daily", 180), ("weekly", 52)):
            rows = chart.get(field)
            if not isinstance(rows, list) or not minimum <= len(rows) <= 400:
                raise ValueError("Incomplete chart")
            last = 0
            for row in rows:
                if (not isinstance(row, list) or len(row) != 6 or type(row[0]) is not int or row[0] <= last
                        or not all(type(v) in (float, int) and math.isfinite(v) for v in row)):
                    raise ValueError("Invalid history bars")
                last = row[0]


def check_history_refresh(before, after, now):
    if before.keys() != after.keys():
        raise ValueError("Incomplete history set")
    changed = 0
    for name, chart in after.items():
        old = before[name]
        if chart == old:
            continue
        if (chart["daily"][-1][0] <= old["daily"][-1][0] or chart["weekly"][-1][0] < old["weekly"][-1][0]
                or any(not -300 <= now - chart[k][-1][0] <= days * 86400 for k, days in (("daily", 4), ("weekly", 10)))):
            raise ValueError("Stale history")
        changed += 1
    if not changed:
        raise ValueError("No history advanced")


# Only the symbol/name projection of the frozen pending set is allowed.
PENDING_SHA = "3f1f321e6b11eb44c3e2d3c4159916089c9e01718024664f5dfc9335cdcc107c"


def price_input(kind, limit):
    with urllib.request.urlopen("http://snapshot-input/" + kind, timeout=30) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Oversized price input")
    return json.loads(body)


def prepare_prices(root, pending, started):
    feed = price_input("news", 12 * 1024 * 1024)
    markets = price_input("markets", 4 * 1024 * 1024)
    validate_data({"files": {"markets.json": markets}}, "markets")
    for stamp, hours in ((feed["meta"]["fetched_at"], 12), (markets["asof"], 7 * 24)):
        if not -300 <= (started - datetime.fromisoformat(stamp)).total_seconds() <= hours * 3600:
            raise ValueError("Stale price input")
    news = feed["data"]["stories"]
    if (not isinstance(news, list) or not 50 <= len(news) <= 5000 or len(news) != feed["meta"]["count"]
            or any(not s.get("id") or not s.get("published_at") for s in news)
            or len({s["id"] for s in news}) != len(news)):
        raise ValueError("Incomplete price input")
    spec = importlib.util.spec_from_file_location("trial_prices", root / "update_news_prices.py")
    producer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(producer)
    want, _ = producer.requested(news, {a["s"] for a in markets["assets"]}, pending)
    if len(want) > 500 or any(not re.fullmatch(r"[A-Za-z0-9.^=-]{1,80}|FRED:[A-Za-z0-9_]{1,64}", s) for s in want):
        raise ValueError("Invalid price universe")
    for name, value in (("news-live", feed["data"]), ("markets", markets), ("pending-symbols", pending)):
        (root / "assets/globe" / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")
    return set(want)


def check_prices(data, expected, started):
    stamp = datetime.fromisoformat(data["asof"])
    if not started.replace(microsecond=0) <= stamp <= datetime.now(timezone.utc) + timedelta(minutes=5):
        raise ValueError("Stale news prices")
    if data["assets"].keys() != expected or data.get("held"):
        raise ValueError("Incomplete news prices")
    for s, row in data["assets"].items():
        if (row["s"] != s or row.get("held") or not row.get("n") or row["t"] not in ("stocks", "crypto", "fx", "rate")
                or not isinstance(row["sp"], list) or not 6 <= len(row["sp"]) <= 22
                or not all(type(v) in (float, int) and math.isfinite(v) for v in [row["p"], row["d"], row["w"], *row["sp"]])):
            raise ValueError("Invalid news prices")


def validate_data(state, job):
    if job not in DATA_JOBS or not isinstance(state, dict) or not isinstance(state.get("files"), dict):
        raise ValueError("Invalid data trial state")
    for name, data in state["files"].items():
        valid = name == {"markets": "markets.json", "fx": "fx-ecb.json", "country-basics": "country-basics.json"}.get(job)
        if job == "news-prices":
            valid = name in ("pending-symbols.json", "news-prices.json")
        if job == "hist-data":
            valid = bool(re.fullmatch(r"[A-Z0-9]{1,16}\.json", name))
        if job == "economy-history":
            valid = bool(re.fullmatch(r"[A-Z]{2,3}\.json", name))
        if not valid or not isinstance(data, dict):
            raise ValueError("Disallowed data trial file")
    if job == "news-prices":
        pending = state["files"].get("pending-symbols.json")
        if hashlib.sha256(json.dumps(pending, sort_keys=True).encode()).hexdigest() != PENDING_SHA:
            raise ValueError("Invalid pending projection")
    if job == "hist-data":
        validate_history(state["files"])
    if job == "markets":
        assets = state["files"].get("markets.json", {}).get("assets")
        if not isinstance(assets, list) or not assets or len(assets) > 1000:
            raise ValueError("Missing market seed")
        symbols = []
        for asset in assets:
            if not isinstance(asset, dict) or not isinstance(asset.get("s"), str) or len(asset["s"]) > 80:
                raise ValueError("Invalid market asset")
            symbols.append(asset["s"])
        if len(set(symbols)) != len(symbols):
            raise ValueError("Duplicate market asset")
    return state


def run_data(state, job, base=BASE):
    validate_data(state, job)
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="data-trial-") as tmp:
        root = Path(tmp)
        for name in DATA_SOURCES[job]:
            relative = name.removeprefix(FRONTEND)
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / name, target)
        (root / "assets/globe").mkdir(parents=True, exist_ok=True)
        (root / "docs/assets/globe").mkdir(parents=True, exist_ok=True)
        if job == "markets":
            (root / "assets/globe/markets.json").write_text(json.dumps(state["files"]["markets.json"]), encoding="utf-8")
        if job == "hist-data":
            hist = root / "assets/hist"
            hist.mkdir()
            for name, chart in state["files"].items():
                (hist / name).write_text(json.dumps(chart, separators=(",", ":")), encoding="utf-8")
        if job == "news-prices":
            pending = state["files"]["pending-symbols.json"]
            expected = prepare_prices(root, pending, started)
        commands = {
            "news-prices": ["update_news_prices.py", "--strict"],
            "hist-data": ["scripts/update_hist.py"],
            "markets": ["scripts/update_markets.py"], "fx": ["scripts/fx_ecb.py"],
            "economy-history": ["scripts/economy_history.py", "--output", "out/economy-history"],
            "country-basics": ["tools/coverage/country_basics.py", "--fetch", "--output", "out/country-basics.json"],
        }
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "SSL_CERT_FILE": "/etc/cloudflare/certs/cloudflare-containers-ca.crt"}
        subprocess.run([sys.executable, *commands[job]], cwd=root, env=env, check=True, timeout=900,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        paths = {"news-prices": [root / "assets/globe/news-prices.json"],
                 "hist-data": sorted((root / "assets/hist").glob("*.json")), "markets": [root / "assets/globe/markets.json"], "fx": [root / "assets/globe/fx-ecb.json"],
                 "country-basics": [root / "out/country-basics.json"],
                 "economy-history": list((root / "out/economy-history").glob("*.json"))}[job]
        files = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in paths}
        if not files:
            raise ValueError("No data produced")
        if job == "markets":
            data = files["markets.json"]
            if (datetime.fromisoformat(data["asof"].replace("Z", "+00:00")) < started.replace(microsecond=0)
                    or [a["s"] for a in data["assets"]] != [a["s"] for a in state["files"]["markets.json"]["assets"]]):
                raise ValueError("Stale or changed market universe")
        elif job == "fx":
            data = files["fx-ecb.json"]
            if data.get("schema") != "investedia.fx-ecb/v1" or len(data.get("usd", {})) < 20:
                raise ValueError("Incomplete ECB result")
        elif job == "country-basics":
            data = files["country-basics.json"]
            if data["refresh"]["failed_fields"] or not data["countries"]:
                raise ValueError("Incomplete country result")
        elif job == "news-prices":
            check_prices(files["news-prices.json"], expected, started)
            files["pending-symbols.json"] = pending
        elif job == "hist-data":
            validate_history(files)
            check_history_refresh(state["files"], files, started.timestamp())
        elif not {"US.json", "GB.json", "EMU.json", "WLD.json"} <= files.keys():
            raise ValueError("Incomplete history result")
        result = validate_data({"files": files}, job)
        result["summary"] = {"trial": True, "job": job, "started_at": started.isoformat(),
                             "finished_at": datetime.now(timezone.utc).isoformat(), "files": len(files),
                             "review_only": job in ("economy-history", "country-basics"), "gemini_calls": 0}
        if job == "news-prices":
            result["summary"]["symbols_sha256"] = hashlib.sha256(",".join(sorted(expected)).encode()).hexdigest()
        return result


LIBRARY_SOURCES = ("tools/publish_library.py",)


def run_library(state, base=BASE):
    validate(state)
    started = datetime.now(timezone.utc)
    spec = importlib.util.spec_from_file_location("trial_existing_publisher", base / LIBRARY_SOURCES[0])
    publisher = importlib.util.module_from_spec(spec); spec.loader.exec_module(publisher)
    with tempfile.TemporaryDirectory(prefix="library-trial-") as tmp:
        root = Path(tmp); g = root / "assets/globe"; g.mkdir(parents=True)
        for name in publisher.FEEDS:
            (g / name).write_text(json.dumps(state["files"].get(name, {}), ensure_ascii=False), encoding="utf-8")
        articles = publisher.robot_stories(root)
    if not articles:
        raise ValueError("No complete saved articles")
    files = {**state["files"], **{"library/" + sid + ".json": article for sid, article in articles.items()}}
    return {"files": files, "summary": {"trial": True, "job": "library", "gemini_calls": 0,
            "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
            "articles": len(articles)}}


def library_page(articles, cursor):
    if not isinstance(cursor, int) or cursor < 0 or cursor > len(articles) or len(articles) > 10000:
        raise ValueError("Invalid library cursor")
    rows = articles[cursor:cursor + 10]
    for article in rows:
        if (not isinstance(article, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", str(article.get("id", "")))
                or not article.get("headline") or not article.get("published_at") or not article.get("source")
                or not article.get("location") or article.get("demo")
                or len(json.dumps(article, ensure_ascii=False).encode()) > 512 * 1024):
            raise ValueError("Invalid library article")
    return {"articles": rows, "next": cursor + len(rows), "total": len(articles)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200); self.end_headers(); return
        try:
            url = urlsplit(self.path); query = parse_qs(url.query)
            if url.path == "/output":
                kinds = query.get("kind", [])
                if set(query) != {"kind"} or len(kinds) != 1 or kinds[0] not in ("news", "connections", "library", "calendar", "markets", "fx", "hist-data", "news-prices"):
                    raise ValueError("Invalid output request")
                if getattr(self.server, "news_export", None) is not None:
                    try:
                        self.server.live_outputs = rebuild_outputs(self.server.news_export)
                        self.server.news_export = None
                    except Exception:
                        self.send_response(503); self.end_headers(); return
                body = getattr(self.server, "live_outputs", {}).get(kinds[0])
                self.send_response(200 if body is not None else 404)
                body = body if body is not None else b'{}'
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body); return
            if url.path == "/index":
                names = query.get("file", [])
                if set(query) != {"file"} or len(names) != 1 or names[0] not in getattr(self.server, "index_files", {}):
                    raise ValueError("Invalid index export")
                body = self.server.index_files[names[0]]
                self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body))); self.end_headers()
                view = memoryview(body)
                chunk = 64 * 1024
                for offset in range(0, len(view), chunk):
                    self.wfile.write(view[offset:offset + chunk])
                return
            cursors = query.get("cursor", [])
            if url.path != "/library" or set(query) != {"cursor"} or len(cursors) != 1 or not cursors[0].isascii() or not cursors[0].isdigit():
                raise ValueError("Invalid library request")
            body = json.dumps(library_page(getattr(self.server, "library", []), int(cursors[0])), ensure_ascii=False).encode()
            self.send_response(200)
        except (ValueError, TypeError):
            body = b'{"error":"Invalid library request"}'; self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        self.server.library = []
        self.server.index_files = {}
        self.server.news_export = None
        self.server.live_outputs = {}
        try:
            length = int(self.headers.get("Content-Length", "0"))
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            jobs = query.get("job", ["news"])
            tiers = query.get("tier", ["priority"])
            if url.path != "/run" or len(jobs) != 1 or jobs[0] not in ("news", "resume", "calendar", "library", "library-index", *DATA_JOBS) or len(tiers) != 1 or tiers[0] not in ("priority", "broad") or not 0 < length <= LIMIT:
                raise ValueError("Invalid request")
            raw = self.rfile.read(length)
            if jobs[0] == "resume":
                result = decode_bundle(raw)
                summary = result["summary"]
                if summary.get("trial") is not True or summary.get("tier") != tiers[0]:
                    raise ValueError("Invalid pending bundle")
            elif jobs[0] == "library-index":
                spec = importlib.util.spec_from_file_location("library_index_job", BASE / "workers/news-trial/index_job.py")
                module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
                seed = decode_bundle(raw, lambda value: value)
                del raw
                self.server.index_files, summary = module.build_index(seed)
                result = {"summary": summary}
            elif jobs[0] == "library":
                result = run_library(decode_bundle(raw))
            elif jobs[0] in DATA_JOBS:
                job = jobs[0]
                result = run_data(decode_bundle(raw, lambda value: validate_data(value, job)), job)
            elif jobs[0] == "calendar":
                result = run_calendar(decode_bundle(raw, validate_calendar), fred_enabled=self.headers.get("X-Fred-Enabled") == "1")
            else:
                seed = decode_bundle(raw, lambda value: value)
                result = run(seed, tier=tiers[0], export_live=self.headers.get("X-Live-Export") == "1",
                             azure_enabled=self.headers.get("X-Azure-Enabled") == "1",
                             allow_stale=self.headers.get("X-Allow-Stale-News") == "1")
            if jobs[0] in ("news", "resume", "library"):
                self.server.library = [data for name, data in sorted(result["files"].items()) if name.startswith("library/")]
                if jobs[0] == "resume" and summary.get("library_articles") != len(self.server.library):
                    raise ValueError("Invalid pending library")
                result["summary"]["library_articles"] = len(self.server.library)
            outputs = result.pop("live_outputs", {})
            if jobs[0] == "calendar" and self.headers.get("X-Live-Export") == "1": outputs = {"calendar": result["files"]["calendar-live.json"]}
            if jobs[0] in ("markets", "fx", "news-prices") and self.headers.get("X-Data-Export") == "1":
                outputs = {jobs[0]: result["files"][{"markets": "markets.json", "fx": "fx-ecb.json", "news-prices": "news-prices.json"}[jobs[0]]]}
            self.server.live_outputs = {kind: json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode() for kind, value in outputs.items()}
            if len(self.server.live_outputs.get("news-prices", b"")) > 4 * 1024 * 1024:
                raise ValueError("Oversized news prices")
            if jobs[0] == "hist-data" and self.headers.get("X-Data-Export") == "1":
                rows = [json.dumps(chart, allow_nan=False, separators=(",", ":")).encode() for chart in result["files"].values()]
                if any(len(row) > 65536 for row in rows) or sum(map(len, rows)) + len(rows) > 12 * 1024 * 1024:
                    raise ValueError("History export too large")
                self.server.live_outputs["hist-data"] = b"\n".join(rows)
            body = b"{}" if jobs[0] == "resume" else encode_bundle(result)
            if jobs[0] in ("news", "resume") and self.headers.get("X-Live-Export") == "1":
                self.server.news_export = result
            self.send_response(200)
            self.send_header("X-Trial-Summary", json.dumps(result["summary"], ensure_ascii=True))
        except StaleState:
            body = b'{"error":"stale_state"}'
            self.send_response(422)
        except GenerationFailed as error:
            self.server.live_outputs = {}
            body = json.dumps({"error": "generation_failed", "diagnostic": error.diagnostic}).encode()
            self.send_response(422)
        except Exception:
            self.server.live_outputs = {}
            body = b'{"error":"Trial failed; previous trial state retained"}'
            self.send_response(422)
        self.send_header("Content-Type", "application/gzip" if body.startswith(b"\x1f\x8b") else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack", type=Path, help="Write a seed locally; no uploads or network calls")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    if args.pack:
        try:
            body = encode_bundle(pack(BASE, include_library=False))
        except ValueError as error:
            raise SystemExit(str(error))
        args.pack.write_bytes(body)
        print("Wrote compressed trial seed locally:", len(body), "bytes; no articles generated or published")
    elif args.preflight:
        for name in SOURCES + CALENDAR_SOURCES + LIBRARY_SOURCES + INDEX_SOURCES + tuple(name for sources in DATA_SOURCES.values() for name in sources):
            if not (BASE / name).is_file():
                raise SystemExit("Missing trial source: " + name)
        print("Offline preflight passed")
    else:
        HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
