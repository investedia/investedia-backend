import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from historical_v3_audit import audit_record, percent_checks  # noqa: E402


def _ok(text):
    return all(lo is not None and lo - 0.051 <= s <= hi + 0.051 for s, lo, hi in percent_checks(text))


def test_percent_consistent_and_inconsistent():
    assert _ok("EIA data show that X's coal production was 9.4 million metric tons in 2025, "
               "down 37.7% from 15.1 million metric tons in 2024.")
    assert not _ok("EIA data show that X's coal production was 9.4 million metric tons in 2025, "
                   "down 47.7% from 15.1 million metric tons in 2024.")
    assert _ok("Debt rose from 69.3% of GDP in 2020 to 90.4% in 2021, an increase of 21.1 percentage points.")
    assert not _ok("Debt rose from 69.3% of GDP in 2020 to 90.4% in 2021, an increase of 25.1 percentage points.")


def test_zero_and_licence_flags():
    rec = {"facts": [{"text": "Exports were 0 thousand barrels per day in 2016, down 100.0% from 150 thousand "
                              "barrels per day in 2015."}]}
    art = {"writer": "claude", "review": {"machine_checks": "pass", "reasons": []}, "body": [], "headline": "",
           "rights": {"tier": "C", "basis": []}, "sources": [{"url": ""}]}
    reasons = audit_record(rec, art)
    assert any(r.startswith("zero:") for r in reasons)
    assert "licence:tier/basis" in reasons and "licence:source url" in reasons
