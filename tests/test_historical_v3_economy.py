import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import historical_v3_economy as eco  # noqa: E402
from historical_v3_economy import (cap_events, covered, first_crossing, first_decline, has_zero, pct,  # noqa: E402
                                   typical_move, unusual)


def test_significance_is_relative_to_own_history():
    calm = {y: 2.0 + (0.5 if y % 2 else 0) for y in range(1990, 2010)}
    assert typical_move(calm) == 0.5
    assert typical_move({2000: 1.0, 2001: 2.0}) is None  # too short to judge
    assert unusual(6, 0.5, 5) and not unusual(4, 0.5, 5)
    assert not unusual(6, 3.0, 5)  # volatile country: 6 points is normal


def test_pct_guards_zero_base():
    assert round(pct(150, 100), 6) == 50
    assert pct(5, 0.04) is None and pct(5, 0) is None and pct(None, 3) is None


def test_crossings_and_decline():
    s = {2000: 2.3, 2001: 2.15, 2002: 2.0}
    assert first_crossing(s, 2002, (2.1,), below=True) == 2.1
    assert first_crossing({2000: 49.97, 2001: 50.5}, 2001, (50,)) is None  # previous year prints 50.0
    assert first_crossing({2000: 48.0, 2001: 50.5}, 2001, (50,)) == 50
    pop = {y: 100 + y - 2000 for y in range(2000, 2007)}
    pop[2007] = 105
    assert first_decline(pop, 2007) and not first_decline(pop, 2006)


def test_cap_and_coverage_and_zero_text():
    ev = [{"year": y, "score": s} for y, s in ((2001, 1), (2002, 5), (2003, 3), (2004, 4))]
    assert [e["year"] for e in cap_events(ev, 2)] == [2002, 2004]
    assert covered("fdi-swing", "NG", 2010, {"wdi-fdi-NG-2010"})
    assert not covered("demographic-milestone", "NG", 2010, {"wdi-fdi-NG-2010"})
    assert has_zero("rose 0.0% in 2010") and has_zero("from US$0 million") and not has_zero("rose 10.0%")


def test_licence_check_excludes_restricted_publishers(monkeypatch):
    meta = ('{"source":[{"concept":[{"variable":[{"metatype":[{"id":"License_Type","value":"CC BY-4.0"},'
            '{"id":"Source","value":"%s"}]}]}]}]}')
    ind = '[{}, [{"sourceOrganization": ""}]]'
    for org, ok in (("World Bank national accounts data", True), ("UN Tourism yearbook", False),
                    ("International Energy Agency (IEA)", False)):
        monkeypatch.setattr(eco, "fetch", lambda url, org=org: ((meta % org) if "metadata" in url else ind, "x", "d"))
        assert eco.check_licence("X.Y") is ok
