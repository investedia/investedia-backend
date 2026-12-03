"""World Bank WDI annual context for historical evidence records (CC BY 4.0)."""
from __future__ import annotations

import json

from historical_v3_common import fetch, possessive, source

INDICATORS = {
    "FP.CPI.TOTL.ZG": "consumer-price inflation",
    "NY.GDP.MKTP.KD.ZG": "real GDP growth",
    "PA.NUS.FCRF": "official exchange rate (local currency per US dollar, period average)",
    "SL.UEM.TOTL.ZS": "unemployment rate (ILO modelled estimate, % of labour force)",
}
ATTRIBUTION = "The World Bank: World Development Indicators (CC BY 4.0)"


def _url(indicator):
    return (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
            f"?format=json&date=1998:2025&per_page=20000")


class WDI:
    """Lazily loads the three bulk indicator files once per process."""

    def __init__(self):
        self.values, self.meta = {}, {}
        for indicator in INDICATORS:
            text, sha, retrieved = fetch(_url(indicator))
            payload = json.loads(text)
            self.meta[indicator] = (sha, retrieved)
            for row in payload[1]:
                if row["value"] is not None and row["country"]["id"]:
                    self.values[(indicator, row["country"]["id"], int(row["date"]))] = float(row["value"])

    def get(self, indicator, iso2, year):
        return self.values.get((indicator, iso2, year))

    def source(self, sid, indicator, iso2):
        sha, retrieved = self.meta[indicator]
        return source(sid, f"World Bank, World Development Indicators ({indicator})",
                      f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
                      "A", "CC BY 4.0", ATTRIBUTION, sha, retrieved,
                      api=_url(indicator))

    def growth_fact(self, fid, sid, iso2, country_name, year):
        """Context fact with real GDP growth only (national accounts; no IMF-originated inflation series)."""
        gdp = self.get("NY.GDP.MKTP.KD.ZG", iso2, year)
        if gdp is None:
            return None
        return {"id": fid, "kind": "context", "source": sid,
                "text": f"World Bank data put {possessive(country_name)} real GDP growth at {gdp:.1f}% in {year}."}

    def macro_fact(self, fid, sid, iso2, country_name, year):
        """One context fact with that year's inflation and growth, if both exist."""
        cpi = self.get("FP.CPI.TOTL.ZG", iso2, year)
        gdp = self.get("NY.GDP.MKTP.KD.ZG", iso2, year)
        if cpi is None or gdp is None:
            return None
        return {"id": fid, "kind": "context", "source": sid,
                "text": (f"World Bank data put {possessive(country_name)} consumer-price inflation at "
                         f"{cpi:.1f}% in {year} and real GDP growth at {gdp:.1f}%.")}
