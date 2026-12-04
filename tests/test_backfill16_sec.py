import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import backfill16_sec as S  # noqa: E402


def test_money_and_format():
    assert S.money("1.5", "billion") == 1.5e9
    assert S.money("250", "million") == 250e6
    assert S.fmt_usd(2.0e9) == "$2 billion"
    assert S.fmt_usd(636e6) == "$636 million"


def test_country_from_address():
    table = S.countries()
    assert S.iso_from_address({"stateOrCountry": "CA", "stateOrCountryDescription": "CA"}, table) == "US"
    assert S.iso_from_address({"stateOrCountry": "F4", "stateOrCountryDescription": "CHINA"}, table) == "CN"
    assert S.iso_from_address({"stateOrCountry": "A6", "stateOrCountryDescription": "ONTARIO, CANADA"}, table) == "CA"


def test_acquisition_regex():
    text = "Item 2.01 Completion of Acquisition. On May 1, 2020, the Company completed the acquisition of Foo Bar Inc. for $1.2 billion in cash."
    m = S.ACQ.search(S.item_section(text, "2.01"))
    assert m and m.group(1) == "acquisition" and "Foo Bar Inc" in m.group(2)


def test_norm_name():
    assert S.norm_name("The Boeing Company") == "boeing"
