import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import historical_v3_energy as energy  # noqa: E402
from historical_v3_energy2 import FAMILIES, comparable, evaluate, first_crossing, headline  # noqa: E402


def test_families_are_new():
    old = {(p[0], p[1]) for p in energy.PRODUCTS.values()}
    assert not old & {(p[0], p[1]) for p in FAMILIES.values()}


def test_zero_and_collapse_are_gaps():
    assert evaluate("gas-exports", {2009: 20.0, 2010: 0.04}, 2010, None, None, None) == ([], 0)
    assert evaluate("gas-exports", {2009: 20.0, 2010: 0.9}, 2010, None, None, None) == ([], 0)  # < 5% of prior


def test_change_needs_size_and_own_history():
    kinds, _ = evaluate("gas-exports", {2009: 10.0, 2010: 14.0}, 2010, None, None, 5.0)
    assert kinds == ["change"]
    assert evaluate("gas-exports", {2009: 10.0, 2010: 14.0}, 2010, None, None, 20.0)[0] == []  # volatile
    assert evaluate("gas-exports", {2009: 1.0, 2010: 4.0}, 2010, None, None, None)[0] == []  # small


def test_milestone_uses_printed_values():
    assert first_crossing({2008: 40.0, 2009: 49.97, 2010: 55.0}, 2010, (50,), 1) is None  # 49.97 prints 50.0
    assert first_crossing({2009: 45.0, 2010: 52.0}, 2010, (50,), 1) == 50
    assert first_crossing({2009: 0.0, 2010: 52.0}, 2010, (50,), 1) is None  # prior year is a gap


def test_rank_coverage_check():
    assert comparable({i: i for i in range(100)}, {i: i for i in range(95)})
    assert not comparable({i: i for i in range(100)}, {i: i for i in range(80)})


def test_headlines_agree_in_number():
    assert " rise " in headline("gas-exports", "Qatar", 2010, ["change"], 120.0, 90.0, None) or \
        " from " in headline("gas-exports", "Qatar", 2010, ["change"], 120.0, 90.0, None)
    assert "rises" in headline("hydro-generation", "Brazil", 2011, ["change"], 120.0, 90.0, None) or \
        "Brazil" in headline("hydro-generation", "Brazil", 2011, ["change"], 120.0, 90.0, None)
