"""Offline isolation checks; no provider calls and no repository snapshot writes."""
import importlib.util
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("news_trial", ROOT / "workers/news-trial/runner.py")
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)

class NewsTrialTests(unittest.TestCase):
    def test_project_connection_dependency_is_present_in_disposable_image(self):
        dependency = "tools/projects/news_links.py"
        self.assertIn(dependency, trial.SOURCES)
        self.assertIn("COPY " + dependency + " " + dependency, (ROOT / "workers/news-trial/Dockerfile").read_text())
        self.assertIn("!" + dependency, (ROOT / "workers/news-trial/Dockerfile.dockerignore").read_text())
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "news_links.py"
            target.write_bytes((ROOT / dependency).read_bytes())
            spec = importlib.util.spec_from_file_location("isolated_project_links", target)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertTrue(callable(module.connections))

    @classmethod
    def setUpClass(cls):
        cls.seed = trial.pack(ROOT, include_library=False)

    def test_library_export_preserves_real_records_and_bounds_pages(self):
        rows = self.seed["files"]["news-live.json"]["stories"][:12]
        original = json.dumps(rows)
        first = trial.library_page(rows, 0)
        self.assertEqual(first["articles"], rows[:10])
        self.assertEqual(first["next"], 10)
        last = trial.library_page(rows, 10)
        self.assertEqual(last["articles"], rows[10:])
        self.assertEqual(last["next"], len(rows))
        self.assertEqual(json.dumps(rows), original)
        for cursor in (-1, len(rows) + 1, "0"):
            with self.assertRaises(ValueError):
                trial.library_page(rows, cursor)
        with self.assertRaises(ValueError):
            trial.library_page([{**rows[0], "id": "../key"}], 0)

    def test_container_library_endpoint_exports_only_bounded_article_pages(self):
        import http.client
        import threading
        server = trial.HTTPServer(("127.0.0.1", 0), trial.Handler)
        server.library = self.seed["files"]["news-live.json"]["stories"][:12]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            client.request("GET", "/library?cursor=0")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            page = json.loads(response.read())
            self.assertEqual(page["articles"], server.library[:10])
            for path in ("/library?cursor=-1", "/library?cursor=0&cursor=1", "/library?cursor=0&path=../key"):
                client.request("GET", path)
                response = client.getresponse()
                self.assertEqual(response.status, 400)
                response.read()
        finally:
            client.close(); server.shutdown(); server.server_close(); thread.join(timeout=5)

    def test_index_export_writes_bounded_views_of_the_original_bytes(self):
        from unittest.mock import Mock
        handler = Mock(path="/index?file=all.json")
        raw = (ROOT / "assets/globe/news-live.json").read_bytes()
        self.assertGreater(len(raw), 65536)
        handler.server.index_files = {"all.json": raw}
        trial.Handler.do_GET(handler)
        handler.send_response.assert_called_once_with(200)
        handler.send_header.assert_any_call("Content-Length", str(len(raw)))
        chunks = [call.args[0] for call in handler.wfile.write.call_args_list]
        self.assertTrue(all(isinstance(c, memoryview) and c.obj is raw and len(c) <= 65536 for c in chunks))
        self.assertEqual(b"".join(chunks), raw)

    def test_saved_library_copy_never_generates_and_preserves_every_article_field(self):
        original = json.dumps(self.seed, sort_keys=True)
        with patch.object(trial.subprocess, "run", side_effect=AssertionError("No process or AI calls permitted")):
            result = trial.run_library(self.seed)
        originals = {}
        for name in ("news-live.json", "news-48h.json", "news-archive.json"):
            for row in self.seed["files"].get(name, {}).get("stories", []):
                originals.setdefault(row["id"], row)
        articles = {name[8:-5]: row for name, row in result["files"].items() if name.startswith("library/")}
        self.assertGreater(len(articles), 0)
        self.assertEqual(articles, {sid: originals[sid] for sid in articles})
        self.assertEqual(result["summary"]["gemini_calls"], 0)
        self.assertEqual(json.dumps(self.seed, sort_keys=True), original)

    def test_live_outputs_use_disposable_state_and_original_priority_broad_limits(self):
        import importlib.util
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); g = root / 'assets/globe'; g.mkdir(parents=True)
            for name in ('tools/push-news-to-worker.py', 'tools/push-connections-to-worker.py'):
                target = root / name; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes((ROOT / name).read_bytes())
            for name, data in self.seed['files'].items():
                target = g / name; target.parent.mkdir(parents=True, exist_ok=True); target.write_text(json.dumps(data), encoding='utf-8')
            (g / 'connections.json').write_bytes((ROOT / 'assets/globe/connections.json').read_bytes())
            original = json.loads((g / 'news-live.json').read_text(encoding='utf-8'))
            spec = importlib.util.spec_from_file_location('original_push_fixture', ROOT / 'tools/push-news-to-worker.py')
            helper = importlib.util.module_from_spec(spec); spec.loader.exec_module(helper)
            for tier, limit in (('priority', 40), ('broad', 80)):
                out = trial.live_outputs(root, tier)
                self.assertEqual(out['news'], helper.payload(root=root, limit=limit))
                spec2 = importlib.util.spec_from_file_location('original_connections_fixture', root / 'tools/push-connections-to-worker.py')
                connections = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(connections)
                self.assertEqual(out['connections'], connections.payload(g / 'connections.json'))
                self.assertLessEqual(len(out['news']['stories']), limit)
                self.assertEqual(out.get('library', {}).get('days', {}), helper.library_days(root))
            self.assertEqual(json.loads((g / 'news-live.json').read_text(encoding='utf-8')), original)

    def test_resume_exports_original_saved_bytes_without_producer_or_provider(self):
        import http.client
        import threading
        seed = self.seed["files"]
        stories = seed["news-live.json"]["stories"][:12]
        files = {**seed, **{f"library/{s['id']}.json": s for s in stories}}
        connections = json.loads((ROOT / "assets/globe/connections.json").read_bytes())
        count = len(json.loads((ROOT / "assets/globe/projects.json").read_bytes())["projects"])
        with trial.HTTPServer(("127.0.0.1", 0), trial.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                for tier in ("priority", "broad"):
                    summary = {"trial": True, "tier": tier, "library_articles": len(stories),
                               "finished_at": seed["news-status.json"]["ran_at"]}
                    result = {"files": files, "summary": summary, "connections": connections, "project_count": count}
                    original = trial.live_outputs(ROOT, tier)
                    with patch.object(trial, "run", side_effect=AssertionError), patch.object(trial.subprocess, "run", side_effect=AssertionError):
                        client.request("POST", "/run?job=resume&tier=" + tier, trial.encode_bundle(result), {"X-Live-Export": "1"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.getheader("X-Trial-Summary")), summary)
                        response.read()
                        for kind, value in original.items():
                            client.request("GET", "/output?kind=" + kind)
                            response = client.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertEqual(response.read(), json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
                        client.request("GET", "/library?cursor=10")
                        self.assertEqual(json.load(client.getresponse())["articles"], sorted(stories, key=lambda x: x["id"])[10:])
            finally:
                client.close()
                server.shutdown()
                thread.join(timeout=5)

    def test_container_live_exports_are_fixed_paths_and_do_not_return_arbitrary_state(self):
        import http.client, threading
        server = trial.HTTPServer(('127.0.0.1', 0), trial.Handler)
        body = json.dumps(self.seed['files']['news-live.json']).encode()
        server.live_outputs = {'news': body}
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        try:
            for path, status in (('/output?kind=news', 200), ('/output?kind=library', 404),
                                 ('/output?kind=../state', 400), ('/output?kind=news&kind=calendar', 400),
                                 ('/output?kind=news&path=private', 400)):
                client.request('GET', path); response = client.getresponse()
                self.assertEqual(response.status, status)
                saved = response.read()
                if status == 200: self.assertEqual(saved, body)
            client.request('POST', '/run?job=news', body=b'{}')
            response = client.getresponse(); self.assertEqual(response.status, 422); response.read()
            client.request('GET', '/output?kind=news')
            response = client.getresponse(); self.assertEqual(response.status, 404); response.read()
        finally:
            client.close(); server.shutdown(); server.server_close(); thread.join(timeout=5)

    def test_seed_preserves_real_data_and_excludes_historical_library(self):
        self.assertEqual(self.seed["files"]["news-live.json"], json.loads((ROOT / "assets/globe/news-live.json").read_text(encoding="utf-8")))
        self.assertFalse(any(n.startswith("library/") for n in self.seed["files"]))
        self.assertLess(len(json.dumps(self.seed).encode()), trial.LIMIT)

    def test_rejects_paths_and_missing_state(self):
        for name in ("../config.local.json", "/tmp/a.json", "events/../../key.json", "library/x/../a.json", "photos/x.jpg", "connections.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                trial.validate({"files": {**self.seed["files"], name: {}}})
        with self.assertRaises(ValueError):
            trial.validate({"files": {}})

    def test_compressed_bundle_preserves_all_saved_data(self):
        encoded = trial.encode_bundle(self.seed)
        self.assertTrue(encoded.startswith(b"\x1f\x8b"))
        self.assertEqual(trial.decode_bundle(encoded), self.seed)
        self.assertEqual(trial.decode_bundle(json.dumps(self.seed).encode()), self.seed)

    def test_bundle_larger_than_old_raw_limit_roundtrips(self):
        value = {**self.seed, "transport_test_padding": "x" * (32 * 1024 * 1024)}
        encoded = trial.encode_bundle(value)
        self.assertLess(len(encoded), trial.LIMIT)
        decoded = trial.decode_bundle(encoded)
        self.assertEqual(decoded["files"], self.seed["files"])
        self.assertEqual(len(decoded["transport_test_padding"]), 32 * 1024 * 1024)

    def test_compression_limits_and_corruption_fail_closed(self):
        import gzip
        with patch.object(trial, "EXPANDED_LIMIT", 128):
            with self.assertRaisesRegex(ValueError, "Expanded"):
                trial.decode_bundle(gzip.compress(b" " * 1024))
            with self.assertRaisesRegex(ValueError, "Expanded"):
                trial.encode_bundle(self.seed)
        with patch.object(trial, "LIMIT", 4):
            with self.assertRaisesRegex(ValueError, "transfer"):
                trial.decode_bundle(b"12345")
            with self.assertRaisesRegex(ValueError, "Compressed"):
                trial.encode_bundle(self.seed)
        with self.assertRaises((EOFError, OSError)):
            trial.decode_bundle(b"\x1f\x8bcorrupt")

    def saved_clock(self, age):
        # Move only the test clock. Preserve every timestamp in the saved fixture.
        tiers = self.seed["files"]["news-status.json"]["tiers"]
        newest = max(datetime.fromisoformat(t["last_success"].replace("Z", "+00:00")) for t in tiers.values())
        return newest + age

    def fresh_clock(self):
        clock = patch.object(trial, "datetime", wraps=datetime)
        clock.start().now.return_value = self.saved_clock(timedelta(hours=1))
        self.addCleanup(clock.stop)

    def test_freshness_uses_newest_success_across_both_tiers_at_exact_boundary(self):
        status = self.seed["files"]["news-status.json"]
        for tiers in (status["tiers"], dict(reversed(list(status["tiers"].items())))):
            trial.check_news_age({"tiers": tiers}, self.saved_clock(timedelta(hours=12)))
            with self.assertRaisesRegex(trial.StaleState, "^stale_state$"):
                trial.check_news_age({"tiers": tiers}, self.saved_clock(timedelta(hours=12, microseconds=1)))
        for tier, entry in status["tiers"].items():
            success = datetime.fromisoformat(entry["last_success"].replace("Z", "+00:00"))
            trial.check_news_age({"tiers": {tier: entry}}, success)
            with self.assertRaises(trial.StaleState):
                trial.check_news_age({"tiers": {tier: entry}}, success - timedelta(seconds=1), allow_stale=True)

    def test_missing_or_unusable_success_cannot_be_overridden(self):
        stamp = self.seed["files"]["news-status.json"]["ran_at"]
        for value in (None, {}, {"ran_at": stamp}, {"tiers": {"priority": {"last_run": stamp}}},
                      {"tiers": {"priority": {"last_success": "bad"}}},
                      {"tiers": {"broad": {"last_success": stamp[:19]}}}):
            with self.subTest(value=value), self.assertRaisesRegex(trial.StaleState, "^stale_state$"):
                trial.check_news_age(value, datetime.now(timezone.utc), allow_stale=True)

    def test_stale_state_stops_before_producer_and_only_explicit_override_reaches_it(self):
        before = json.dumps(self.seed, sort_keys=True)
        for tier in ("priority", "broad"):
            with patch.object(trial, "datetime", wraps=datetime) as clock, patch.object(trial.subprocess, "run") as call:
                clock.now.return_value = self.saved_clock(timedelta(hours=13))
                with self.assertRaisesRegex(trial.StaleState, "^stale_state$"):
                    trial.run(self.seed, tier=tier, azure_enabled=True)
                call.assert_not_called()
                with self.assertRaisesRegex(ValueError, "fresh success"):
                    trial.run(self.seed, tier=tier, allow_stale=True)
                self.assertEqual(call.call_count, 1)
        self.assertEqual(json.dumps(self.seed, sort_keys=True), before)

    def test_container_stale_diagnostic_is_fixed_for_an_old_or_missing_status(self):
        import http.client
        import threading
        with trial.HTTPServer(("127.0.0.1", 0), trial.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                with patch.object(trial, "datetime", wraps=datetime) as clock, patch.object(trial.subprocess, "run") as call:
                    clock.now.return_value = self.saved_clock(timedelta(days=1))
                    for missing in (False, True):
                        files = dict(self.seed["files"])
                        if missing:
                            del files["news-status.json"]
                        client.request("POST", "/run?job=news&tier=broad", trial.encode_bundle({"files": files}))
                        response = client.getresponse()
                        self.assertEqual(response.status, 422)
                        self.assertEqual(json.load(response), {"error": "stale_state"})
                        self.assertFalse(server.library or server.live_outputs)
                    call.assert_not_called()
            finally:
                client.close()
                server.shutdown()
                thread.join(timeout=5)

    def test_container_releases_saved_files_only_after_writing_them(self):
        self.fresh_clock()
        state, written = {"files": dict(self.seed["files"])}, {}

        def producer(args, **kwargs):
            self.assertEqual(state["files"], {})
            root = kwargs["cwd"] / "assets/globe"
            written.update({name: json.loads((root / name).read_text(encoding="utf-8")) for name in self.seed["files"]})

        with patch.object(trial.subprocess, "run", side_effect=producer):
            with self.assertRaisesRegex(ValueError, "fresh success"):
                trial.run(state, release=True)
        self.assertEqual(written, self.seed["files"])

    def test_stale_status_is_failure_even_when_producer_exits_zero(self):
        self.fresh_clock()
        original = json.dumps(self.seed, sort_keys=True)
        with patch.object(trial.subprocess, "run") as call:
            with self.assertRaisesRegex(ValueError, "fresh success"):
                trial.run(self.seed)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(json.dumps(self.seed, sort_keys=True), original)
        args, kwargs = call.call_args
        self.assertTrue(args[0][-1].endswith("update_globe_news.py"))
        self.assertNotIn("NEWS_INGEST_TOKEN", kwargs["env"])
        self.assertNotIn("LIVE_INGEST_TOKEN", kwargs["env"])
        self.assertNotIn("WORKER_URL", kwargs["env"])
        self.assertEqual(kwargs["env"]["PIXABAY_KEY"], "")
        self.assertEqual(kwargs["env"]["GEMINI_API_KEY"], "trial-proxy")
        self.assertFalse(Path(kwargs["cwd"]).exists())

    def test_azure_backup_is_opt_in_and_only_placeholder_credentials_reach_producer(self):
        self.fresh_clock()
        for enabled in (False, True):
            with patch.object(trial.subprocess, "run") as call:
                with self.assertRaisesRegex(ValueError, "fresh success"):
                    trial.run(self.seed, azure_enabled=enabled)
            env = call.call_args.kwargs["env"]
            if enabled:
                self.assertEqual(env["AZURE_OPENAI_ENDPOINT"], "https://azure-backup.invalid")
                self.assertEqual(env["AZURE_OPENAI_API_KEY"], "trial-proxy")
            else:
                self.assertNotIn("AZURE_OPENAI_API_KEY", env)
                self.assertNotIn("AZURE_OPENAI_ENDPOINT", env)

    def test_broad_tier_uses_only_the_fixed_generator_and_broad_status(self):
        self.fresh_clock()
        with patch.object(trial.subprocess, "run") as call:
            with self.assertRaisesRegex(ValueError, "fresh success"):
                trial.run(self.seed, tier="broad")
        self.assertEqual(call.call_args.kwargs["env"]["NEWS_TIER"], "broad")
        with patch.object(trial.subprocess, "run") as call:
            with self.assertRaisesRegex(ValueError, "Unknown news tier"):
                trial.run(self.seed, tier="../../other")
            call.assert_not_called()

    def test_allowlist_covers_all_declared_producer_feed_hosts(self):
        import ast, re
        from urllib.parse import urlsplit
        tree = ast.parse((ROOT / "update_globe_news.py").read_text(encoding="utf-8"))
        values = {}
        def value(node):
            return values[node.id] if isinstance(node, ast.Name) else ast.literal_eval(node)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        try:
                            values[target.id] = value(node.value)
                        except (ValueError, TypeError, KeyError):
                            pass
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
                try:
                    values[node.target.id] += value(node.value)
                except (ValueError, TypeError, KeyError):
                    pass
        expected = {urlsplit(row[0]).hostname for name in ("FEEDS", "NEWS_FEEDS", "REGION_FEEDS") for row in values[name]}
        policy = (ROOT / "workers/news-trial/policy.mjs").read_text(encoding="utf-8")
        allowed = set(json.loads(re.search(r"SOURCE_HOSTS = new Set\((\[.*?\])\)", policy, re.S).group(1)))
        self.assertFalse(expected - allowed, "Producer feed domains missing from the trial proxy")
        self.assertIn("api.gdeltproject.org", allowed)
        self.assertNotIn("api.investedia.com", allowed)

    def test_offline_connections_on_real_seed(self):
        import subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in trial.SOURCES:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                trial.shutil.copyfile(ROOT / name, target)
            for name, value in self.seed["files"].items():
                target = root / "assets/globe" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(value), encoding="utf-8")
            subprocess.run([sys.executable, str(root / "tools/globe-news/connections.py")], cwd=root,
                           check=True, stdout=subprocess.DEVNULL, timeout=60)
            result = json.loads((root / "assets/globe/connections.json").read_text())
            self.assertEqual(result["schema"], "investedia.connections.v1")
            self.assertFalse(result["rules"]["sector_lines"])
            self.assertGreater(result["diag"]["articles"], 0)

if __name__ == "__main__":
    unittest.main()
