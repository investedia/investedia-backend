"""Choose a reproducible 50-company pilot from a published registry bundle."""
import argparse
from collections import Counter
from pathlib import Path
import json
import re


def roster(directory, size=50):
    candidates = []
    for path in sorted((directory / 'b').glob('*.json')):
        for row in json.loads(path.read_bytes()).values():
            cik = (row.get('ids') or {}).get('cik') or ''
            if row.get('published') is not True or row.get('duplicate') or not re.fullmatch(r'\d{10}', cik):
                continue
            if not all(row.get(field) for field in ('id', 'iso2', 'sector', 'name')):
                continue
            candidates.append(dict(company_id=row['id'], name=row['name'], country=row['iso2'],
                                   sector=row['sector'], cik=cik, registry_shard=path.name))
    picks, country, sector, ciks = [], Counter(), Counter(), set()
    while candidates and len(picks) < size:
        row = min(candidates, key=lambda x: (country[x['country']], sector[x['sector']], x['company_id']))
        candidates.remove(row)
        if row['cik'] in ciks:
            continue
        picks.append(row)
        country[row['country']] += 1
        sector[row['sector']] += 1
        ciks.add(row['cik'])
    return {'schema': 'investedia.company-pilot-roster/v1', 'companies': picks, 'by_country': dict(country),
            'by_sector': dict(sector)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    args = parser.parse_args()
    result = roster(args.bundle)
    if len(result['companies']) != 50:
        parser.error('fewer than 50 eligible companies')
    print(json.dumps(result))
