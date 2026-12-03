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


def test_new_products_need_material_size_in_current_year():
    # first solar output from a tiny base: 0.5 -> 3 BKWH is +500% but below the 5 BKWH size
    assert "change" not in triggers("solar-generation", {2014: 0.5, 2015: 3.0}, 2015, None, None)
    assert "change" not in triggers("solar-generation", {2014: 1.0, 2015: 6.0}, 2015, None, None)  # base < size/4
    assert triggers("solar-generation", {2014: 4.0, 2015: 6.0}, 2015, None, None) == ["change"]
    # a fall needs a material starting point
    assert triggers("wind-generation", {2014: 6.0, 2015: 4.0}, 2015, None, None) == ["change"]


def test_new_headlines_are_fact_led_and_agree():
    from historical_v3_energy import new_headline
    from historical_v3_generate import BANNED
    for kinds in (["change"], ["milestone"], ["first"], ["top10-in"], ["top10-out"]):
        for name in ("Iraq", "Chile", "Norway"):
            text = new_headline("crude-exports", name, 2010, kinds, 1200.0, 900.0, 1000, "thousand barrels per day", 0)
            assert "2010" in text and not text.startswith("2010") and not BANNED.search(text)
            assert " rises " not in text and " reaches " not in text


def test_existing_products_unchanged():
    from historical_v3_energy import PRODUCTS
    assert list(PRODUCTS)[:6] == ["oil-production", "gas-production", "gas-consumption", "coal-production",
                                  "coal-consumption", "electricity-generation"]
    assert PRODUCTS["co2-emissions"][:2] == ("4008-8", "MMTCD") and PRODUCTS["solar-generation"][:2] == ("116-12", "BKWH")
