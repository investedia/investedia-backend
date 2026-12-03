import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from historical_v3_energy import first_crossing, ordinal, parse_value, ranks, triggers, yoy  # noqa: E402


def test_parse_value_and_yoy():
    assert parse_value("--") is None and parse_value("ie") is None and parse_value(12) == 12.0
    assert round(yoy(120, 100), 3) == 0.2
    assert yoy(5, 0) is None and yoy(None, 3) is None


def test_ranks_ignore_world_and_zero():
    data = {"WORL": {2010: 999}, "USA": {2010: 50}, "SAU": {2010: 80}, "NOR": {2010: 0}}
    assert ranks(data, 2010) == {"SAU": 1, "USA": 2}


def test_first_crossing_only_once():
    series = {1999: 900, 2000: 1100, 2001: 950, 2002: 1200, 2003: 2100}
    assert first_crossing(series, 2000, (1000, 2000)) == 1000
    assert first_crossing(series, 2002, (1000, 2000)) is None
    assert first_crossing(series, 2003, (1000, 2000)) == 2000


def test_triggers_threshold_and_rank():
    small = {2009: 40, 2010: 60}
    assert triggers("oil-production", small, 2010, 30, 31) == []
    big = {2009: 500, 2010: 650}
    assert triggers("oil-production", big, 2010, 9, 12) == ["change", "top10-in"]
    assert "first" in triggers("oil-production", big, 2010, 1, 2)
    assert ordinal(1) == "1st" and ordinal(12) == "12th" and ordinal(23) == "23rd"
