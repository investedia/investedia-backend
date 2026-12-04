import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import backfill16_bis_policy as m  # noqa: E402


def test_pattern_hold_and_reversal():
    moves = [(date(2016, 1, 1), D("1"), D("1.25")), (date(2017, 1, 1), D("1.25"), D("1"))]
    assert m.pattern_for(moves, 1) == {"after_hold_days": 366, "reversal": True}
    assert m.pattern_for(moves, 0) == {}
    assert "reversed direction" in m.pattern_fact(m.pattern_for(moves, 1), moves, 1, "X")["text"]
