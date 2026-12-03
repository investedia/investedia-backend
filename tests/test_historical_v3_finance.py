import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from historical_v3_finance import (cap_kind, credit_boom, crisis_onset, debt_jump, equity_kind, ids_rows,  # noqa: E402
                                   money, npl_surge, real_rate_kind, service_burden)


def test_market_thresholds():
    assert equity_kind(50) == "rally" and equity_kind(-30) == "slump" and equity_kind(20) is None
    assert equity_kind(None) is None
    assert cap_kind(60, 30) == "up" and cap_kind(10, 40) == "down" and cap_kind(15, 5) is None


def test_bank_and_rate_thresholds():
    assert npl_surge(12, 8.5) and not npl_surge(9, 5) and not npl_surge(14, 12)
    assert crisis_onset(1, 0) and not crisis_onset(1, 1) and not crisis_onset(1, None)
    assert credit_boom(55, 44) and not credit_boom(50, 45)
    assert real_rate_kind(20) == "high" and real_rate_kind(-12) == "negative" and real_rate_kind(5) is None


def test_debt_rules_money_and_ids_parse():
    assert debt_jump(10e9, 8e9) and not debt_jump(2.5e9, 1.9e9) and not debt_jump(10e9, 9e9)
    assert service_burden(31, 25) and not service_burden(35, 32) and not service_burden(30, None) and not service_burden(114, 0.4)
    assert money(2.345e9) == "US$2.3 billion" and money(-6.4e8) == "US$640 million"
    payload = {"source": {"data": [
        {"variable": [{"concept": "Country", "id": "PAK"}, {"concept": "Time", "id": "YR2017"}], "value": 5.0},
        {"variable": [{"concept": "Country", "id": "LIC"}, {"concept": "Time", "id": "YR2017"}], "value": 1.0}]}}
    assert ids_rows(payload, {"PAK": "PK"}) == [{"country": {"id": "PK"}, "date": "2017", "value": 5.0}]
