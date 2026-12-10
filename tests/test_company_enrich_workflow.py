"""The company enrichment workflow must never spend Azure money without an explicit, ledger-reserved start."""
from pathlib import Path
import re
import unittest

WORKFLOW = (Path(__file__).resolve().parents[1] / ".github/workflows/company-enrich.yml").read_text()


class CompanyEnrichWorkflowTest(unittest.TestCase):
    def test_only_manual_dispatch_can_start_it(self):
        triggers = WORKFLOW.split("permissions:")[0]
        self.assertIn("workflow_dispatch:", triggers)
        for forbidden in ("push:", "pull_request", "schedule:", "workflow_run", "repository_dispatch"):
            self.assertNotIn(forbidden, triggers)

    def test_requires_confirmation_and_main(self):
        self.assertIn("inputs.confirm == 'ENRICH' && github.ref == 'refs/heads/main'", WORKFLOW)

    def test_ledger_reservation_precedes_azure_secrets(self):
        reserve = WORKFLOW.index("/reserve")
        first_azure_secret = WORKFLOW.index("secrets.AZURE_OPENAI")
        self.assertLess(reserve, first_azure_secret)
        self.assertEqual(len(re.findall(r"secrets\.AZURE_OPENAI_API_KEY", WORKFLOW)), 1)
        self.assertIn('[[ "$status" != 201 ]]', WORKFLOW)
        self.assertIn("exit 1", WORKFLOW[reserve:first_azure_secret])

    def test_spending_cap_has_no_silent_default_above_one_dollar(self):
        self.assertRegex(WORKFLOW, r"max_usd:\n\s+description:[^\n]*\n\s+required: true\n\s+default: '1'")


if __name__ == "__main__":
    unittest.main()
