"""Extend an isolated WDI cache using a bounded list of already reviewed series."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import time
import urllib.request

from tools.economic_history_v3 import COUNTRIES, SERIES, licensing, load_cache

PREFIX = 'https://api.worldbank.org/v2/'
MAX_BYTES = 8_000_000


def fetch(url, destination):
    key = sha256(url.encode()).hexdigest()
    body, sidecar = destination / key, destination / (key + '.json')
    if body.exists() and sidecar.exists():
        return
    request = urllib.request.Request(url, headers={'User-Agent': 'Investedia-Economy-V3/1.0'})
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('WDI response exceeds local download budget')
    json.loads(raw)
    temporary = body.with_suffix('.tmp')
    temporary.write_bytes(raw)
    temporary.replace(body)
    sidecar.write_text(json.dumps({
        'url': url, 'sha256': sha256(raw).hexdigest(),
        'retrieved_at': datetime.now(timezone.utc).isoformat(),
    }), encoding='utf-8')
    time.sleep(.25)


def extend(source, destination, selected):
    if destination.resolve() == source.resolve():
        raise ValueError('An isolated destination cache is required')
    if not selected or len(selected) != len(set(selected)) or any(series not in SERIES for series in selected):
        raise ValueError('Select distinct supported series')
    load_cache(source)  # Verify the original snapshot before reusing it.
    destination.mkdir(parents=True, exist_ok=True)
    for metadata in sorted(source.glob('*.json')):
        original = metadata.with_suffix('')
        if original.is_file():
            for path in (original, metadata):
                if not (destination / path.name).exists():
                    shutil.copyfile(path, destination / path.name)
    report = []
    for series in selected:
        for url in (PREFIX + f'sources/2/series/{series}/metadata?format=json',
                    PREFIX + f'indicator/{series}?format=json'):
            fetch(url, destination)
        rights = licensing(series, load_cache(destination))
        if rights['status'] != 'series_metadata_checked':
            report.append({'series_id': series, 'status': 'licensing_hold', 'reason': rights['reason']})
            continue
        url = (PREFIX + 'country/' + ';'.join(COUNTRIES) + f'/indicator/{series}'
               '?source=2&format=json&date=2000:2025&per_page=2000&page=1')
        try:
            fetch(url, destination)
            payload = load_cache(destination)[url]['data']
            if int(payload[0]['pages']) != 1 or len(payload[1]) != int(payload[0]['total']):
                raise ValueError('Incomplete WDI response')
            report.append({'series_id': series, 'status': 'cached', 'rows': len(payload[1]), 'url': url})
        except Exception as error:
            report.append({'series_id': series, 'status': 'source_verification_required',
                           'error': type(error).__name__, 'reason': str(error)[:200]})
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_cache', type=Path)
    parser.add_argument('destination_cache', type=Path)
    parser.add_argument('--series', nargs='+', required=True)
    args = parser.parse_args()
    report = extend(args.source_cache, args.destination_cache, args.series)
    (args.destination_cache / 'fetch-report.txt').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report))
