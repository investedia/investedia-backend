"""Replay attributable cached WDI observations with explicit series licensing gates."""
import argparse
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from tools.economic_series_v3 import PILOT

COUNTRIES = PILOT + 'FI NL ES SE NO DK IT FR PT CH GR IE AT CZ HU RO TR SA AE TH VN PH MY NZ AR PE UY GH ET TZ'.split()
SERIES = {
    'NY.GDP.MKTP.CD': ('GDP', 'current USD', 'nominal', 'USD'),
    'NY.GDP.PCAP.CD': ('GDP per capita', 'current USD per capita', 'nominal', 'USD'),
    'NE.EXP.GNFS.CD': ('Exports of goods and services', 'current USD', 'nominal', 'USD'),
    'NE.EXP.GNFS.ZS': ('Exports of goods and services', 'percent of GDP', None, None),
    'NE.IMP.GNFS.ZS': ('Imports of goods and services', 'percent of GDP', None, None),
    'NE.GDI.FTOT.KD.ZG': ('Gross fixed capital formation growth', 'percent annual change', 'real', None),
    'NV.SRV.TOTL.ZS': ('Services value added', 'percent of GDP', None, None),
    'NV.SRV.TOTL.KD.ZG': ('Services value added growth', 'percent annual change', 'real', None),
    'NV.IND.MANF.ZS': ('Manufacturing value added', 'percent of GDP', None, None),
    'NY.GNS.ICTR.ZS': ('Gross savings', 'percent of GDP', None, None),
    'NY.GDP.DEFL.KD.ZG': ('GDP deflator change', 'percent annual change', None, None),
    'DT.DOD.MLAT.CD': ('Multilateral external debt stock', 'current USD', 'nominal', 'USD'),
    'DT.DOD.BLAT.CD': ('Bilateral external debt stock', 'current USD', 'nominal', 'USD'),
    'EG.ELC.ACCS.RU.ZS': ('Rural access to electricity', 'percent of rural population', None, None),
}
# The agreed tracker keeps OECD-origin material on hold pending its own reuse review.
# WDI's general CC BY label cannot override the original publisher's restrictions.
RESTRICTED = re.compile(r'International Monetary Fund|\bIMF\b|\bOECD\b|Economic Co-operation|'
                        r'International Energy Agency|\bIEA\b|UN Tourism|World Tourism|UNWTO|'
                        r'Telecommunication Union|\bITU\b|NonCommercial|non-commercial|CC BY-NC', re.I)
LICENSE_URL = 'https://datacatalog.worldbank.org/public-licenses'


def load_cache(cache):
    entries = {}
    for metadata in sorted(cache.glob('*.json')):
        entry = json.loads(metadata.read_bytes())
        url = entry.get('url', '')
        if urlsplit(url).hostname != 'api.worldbank.org':
            continue
        body = metadata.with_suffix('')
        if not body.is_file():
            continue
        raw = body.read_bytes()
        checksum = sha256(raw).hexdigest()
        if checksum != entry['sha256']:
            raise ValueError('Cached source checksum mismatch')
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        entries[url] = {'url': url, 'sha256': checksum, 'retrieved_at': entry.get('retrieved_at'), 'data': data}
    return entries


def licensing(series, entries):
    prefix = 'https://api.worldbank.org/v2/'
    metadata = entries.get(prefix + f'sources/2/series/{series}/metadata?format=json')
    description = entries.get(prefix + f'indicator/{series}?format=json')
    if not metadata or not description:
        return {'status': 'licensing_hold', 'reason': 'series metadata or publisher evidence unavailable'}
    try:
        fields = metadata['data']['source'][0]['concept'][0]['variable'][0]['metatype']
        fields = {field['id']: field['value'] for field in fields}
        indicator = description['data'][1][0]
        if indicator['id'] != series:
            raise ValueError('Indicator metadata identity mismatch')
        licence = fields.get('License_Type', '')
        publisher = fields.get('Source', '') + ' ' + (indicator.get('sourceOrganization') or '')
        if re.sub(r'[-\s]+', ' ', licence).strip().upper() != 'CC BY 4.0':
            reason = 'commercial reuse licence not verified'
        elif RESTRICTED.search(publisher):
            reason = 'third-party source requires separate reuse review'
        else:
            reason = None
    except (KeyError, IndexError, TypeError):
        return {'status': 'licensing_hold', 'reason': 'malformed licence metadata'}
    evidence = [{key: entry[key] for key in ('url', 'sha256', 'retrieved_at')}
                for entry in (metadata, description)]
    return {'status': 'licensing_hold' if reason else 'series_metadata_checked',
            'reason': reason, 'license': licence, 'publisher': publisher.strip(),
            'source_frequency': fields.get('Periodicity'),
            'source_license_url': fields.get('License_URL'),
            'attribution': f'The World Bank, World Development Indicators ({series}), CC BY 4.0.',
            'terms_url': LICENSE_URL, 'evidence': evidence}


def build(cache, countries=None):
    countries = COUNTRIES if countries is None else countries
    if len(countries) != len(set(countries)) or any(not re.fullmatch('[A-Z]{2}', value) for value in countries):
        raise ValueError('Unique ISO2 country scope required')
    entries = load_cache(cache)
    licences = {series: licensing(series, entries) for series in SERIES}
    records, versions = {}, []
    for url, entry in sorted(entries.items()):
        parsed = urlsplit(url)
        if '/country/' not in parsed.path or '/indicator/' not in parsed.path:
            continue
        series = parsed.path.rsplit('/indicator/', 1)[-1]
        if series not in SERIES or licences[series]['status'] != 'series_metadata_checked':
            continue
        data = entry['data']
        if not isinstance(data, list) or len(data) != 2 or not isinstance(data[1], list):
            continue
        if licences[series]['source_frequency'] not in (None, 'Annual'):
            raise ValueError('Annual series contract conflicts with source frequency')
        updated = data[0].get('lastupdated')
        if updated is not None:
            date.fromisoformat(updated)
        versions.append({key: entry[key] for key in ('url', 'sha256', 'retrieved_at')})
        name, units, price_basis, currency = SERIES[series]
        seen = set()
        for row in data[1]:
            if (row.get('indicator') or {}).get('id') != series:
                raise ValueError('Observation series identity mismatch')
            country = (row.get('country') or {}).get('id')
            year = row.get('date', '')
            if country not in countries:
                continue
            if not isinstance(year, str) or not re.fullmatch(r'\d{4}', year):
                raise ValueError('Invalid annual observation period')
            if not 2000 <= int(year) <= 2026:
                continue
            if (country, year) in seen:
                raise ValueError('Duplicate country-period in one source snapshot')
            seen.add((country, year))
            value = row.get('value')
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError('Invalid source observation')
            observation = {
                'country': country, 'series_id': series, 'name': name, 'frequency': 'annual',
                'period': year, 'value': value, 'missing': value is None,
                'units': units, 'currency': currency, 'price_basis': price_basis,
                'seasonal_adjustment': 'not_specified', 'value_status': 'source_status_unspecified',
                'source_observation_status': row.get('obs_status'), 'source_decimal_places': row.get('decimal'),
                'source_url': url, 'source_sha256': entry['sha256'], 'retrieved_at': entry['retrieved_at'],
                'source_last_updated': data[0].get('lastupdated'),
                'published_at': None, 'revised_at': None, 'licensing_status': 'series_metadata_checked',
                'attribution': licences[series]['attribution'],
            }
            # Keep each source vintage separate. Retrieval date does not imply publication or revision.
            records[json.dumps(observation, sort_keys=True)] = observation
    observations = [records[key] for key in sorted(records)]
    coverage = []
    for country in countries:
        for series in SERIES:
            selected = [row for row in observations if row['country'] == country and row['series_id'] == series]
            coverage.append({
                'country': country, 'series_id': series,
                'status': 'licensing_hold' if licences[series]['status'] == 'licensing_hold'
                else 'source_rows' if selected else 'source_unavailable',
                'rows': len(selected), 'missing_rows': sum(row['missing'] for row in selected),
                'period_from': min((row['period'] for row in selected), default=None),
                'period_to': max((row['period'] for row in selected), default=None),
            })
    return {'schema': 'investedia.economic-history-candidates/v2', 'country_scope': countries,
            'sources': versions, 'licensing': licences, 'coverage': coverage,
            'observations': observations}


def rights_gate(dataset):
    """Create the rights owner's review input. Screening alone never authorizes publication."""
    inventory = []
    for series, licence in dataset['licensing'].items():
        rows = [row for row in dataset['observations'] if row['series_id'] == series]
        sources = {row['source_sha256']: row['source_url'] for row in rows}
        inventory.append({
            'series_id': series, 'screening_status': licence['status'],
            'publication_status': 'held' if licence['status'] == 'licensing_hold' else 'rights_owner_review_required',
            'reason': licence.get('reason'), 'license': licence.get('license'),
            'publisher': licence.get('publisher'), 'attribution': licence.get('attribution'),
            'terms_url': licence.get('terms_url'), 'source_license_url': licence.get('source_license_url'),
            'metadata_evidence': licence.get('evidence', []),
            'data_evidence': [{'sha256': checksum, 'url': url} for checksum, url in sorted(sources.items())],
            'observations': len(rows), 'nonmissing': sum(not row['missing'] for row in rows),
            'data_status': 'source_rows' if rows else 'source_unavailable',
            'country_count': len({row['country'] for row in rows}),
            'period_from': min((row['period'] for row in rows), default=None),
            'period_to': max((row['period'] for row in rows), default=None),
            'requested_uses': ['website_display', 'search_index', 'download_or_api_redistribution'],
        })
    return {
        'schema': 'investedia.economic-rights-gate/v1',
        'canonical_dataset_sha256': sha256(json.dumps(dataset, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
        'dataset_digest_format': 'json-sort-keys-compact-ascii-v1',
        'publication_authorized': False, 'review_owner': 'Data Licensing & Provenance',
        'series': inventory,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cache', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--rights-output', type=Path)
    args = parser.parse_args()
    result = build(args.cache)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result), encoding='utf-8')
    if args.rights_output:
        args.rights_output.parent.mkdir(parents=True, exist_ok=True)
        args.rights_output.write_text(json.dumps(rights_gate(result), indent=2), encoding='utf-8')
    print(json.dumps({'sources': len(result['sources']), 'observations': len(result['observations']),
                      'countries': len({row['country'] for row in result['observations']}),
                      'series': len({row['series_id'] for row in result['observations']}),
                      'earliest': min((row['period'] for row in result['observations']), default=None)}))
