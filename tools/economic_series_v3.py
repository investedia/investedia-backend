"""Normalize the existing WDI release snapshot into a country pilot contract."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

PILOT = 'US CA MX BR CL GB BE DE PL ZA NG KE MA IN ID JP KR AU EG CO'.split()
SERIES = {
    'gdp': ('NY.GDP.MKTP.CD', 'current USD', 'nominal'),
    'growth': ('NY.GDP.MKTP.KD.ZG', 'percent annual change', 'real'),
    'gdppc': ('NY.GDP.PCAP.CD', 'current USD per capita', 'nominal'),
    'infl': ('FP.CPI.TOTL.ZG', 'percent annual change', None),
    'unemp': ('SL.UEM.TOTL.ZS', 'percent of labor force', None),
    'pop': ('SP.POP.TOTL', 'persons', None),
}


SNAPSHOT_LABELS = dict(gdp='GDP (current US$)', growth='GDP growth (annual %)',
                       gdppc='GDP per person (current US$)', infl='Inflation, consumer prices (annual %)',
                       unemp='Unemployment (% of labour force, ILO estimate)', pop='Population')


def normalize(raw):
    source = json.loads(raw)
    result = []
    for country in PILOT:
        for key, (series, units, price_basis) in SERIES.items():
            if source['indicators'].get(key) not in (series, SNAPSHOT_LABELS[key]):
                raise ValueError('Unexpected source series: ' + key)
            # Match the existing historical publication hold on this WDI series.
            on_hold = series == 'FP.CPI.TOTL.ZG'
            values = None if on_hold else source['countries'].get(country, {}).get(key)
            rows = values if key == 'growth' else [values] if values else []
            seen = set()
            observations = []
            for year, value in sorted(rows or []):
                if year in seen:
                    raise ValueError('Duplicate country series period')
                seen.add(year)
                observations.append({'year': year, 'value': value, 'missing': value is None,
                                     'published_at': None, 'revised_at': None})
            result.append({'country': country, 'series_id': series, 'units': units, 'frequency': 'annual',
                           'currency': 'USD' if key in ('gdp', 'gdppc') else None, 'price_basis': price_basis,
                           'adjustment': None,
                           'value_status': 'modelled_estimate' if key == 'unemp' else 'source_published_status_unspecified',
                           'source_url': source['source_url'], 'source_license': source['license'],
                           'redistribution_review': 'licensing_hold' if on_hold else 'pending_series_check',
                           'observations': observations,
                           'missing_in_snapshot': not observations})
    return {'schema': 'investedia.country-series/v1', 'input_sha256': sha256(raw).hexdigest(),
            'snapshot_asof': source['asof'], 'series': result}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    print(json.dumps(normalize(args.snapshot.read_bytes())))
