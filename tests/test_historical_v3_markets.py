import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import historical_v3_economy as eco  # noqa: E402
import historical_v3_markets as mk  # noqa: E402


def test_gdp_milestone_printed_rule():
    assert mk.gdp_milestone({2000: 90e9, 2001: 101e9}, 2001) == 1e11
    assert mk.gdp_milestone({2000: 99.97e9, 2001: 120e9}, 2001) is None  # prior prints US$100.0 billion
    assert mk.gdp_milestone({1999: 105e9, 2000: 90e9, 2001: 110e9}, 2001) is None  # not the first time
    assert mk.gdp_milestone({2000: 0.9e12, 2001: 1.2e12}, 2001) == 1e12
    assert mk.usd(1.234e12) == "US$1.23 trillion" and mk.usd(512.34e9) == "US$512.3 billion"


def test_point_move_matches_printed_levels():
    assert mk.point_move(25.06, 19.94) == 5.2  # 25.1 - 19.9


def _wdi(values):
    class W:
        meta = {k: ("x", "d") for k in mk.EXTRA}

        def get(self, ind, iso2, y):
            return values.get((ind, y))

        def source(self, sid, ind, iso2):
            return {"id": sid, "name": ind, "url": "u", "rights_tier": "A", "licence": "CC BY 4.0",
                    "attribution": "WB", "sha256": "x", "retrieved_at": "d"}

        def growth_fact(self, fid, sid, iso2, name, year):
            return {"id": fid, "kind": "context", "source": sid, "text": "growth was 0.0%."}
    return W()


def test_investment_swing_and_macro_zero_omitted():
    vals = {(mk.GCF, y): 20.0 + (0.3 if y % 2 else 0) for y in range(1990, 2010)}
    vals[(mk.GCF, 2010)] = 30.0
    vals[(mk.GCF, 2008)] = 21.0
    vals.update({(mk.GNS, 2010): 18.0})
    info = {"iso2": "KE", "iso3": "KEN", "name": "Kenya"}
    rows = mk.build_country(_wdi(vals), info, 2010, 2010)
    assert [r["event_id"] for r in rows] == ["wdi-investment-swing-KE-2010"]
    texts = [f["text"] for f in rows[0]["facts"]]
    assert not any(re.search(r"(?<![\d.])0\.0%", t) for t in texts) and len(texts) == len(set(texts)) >= 3


def test_born_and_coverage():
    vals = {(mk.GCF, y): 20.0 for y in range(1990, 2011)}
    vals[(mk.GCF, 2010)] = 40.0
    vals[(mk.GNS, 2010)] = 10.0
    assert mk.build_country(_wdi(vals), {"iso2": "SS", "iso3": "SSD", "name": "South Sudan"}, 2010, 2010) == []


def test_licence_excludes_comtrade(monkeypatch):
    meta = ('{"source":[{"concept":[{"variable":[{"metatype":[{"id":"License_Type","value":"CC BY-4.0"},'
            '{"id":"Source","value":"%s"}]}]}]}]}')
    for org, ok in (("World Bank national accounts data", True), ("Comtrade database, United Nations", False),
                    ("World Trade Organization (WTO)", False)):
        monkeypatch.setattr(eco, "fetch", lambda url, org=org: ((meta % org) if "metadata" in url else
                                                                  '[{}, [{"sourceOrganization": ""}]]', "x", "d"))
        assert mk.check_licence("X.Y") is ok
