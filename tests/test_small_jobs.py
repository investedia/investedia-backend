"""Offline data adapters using saved snapshots only."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "workers/news-trial"))
import runner


class History(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {}
        for p in (ROOT / "assets/hist").glob("*.json"):
            d = json.loads(p.read_bytes())
            if d["src"] == "Yahoo Finance" and d["s"] != "TASI":
                cls.files[p.name] = d

    def test_exact_universe_and_failed_source(self):
        state = {"files": self.files}
        runner.validate_data(state, "hist-data")
        for bad in [{}, dict(list(self.files.items())[1:]), {**self.files, "AAPL.json": {}}]:
            with self.assertRaises(ValueError):
                runner.validate_data({"files": bad}, "hist-data")
        with patch.dict(runner.DATA_SOURCES, {"hist-data": ()}), patch.object(runner.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "offline")):
            with self.assertRaises(subprocess.CalledProcessError):
                runner.run_data(state, "hist-data")

    def test_history_refuses_stale_partial_and_no_refresh(self):
        now = max(x["daily"][-1][0] for x in self.files.values())
        older = {name: {**v, "daily": v["daily"][:-1]} for name, v in self.files.items()}
        runner.check_history_refresh(older, self.files, now)
        for before, after, at in [(older, self.files, now + 10*86400), (self.files, older, now),
                                  (self.files, self.files, now), (self.files, {}, now)]:
            with self.assertRaises(ValueError):
                runner.check_history_refresh(before, after, at)

    def test_saved_history_success_in_disposable_storage(self):
        older = {name: {**v, "daily": v["daily"][:-1]} for name, v in self.files.items()}
        def refresh(command, **kw):
            self.assertEqual(command[-1], "scripts/update_hist.py")
            self.assertNotIn("GEMINI_API_KEY", kw["env"])
            for name, chart in self.files.items():
                (Path(kw["cwd"]) / "assets/hist" / name).write_bytes(json.dumps(chart).encode())
        with patch.dict(runner.DATA_SOURCES, {"hist-data": ()}), patch.object(runner.subprocess, "run", side_effect=refresh), patch.object(runner, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromtimestamp(max(d["weekly"][-1][0] for d in self.files.values()) + 3*86400, timezone.utc)
            result = runner.run_data({"files": older}, "hist-data")
            self.assertEqual(result["files"], self.files)
            self.assertEqual(result["summary"]["gemini_calls"], 0)


class Prices(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import update_news_prices as producer
        cls.producer = producer
        def read(name):
            return json.loads((ROOT / "assets/globe" / (name + ".json")).read_bytes())
        pending = {}
        for call in read("news-ledger")["calls"]:
            s = call.get("sym")
            if call.get("res") == "pending" and not call.get("legacy") and s and not s.startswith("FRED:"):
                pending.setdefault(s, call.get("name") or s)
        cls.state = {"files": {"pending-symbols.json": pending}}
        cls.markets = read("markets")
        cls.prices = read("news-prices")
        cls.now = datetime.fromisoformat(cls.prices["asof"])
        # The saved feed is later than the quotes. Use only already-covered stories.
        news = read("news-live")
        mk = {a["s"] for a in cls.markets["assets"]}
        rows = [s for s in news["stories"] if producer.wanted_assets([s], mk).keys() <= cls.prices["assets"].keys()]
        cls.feed = {"data": {"stories": rows}, "meta": {"count": len(rows), "fetched_at": news["updated_at"]}}
        cls.want = producer.requested(rows, mk, pending)[0].keys()
        cls.output = {**cls.prices, "assets": {s: cls.prices["assets"][s] for s in cls.want}}

    def test_strict_success_and_partial_producer_refused(self):
        def generate(command, **kw):
            self.assertEqual(command[1:], ["update_news_prices.py", "--strict"])
            dest = Path(kw["cwd"]) / "assets/globe"
            self.assertFalse((dest / "news-ledger.json").exists())
            self.assertFalse((dest / "news-prices.json").exists())
            (dest / "news-prices.json").write_text(json.dumps(output), encoding="utf-8")
        with patch.object(runner.subprocess, "run", side_effect=generate), patch.object(runner, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            # Snapshot dates differ. Test the input age gate separately at the feed clock.
            with patch.object(runner, "prepare_prices", return_value=self.want):
                output = self.output
                result = runner.run_data(self.state, "news-prices")
                self.assertEqual(result["files"]["news-prices.json"], output)
                self.assertEqual(result["summary"]["gemini_calls"], 0)
                self.assertEqual(len(result["summary"]["symbols_sha256"]), 64)
                output = {**output, "assets": dict(list(output["assets"].items())[1:])}
                with self.assertRaisesRegex(ValueError, "Incomplete"):
                    runner.run_data(self.state, "news-prices")

    def test_price_input_failure_staleness_and_coverage(self):
        import tempfile
        from datetime import timedelta
        at = datetime.fromisoformat(self.feed["meta"]["fetched_at"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets/globe").mkdir(parents=True)
            (root / "update_news_prices.py").write_bytes((ROOT / "update_news_prices.py").read_bytes())
            with patch.object(runner, "price_input", side_effect=[self.feed, self.markets] * 2):
                pending = self.state["files"]["pending-symbols.json"]
                self.assertEqual(runner.prepare_prices(root, pending, at), self.want)
                with self.assertRaisesRegex(ValueError, "Stale"):
                    runner.prepare_prices(root, pending, at + timedelta(hours=13))
        with patch.object(runner, "price_input", side_effect=OSError), patch.object(runner.subprocess, "run") as process:
            with self.assertRaises(OSError):
                runner.run_data(self.state, "news-prices")
            process.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Stale"):
            runner.check_prices(self.output, self.want, at)
        with self.assertRaisesRegex(ValueError, "pending"):
            runner.validate_data({"files": {"pending-symbols.json": {}}}, "news-prices")

    def test_strict_source_loss_never_restamps_previous_quotes(self):
        import tempfile
        p = self.producer
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "G", tmp), patch.object(p, "STRICT", True), \
                patch.object(p, "fetch", return_value=None), patch.object(p, "fred", return_value=None):
            for name, value in {**self.state["files"], "markets.json": self.markets, "news-live.json": self.feed["data"],
                                "news-prices.json": self.prices}.items():
                (Path(tmp) / name).write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                p.main()
            self.assertEqual(json.loads((Path(tmp) / "news-prices.json").read_bytes()), self.prices)
        with patch.object(p.time, "time", return_value=self.now.timestamp() + 8*86400):
            self.assertFalse(p.fresh(self.now.timestamp()))

    def test_strict_yahoo_checks_last_usable_bar_and_market_time(self):
        import io
        p = self.producer
        chart = json.loads((ROOT / "assets/hist/AAPL.json").read_bytes())
        bars = chart["daily"][-22:]
        stamps = [r[0] for r in bars]
        closes = [r[4] for r in bars]
        data = {"timestamp": stamps, "indicators": {"quote": [{"close": closes}]}, "meta": {"regularMarketTime": stamps[-1]}}
        def request(*args, **kwargs):
            return io.BytesIO(json.dumps({"chart": {"result": [data]}}).encode())
        with patch.object(p, "STRICT", True), patch.object(p.time, "time", return_value=stamps[-1]), \
                patch.object(p.urllib.request, "urlopen", side_effect=request), patch.object(p.time, "sleep"):
            self.assertEqual(p.fetch(chart["s"]), closes)
            data["meta"]["regularMarketTime"] = stamps[0]
            self.assertIsNone(p.fetch(chart["s"]))
            data["meta"]["regularMarketTime"] = stamps[-1]
            data["indicators"]["quote"][0]["close"] = closes[:6] + [None] * (len(closes)-6)
            self.assertIsNone(p.fetch(chart["s"]))


    def test_strict_fred_freshness_uses_last_nonempty_observation(self):
        import io
        p = self.producer
        chart = next(d for path in (ROOT / "assets/hist").glob("*.json")
                     if (d := json.loads(path.read_bytes()))["src"].startswith("FRED") and len(d["daily"]) > 22)
        rows = chart["daily"][-22:]
        dates = [datetime.fromtimestamp(r[0], timezone.utc).date().isoformat() for r in rows]
        csv = "observation_date," + chart["s"] + "\n" + "\n".join(d + "," + str(r[4]) for d,r in zip(dates,rows))
        with patch.object(p, "STRICT", True), patch.object(p.time, "time", return_value=rows[-1][0]), \
                patch.object(p.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(csv.encode())):
            self.assertEqual(p.fred(chart["s"]), [r[4] for r in rows])
            csv = "\n".join(csv.splitlines()[:7]) + "\n" + dates[-1] + ",."
            self.assertIsNone(p.fred(chart["s"]))


class Exports(unittest.TestCase):
    def test_container_exports_only_the_selected_public_payload(self):
        from http.server import HTTPServer
        import threading
        import urllib.request
        import urllib.error
        from tools.cloudflare.small_job_seed import pack
        with HTTPServer(("127.0.0.1", 0), runner.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = "http://127.0.0.1:" + str(server.server_port)
            try:
                for job in ("news-prices", "hist-data"):
                    if job == "news-prices":
                        seed = pack(ROOT, job)
                        files = runner.decode_bundle(seed, lambda state: runner.validate_data(state, job))["files"]
                        files["news-prices.json"] = json.loads((ROOT / "assets/globe/news-prices.json").read_bytes())
                    else:
                        files = {path.name: d for path in (ROOT / "assets/hist").glob("*.json")
                                 if (d := json.loads(path.read_bytes()))["src"] == "Yahoo Finance" and d["s"] != "TASI"}
                        seed = runner.encode_bundle({"files": files})
                    result = {"files": files, "summary": {"trial": True, "job": job}}
                    for enabled in (False, True):
                        headers = {"X-Data-Export": "1"} if enabled else {}
                        with patch.object(runner, "run_data", return_value=result):
                            request = urllib.request.Request(base + "/run?job=" + job, data=seed, headers=headers)
                            with urllib.request.urlopen(request, timeout=15) as response:
                                self.assertEqual(response.status, 200)
                                response.read()
                        url = base + "/output?kind=" + job
                        if not enabled:
                            with self.assertRaises(urllib.error.HTTPError) as err:
                                urllib.request.urlopen(url, timeout=5)
                            self.assertEqual(err.exception.code, 404)
                            err.exception.close()
                            continue
                        with urllib.request.urlopen(url, timeout=5) as response:
                            body = response.read()
                        if job == "hist-data":
                            rows = [json.loads(row) for row in body.splitlines()]
                            self.assertEqual({d["s"] + ".json": d for d in rows}, files)
                        else:
                            self.assertEqual(json.loads(body), files["news-prices.json"])
                            self.assertNotIn(b"pending-symbols", body)
            finally:
                server.shutdown()
                thread.join(timeout=5)
