"""Replay attributable cached WDI observations without network calls."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
from urllib.parse import urlsplit

from tools.economic_series_v3 import PILOT, SERIES


def build(cache):
    allowed = {value[0]: value[1:] for value in SERIES.values() if value[0] != 'FP.CPI.TOTL.ZG'}
    records, versions = {}, []
    for metadata in sorted(cache.glob('*.json')):
        entry = json.loads(metadata.read_bytes())
        url = entry.get('url', '')
        parsed = urlsplit(url)
        if parsed.hostname != 'api.worldbank.org' or '/country/' not in parsed.path or '/indicator/' not in parsed.path:
            continue
        series = parsed.path.rsplit('/indicator/', 1)[-1]
        if series not in allowed:
            continue
        body = metadata.with_suffix('')
        if not body.is_file():
            continue
        raw = body.read_bytes()
        checksum = sha256(raw).hexdigest()
        if checksum != entry['sha256']:
            raise ValueError('Cached source checksum mismatch')
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) != 2 or not isinstance(data[1], list):
            continue
        versions.append({'url': url, 'sha256': checksum, 'retrieved_at': entry.get('retrieved_at')})
        for row in data[1]:
            if (row.get('indicator') or {}).get('id') != series:
                raise ValueError('Observation series identity mismatch')
            country = (row.get('country') or {}).get('id')
            year = row.get('date', '')
            if country not in PILOT or not year.isdigit() or not 2000 <= int(year) <= 2026:
                continue
            value = row.get('value')
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError('Invalid source observation')
            observation = {'country': country, 'series_id': series, 'period': year,
                           'value': row.get('value'), 'missing': row.get('value') is None,
                           'units': allowed[series][0], 'price_basis': allowed[series][1],
                           'source_url': url, 'source_sha256': checksum, 'retrieved_at': entry.get('retrieved_at'),
                           'published_at': None, 'revised_at': None, 'licensing_status': 'pending_series_review'}
            # Retain separate vintages for comparison instead of silently choosing one.
            records[json.dumps(observation, sort_keys=True)] = observation
    return {'schema': 'investedia.economic-history-candidates/v1', 'sources': versions,
            'observations': [records[key] for key in sorted(records)]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cache', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = build(args.cache)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result), encoding='utf-8')
    print(json.dumps({'sources': len(result['sources']), 'observations': len(result['observations']),
                      'countries': len({row['country'] for row in result['observations']}),
                      'earliest': min((row['period'] for row in result['observations']), default=None)}))
