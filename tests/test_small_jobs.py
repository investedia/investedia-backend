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
