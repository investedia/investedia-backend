"""Offline tests for the World Bank programmes importer (tools/projects/worldbank_projects.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "projects"))
import worldbank_projects as wb  # noqa: E402


class WorldBank(unittest.TestCase):
    def test_sector_mapping(self):
        self.assertEqual(wb.kind("Renewable Energy Hydro"), "Renewable energy")
        self.assertEqual(wb.kind("Ports/Waterways"), "Ports & logistics")
        self.assertEqual(wb.kind("ICT Infrastructure"), "Digital infrastructure")
        self.assertIsNone(wb.kind("Primary Education"))
        self.assertIsNone(wb.kind("Health"))

    def test_amount(self):
        self.assertEqual(wb.amount("840,000,000"), 840e6)
        self.assertIsNone(wb.amount("0"))
        self.assertIsNone(wb.amount(None))


if __name__ == "__main__":
    unittest.main()
