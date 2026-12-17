"""The scheduler deploy workflow must be manual, main-only, confirmed, and must never leak the dispatch token."""
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_TEXT = (ROOT / ".github/workflows/scheduler-deploy.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
WRANGLER = (ROOT / "workers/scheduler/wrangler.toml").read_text()
INSTALLER = (ROOT / "workers/scheduler/install-windows.ps1").read_text()
# PyYAML reads the bare key `on:` as boolean True.
TRIGGERS = WORKFLOW.get("on", WORKFLOW.get(True))
JOB = WORKFLOW["jobs"]["deploy"]
STEPS = JOB["steps"]
RUN_SCRIPTS = [s["run"] for s in STEPS if "run" in s]


def step(name):
    return next(s for s in STEPS if s.get("name") == name)


class SchedulerDeployWorkflowTest(unittest.TestCase):
    def test_only_manual_dispatch(self):
        self.assertEqual(list(TRIGGERS), ["workflow_dispatch"])
        self.assertEqual(TRIGGERS["workflow_dispatch"]["inputs"]["mode"]["options"], ["observe", "live", "off"])
        self.assertEqual(TRIGGERS["workflow_dispatch"]["inputs"]["mode"]["default"], "observe")

    def test_least_privilege_and_single_run(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read"})
        self.assertFalse(WORKFLOW["concurrency"]["cancel-in-progress"])
        checkout = next(s for s in STEPS if str(s.get("uses", "")).startswith("actions/checkout"))
        self.assertFalse(checkout["with"]["persist-credentials"])

    def test_main_only(self):
        self.assertIn("github.ref == 'refs/heads/main'", JOB["if"])
        self.assertIn('"$REF" != "refs/heads/main"', step("Check confirmation, branch and secrets")["run"])

    def test_confirm_gate_runs_before_anything_is_deployed(self):
        check = STEPS.index(step("Check confirmation, branch and secrets"))
        first_deploy = next(i for i, s in enumerate(STEPS) if "wrangler-action" in str(s.get("uses", "")))
        self.assertEqual(check, 0)
        self.assertLess(check, first_deploy)
        script = step("Check confirmation, branch and secrets")["run"]
        self.assertIn('if [[ "$CONFIRM" != "$need" ]]', script)
        self.assertIn("exit 1", script)

    def test_live_needs_the_stronger_confirmation(self):
        script = step("Check confirmation, branch and secrets")["run"]
        self.assertRegex(script, r"live\)\s+enabled=true;\s+dispatch=true;\s+need=GO-LIVE-SCHEDULER")
        self.assertRegex(script, r"observe\)\s+enabled=true;\s+dispatch=false;\s+need=DEPLOY-SCHEDULER")
        self.assertRegex(script, r"off\)\s+enabled=false;\s+dispatch=false;\s+need=DEPLOY-SCHEDULER")
        # DISPATCH_ENABLED can only become true through the plan step.
        self.assertEqual(len(re.findall(r"dispatch=true", WORKFLOW_TEXT)), 1)

    def test_dispatch_token_required_for_observe_and_live(self):
        script = step("Check confirmation, branch and secrets")["run"]
        self.assertIn('"$MODE" != "off" && "$HAS_DISPATCH_TOKEN" != "true"', script)
        self.assertIn("SCHEDULER_DISPATCH_TOKEN is missing", script)

    def test_secrets_never_inside_run_scripts_or_echoed(self):
        for script in RUN_SCRIPTS:
            self.assertNotIn("secrets.", script)
            self.assertNotRegex(script, r"echo[^\n]*\$\{?V_")
            self.assertNotRegex(script, r"echo[^\n]*\$\{?STATUS_TOKEN")
            self.assertNotIn("set -x", script)
        store = step("Store Worker secrets")
        self.assertEqual(store["env"]["V_GITHUB_DISPATCH_TOKEN"], "${{ secrets.SCHEDULER_DISPATCH_TOKEN }}")
        self.assertIn('printf \'%s\' "${!var}" | npx --yes wrangler@4.159.0 secret put "$name"', store["run"])
        self.assertEqual(WORKFLOW_TEXT.count("secrets.SCHEDULER_DISPATCH_TOKEN }}"), 1)

    def test_optional_secrets_map_to_worker_names(self):
        env = step("Store Worker secrets")["env"]
        self.assertEqual(env["V_BREVO_API_KEY"], "${{ secrets.SCHEDULER_BREVO_API_KEY }}")
        self.assertEqual(env["V_BREVO_SENDER_EMAIL"], "${{ secrets.SCHEDULER_BREVO_SENDER }}")
        self.assertEqual(env["V_ALERT_EMAIL_TO"], "${{ secrets.SCHEDULER_ALERT_EMAIL }}")
        self.assertEqual(env["V_STATUS_TOKEN"], "${{ secrets.SCHEDULER_STATUS_TOKEN }}")
        self.assertIn('if [[ -z "${!var:-}" ]]', step("Store Worker secrets")["run"])

    def test_first_deploy_is_switched_off_and_versions_pinned(self):
        off = step("Deploy switched off")
        self.assertEqual(off["with"]["command"], "deploy --var SCHEDULER_ENABLED:false --var DISPATCH_ENABLED:false")
        self.assertLess(STEPS.index(off), STEPS.index(step("Store Worker secrets")))
        self.assertLess(STEPS.index(step("Store Worker secrets")), STEPS.index(step("Deploy in selected mode")))
        for s in STEPS:
            if "wrangler-action" in str(s.get("uses", "")):
                self.assertEqual(s["with"]["wranglerVersion"], "4.159.0")
                self.assertEqual(s["with"]["workingDirectory"], "workers/scheduler")

    def test_never_switches_github_timers_off(self):
        for name in ("CLOUDFLARE_PRIORITY_NEWS_ENABLED", "CLOUDFLARE_BROAD_NEWS_ENABLED"):
            self.assertNotIn(f"{name}=", WORKFLOW_TEXT)
            self.assertNotIn(f"variable set {name}", WORKFLOW_TEXT)
        self.assertNotIn("gh variable", WORKFLOW_TEXT)

    def test_status_readback_prints_selected_fields_only(self):
        script = step("Read /status")["run"]
        self.assertIn("curl -fsS --max-time 20 -H @-", script)
        self.assertNotRegex(script, r"echo[^\n]*\$body")
        self.assertIn("jq '{lastTick", script)

    def test_committed_wrangler_defaults_stay_off(self):
        self.assertRegex(WRANGLER, r'(?m)^SCHEDULER_ENABLED = "false"$')
        self.assertRegex(WRANGLER, r'(?m)^DISPATCH_ENABLED = "false"$')
        self.assertIn('new_sqlite_classes = ["SchedulerState"]', WRANGLER)

    def test_windows_installer_deploys_observe_only_and_prompts_for_secrets(self):
        self.assertIn("wrangler@4.159.0", INSTALLER)
        self.assertIn("Run-Wrangler @('deploy', '--var', 'SCHEDULER_ENABLED:true', '--var', 'DISPATCH_ENABLED:false')", INSTALLER)
        self.assertIn("Run-Wrangler @('deploy', '--var', 'SCHEDULER_ENABLED:false', '--var', 'DISPATCH_ENABLED:false')", INSTALLER)
        self.assertNotIn("Run-Wrangler @('deploy', '--var', 'SCHEDULER_ENABLED:true', '--var', 'DISPATCH_ENABLED:true'", INSTALLER)
        self.assertEqual(INSTALLER.count("DISPATCH_ENABLED:true"), 1)  # only in the printed go-live hint
        self.assertIn("Put-Secret 'GITHUB_DISPATCH_TOKEN'", INSTALLER)
        self.assertIn("$plain.Trim() | & npx --yes $Wrangler secret put $Name", INSTALLER)
        self.assertIn("Read-Host -AsSecureString", INSTALLER)
        self.assertNotRegex(INSTALLER, r"Write-Host[^\n]*\$plain")
        self.assertNotIn("CLOUDFLARE_PRIORITY_NEWS_ENABLED", INSTALLER)


if __name__ == "__main__":
    unittest.main()
