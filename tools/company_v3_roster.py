"""Choose a reproducible 50-company pilot from a published registry bundle."""
import argparse
from collections import Counter
from pathlib import Path
import json
import re
from hashlib import sha256


def roster(directory, size=50, core_registry=None):
    if not 1 <= size <= 500:
        raise ValueError('Pilot size must be between 1 and 500')
    candidates = []
    digest = sha256()
    for path in sorted((directory / 'b').glob('*.json')):
        raw = path.read_bytes()
        digest.update(path.name.encode() + b'\0' + sha256(raw).digest())
        for row in json.loads(raw).values():
            cik = (row.get('ids') or {}).get('cik') or ''
            if row.get('published') is not True or row.get('duplicate') or not re.fullmatch(r'\d{10}', cik):
                continue
            if not all(row.get(field) for field in ('id', 'iso2', 'sector', 'name')):
                continue
            candidates.append(dict(company_id=row['id'], name=row['name'], country=row['iso2'],
                                   sector=row['sector'], cik=cik, registry_shard=path.name,
                                   sec_status=(row.get('sec_status') or {}).get('code'),
                                   financial_readiness='official_source_check_required'))
    if core_registry is not None:
        raw = core_registry.read_bytes()
        digest.update(b'core-registry\0' + sha256(raw).digest())
        registry = json.loads(raw)
        for asset in registry['assets'].values():
            cik, entity = asset.get('cik', ''), registry['companies'].get(asset.get('company'))
            if (asset.get('class') != 'equity' or not asset.get('primary')
                    or (asset.get('verify') or {}).get('method') != 'sec-company-tickers'
                    or not re.fullmatch(r'\d{10}', cik) or not entity or entity.get('cik') != cik):
                continue
            candidates.append({'company_id': entity['id'], 'name': asset.get('official') or entity['name'],
                'country': asset.get('country') or 'Unknown', 'sector': asset.get('sector') or 'Unclassified',
                'source_industry': asset.get('industry'), 'cik': cik, 'registry_shard': 'data/registry.json',
                'sec_status': None, 'financial_readiness': 'official_source_check_required'})
    picks, country, sector, ciks = [], Counter(), Counter(), set()
    while candidates and len(picks) < size:
        row = min(candidates, key=lambda x: (x['sec_status'] != 'sec_reporting',
                                            country[x['country']], sector[x['sector']], x['company_id']))
        candidates.remove(row)
        if row['cik'] in ciks:
            continue
        picks.append(row)
        country[row['country']] += 1
        sector[row['sector']] += 1
        ciks.add(row['cik'])
    return {'schema': 'investedia.company-pilot-roster/v1', 'registry_sha256': digest.hexdigest(),
            'companies': picks, 'by_country': dict(country),
            'by_sector': dict(sector)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--size', type=int, default=50)
    parser.add_argument('--core-registry', type=Path)
    args = parser.parse_args()
    result = roster(args.bundle, args.size, args.core_registry)
    if len(result['companies']) != args.size:
        parser.error('fewer than requested eligible companies')
    print(json.dumps(result))
