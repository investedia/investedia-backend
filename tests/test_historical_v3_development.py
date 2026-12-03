import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from historical_v3_development import ca_kind, first_crossing, import_kind, pct_change, reverses, swing  # noqa: E402


def test_balance_and_trade_rules():
    assert ca_kind(-3, 4) == "worsen" and ca_kind(2.5, -1) == "to-surplus" and ca_kind(-1.5, 1) is None
    assert ca_kind(None, 3) is None
    assert swing(-6, -1, 4) == "down" and swing(-2, -1, 4) is None
    assert import_kind(-20) == "fall" and import_kind(35) == "surge" and import_kind(10) is None


def test_first_crossing_needs_prior_observation():
    s = {2005: 20.0, 2006: 26.0, 2007: 52.0, 2008: 30.0}
    assert first_crossing(s, 2006, (25, 50, 75)) == 25
    assert first_crossing(s, 2007, (25, 50, 75)) == 50
    assert first_crossing(s, 2008, (25, 50, 75)) is None
    assert first_crossing({2010: 60.0}, 2010, (50,)) is None


def test_pct_change_guards_and_reversal():
    assert round(pct_change(150, 100), 6) == 50
    assert pct_change(5, 0) is None and pct_change(100, 5) is None  # 1,900% skipped
    assert pct_change(3e6, 2e4, lambda v: f"{v / 1e6:.1f} million") is None
    assert reverses(10, 2, 4, 5) and not reverses(10, 2, 9, 5)
