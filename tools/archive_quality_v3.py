"""Read-only screening of dated public archive bundles. Review lanes are proposals."""
import argparse
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit


def title_key(title):
    return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', title).casefold()))


def quantity_intervals(text):
    """Retain displayed precision so a rounded headline does not imply a mismatch."""
    values = {}
    money = r'(?<![\w$])(?P<currency>US\$|AU\$|A\$|CA\$|C\$|HK\$|NZ\$|SG\$|S\$|USD|EUR|GBP|JPY|INR|CNY|\$|€|£|¥)\s*(?P<number>-?\d[\d,]*(?:\.\d+)?)\s*(?P<scale>trillion|billion|million|trn|bln|bn|mln|mil|mn|[bm])?(?!\w)'
    currencies = {'us$': 'USD', 'au$': 'AUD', 'a$': 'AUD', 'ca$': 'CAD', 'c$': 'CAD',
                  'hk$': 'HKD', 'nz$': 'NZD', 'sg$': 'SGD', 's$': 'SGD', '$': 'dollar_unspecified',
                  '€': 'EUR', '£': 'GBP', '¥': 'yen_or_yuan_unspecified'}
    scales = {'trillion': 10**12, 'trn': 10**12, 'billion': 10**9, 'bln': 10**9, 'bn': 10**9, 'b': 10**9,
              'million': 10**6, 'mln': 10**6, 'mil': 10**6, 'mn': 10**6, 'm': 10**6}
    for match in re.finditer(money, text, re.I):
        if ',' in match['number'] and not re.fullmatch(r'-?\d{1,3}(?:,\d{3})+(?:\.\d+)?', match['number']):
            continue
        unit = currencies.get(match['currency'].lower(), match['currency'].upper())
        raw_number = Decimal(match['number'].replace(',', ''))
        scale = scales.get((match['scale'] or '').lower(), 1)
        number = raw_number * scale
        precision = Decimal(10) ** raw_number.as_tuple().exponent * scale / 2
        values.setdefault(unit, []).append((number, precision))
    for match in re.finditer(r'(?<!\w)(-?\d+(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)', text, re.I):
        number = Decimal(match[1])
        values.setdefault('percent', []).append((number, Decimal(10) ** number.as_tuple().exponent / 2))
    return values


def quantities(text):
    """Extract explicit units only. A bare dollar sign retains its ambiguous currency."""
    return {unit: sorted({format(value.normalize(), 'f') for value, precision in numbers})
            for unit, numbers in sorted(quantity_intervals(text).items())}


def ticker_key(value):
    return re.sub(r'[.-]', '', value.upper()) if isinstance(value, str) else None


def accuracy_signals(row):
    """Review signals within the saved record. Source correctness still needs adjudication."""
    signals = []
    headline, summary = row.get('headline') or '', row.get('summary') or ''
    head_quantities, summary_quantities = quantities(headline), quantities(summary)
    headline_intervals, summary_intervals = quantity_intervals(headline), quantity_intervals(summary)
    differing = [unit for unit in head_quantities.keys() & summary_quantities.keys()
                 if not any(abs(head - summary) <= max(head_precision, summary_precision)
                            for head, head_precision in headline_intervals[unit]
                            for summary, summary_precision in summary_intervals[unit])]
    if differing:
        signals.append(('headline_summary_quantity_disagreement', 'important', 'source_verification',
                        {'headline_quantities': head_quantities, 'summary_quantities': summary_quantities},
                        'Compare the cited report, metric, period and unit. Different quantities may describe different facts.'))
    original = (row.get('backfill_provenance') or {}).get('original_published_at')
    published = row.get('published_at')
    if original and published:
        try:
            a, b = datetime.fromisoformat(original), datetime.fromisoformat(published)
            if a.utcoffset() is not None and b.utcoffset() is not None and a != b:
                signals.append(('original_publication_timestamp_disagreement', 'important', 'source_verification',
                                {'original_published_at': original, 'published_at': published},
                                'Check the original publisher timestamp and recorded ingestion evidence before proposing a date change.'))
        except ValueError:
            signals.append(('unparseable_original_publication_timestamp', 'important', 'source_verification',
                            {'original_published_at': original, 'published_at': published},
                            'Resolve the malformed timestamp against the saved publisher evidence.'))
    source = row.get('source') or {}
    alternatives = row.get('sources')
    if isinstance(alternatives, list) and alternatives and source.get('url') and not any(
            entry.get('url') == source['url'] for entry in alternatives if isinstance(entry, dict)):
        signals.append(('primary_source_absent_from_source_list', 'important', 'source_verification',
                        {'primary_source': source, 'source_list': alternatives},
                        'Verify which publisher supplied the article evidence and reconcile the primary attribution and source list.'))
    location = row.get('location') or {}
    coordinates = [location.get('lat'), location.get('lon')]
    if any(value is not None for value in coordinates) and not all(
            type(value) in (int, float) and abs(value) <= limit for value, limit in zip(coordinates, [90, 180])):
        signals.append(('invalid_location_coordinates', 'important', 'source_verification',
                        {'location': location}, 'Verify the event location and resolve the invalid coordinate pair.'))
    for entity in row.get('entities') or []:
        asset = entity.get('asset') or {}
        ticker, linked = entity.get('ticker'), asset.get('px')
        if entity.get('kind') == 'company' and asset.get('c') == 'equity' and ticker and linked and ticker_key(ticker) not in (
                ticker_key(linked), ticker_key(asset.get('site'))):
            signals.append(('company_ticker_link_disagreement', 'important', 'source_verification',
                            {'entity': entity},
                            'Check the registry alias, exchange, ADR and parent/subsidiary mapping before changing the linked company.'))
    return signals


def audit(directory):
    counts, lanes, headlines = Counter(), Counter(), {}
    findings = []
    sources, evidence_by_url, prior_titles = {}, {}, {}
    expanded = []
    accuracy = []
    digest = sha256()
    for path in sorted(directory.glob('????-??-??.json')):
        raw = path.read_bytes()
        digest.update(path.name.encode() + b'\0' + sha256(raw).digest())
        for key, row in sorted(json.loads(raw).items()):
            for rule, severity, lane, evidence, action in accuracy_signals(row):
                accuracy.append({'id': key, 'bundle': path.stem, 'rule': rule, 'severity': severity,
                                 'lane': lane, 'headline': row.get('headline'), 'source': row.get('source'),
                                 'published_at': row.get('published_at'), 'evidence': evidence, 'action': action,
                                 'headline_excerpt': (row.get('headline') or '')[:600],
                                 'summary_excerpt': (row.get('summary') or '')[:600], 'verification': 'requires_review'})
            source = row.get('source') or {}
            try:
                url = urlsplit(source.get('url') or '')
                has_source = url.scheme in ('http', 'https') and bool(url.hostname) and bool(source.get('name'))
            except ValueError:
                has_source = False
            flags = []
            if not has_source:
                flags.append('missing_or_invalid_attribution')
            try:
                day = datetime.fromisoformat(row.get('published_at') or '').date().isoformat()
                if day != path.stem:
                    flags.append('bundle_date_mismatch')
            except ValueError:
                flags.append('invalid_publication_date')
            if row.get('id') != key:
                flags.append('id_mismatch')
            title = title_key(row.get('headline') or '')
            earlier = prior_titles.get(title) if title else None
            if earlier and earlier['date'] != path.stem:
                delta = (datetime.fromisoformat(path.stem) - datetime.fromisoformat(earlier['date'])).days
                if 0 < delta <= 14:
                    expanded.append({'id': key, 'related_id': earlier['id'], 'bundle': path.stem,
                                     'severity': 'optional', 'lane': 'editorial_review',
                                     'flags': ['repeated_headline_across_nearby_dates'],
                                     'headline': row.get('headline'), 'source': source,
                                     'peer_source': earlier['source'], 'peer_date': earlier['date'],
                                     'action': 'Compare underlying event dates and distinguish follow-up coverage from duplicate publication.'})
            if title:
                prior_titles[title] = {'id': key, 'date': path.stem, 'source': source}
            canonical_source = source.get('url')
            peer = evidence_by_url.get(canonical_source) if has_source else None
            if peer and peer['id'] != key:
                # This signals changed reporting against one URL, not a proven factual error.
                numbers = re.findall(r'(?<!\w)\d+(?:[.,]\d+)*(?:%|\b)', row.get('summary') or '')
                if numbers != peer['numbers']:
                    expanded.append({'id': key, 'related_id': peer['id'], 'bundle': path.stem,
                                     'severity': 'important', 'lane': 'source_verification',
                                     'flags': ['numeric_claims_differ_on_same_source_url'],
                                     'headline': row.get('headline'), 'source': source,
                                     'evidence_excerpt': (row.get('summary') or '')[:600],
                                     'peer_excerpt': peer['summary'],
                                     'action': 'Check source revision and each number, unit and date. Preserve legitimate updates.'})
            if has_source:
                evidence_by_url[canonical_source] = {'id': key, 'summary': (row.get('summary') or '')[:600],
                    'numbers': re.findall(r'(?<!\w)\d+(?:[.,]\d+)*(?:%|\b)', row.get('summary') or '')}
            # Allow the editor to distinguish repeated reporting from a duplicate event.
            previous = headlines.get((path.stem, title)) if title else None
            if previous:
                flags.append('normalized_headline_repeat')
            elif title:
                headlines[path.stem, title] = key
            if not title:
                flags.append('missing_headline')
            hold = row.get('licensing_status') in ('hold', 'restricted') or row.get('license_hold') is True
            lane = ('licensing_hold' if hold else 'source_verification' if not has_source
                    else 'editorial_review' if flags else 'screened_unverified')
            lanes[lane] += 1
            counts.update(flags)
            if flags or hold:
                # Headline repetition is a review signal. Different reports may cover one event.
                prior = sources.get(previous, {})
                severity = ('critical' if hold or 'id_mismatch' in flags else
                            'important' if not has_source or not title else 'optional')
                if previous and prior.get('url') == source.get('url'):
                    severity = 'important'
                findings.append({'id': key, 'bundle': path.stem, 'lane': lane,
                                 'severity': severity, 'flags': flags, 'related_id': previous,
                                 'headline': row.get('headline'), 'source': source, 'peer_source': prior,
                                 'published_at': row.get('published_at'),
                                 'action': 'Compare both source reports and event dates before merging or correcting.' if previous
                                 else 'Verify original evidence and resolve the flagged field.',
                                 'evidence_excerpt': (row.get('summary') or '')[:600]})
            sources[key] = source
    return {'schema': 'investedia.archive-audit/v1', 'input_sha256': digest.hexdigest(),
            'rows': sum(lanes.values()), 'lanes': dict(lanes), 'flags': dict(counts), 'findings': findings,
            'expanded_findings': expanded, 'accuracy_findings': accuracy}


def review_summary(result):
    queues = {'original': result['findings'], 'cross_record': result['expanded_findings'],
              'accuracy': result['accuracy_findings']}
    return {'schema': 'investedia.archive-review-summary/v1', 'input_sha256': result['input_sha256'],
            'screened_rows': result['rows'], 'published_content_changed': False,
            'queues': {name: {'candidates': len(rows), 'unique_articles': len({row['id'] for row in rows}),
                             'severity': dict(Counter(row['severity'] for row in rows)),
                             'lanes': dict(Counter(row['lane'] for row in rows)),
                             'rules': dict(Counter(row.get('rule') or flag for row in rows
                                                  for flag in row.get('flags', [row.get('rule')])))}
                       for name, rows in queues.items()},
            'adjudication': 'All candidates require evidence review. Signals do not establish factual error or justify automatic publication changes.'}


def write_review_csv(result, path):
    columns = ['queue', 'id', 'bundle', 'severity', 'lane', 'rule', 'headline', 'source_url',
               'related_id', 'action', 'evidence_json']
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for queue, rows in [('original', result['findings']), ('cross_record', result['expanded_findings']),
                            ('accuracy', result['accuracy_findings'])]:
            for row in rows:
                cells = {'queue': queue, **{key: row.get(key) for key in columns if key in row},
                                 'rule': row.get('rule') or ','.join(row.get('flags', [])),
                                 'source_url': (row.get('source') or {}).get('url'),
                                 'evidence_json': json.dumps(row, ensure_ascii=False, sort_keys=True)}
                writer.writerow({key: "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@'))
                                 else value for key, value in cells.items()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle_dir', type=Path)
    parser.add_argument('--output-dir', type=Path)
    args = parser.parse_args()
    result = audit(args.bundle_dir)
    if not result['rows']:
        parser.error('no archive rows found')
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / 'review.json').write_text(json.dumps(result, ensure_ascii=True), encoding='utf-8')
        (args.output_dir / 'summary.json').write_text(json.dumps(review_summary(result), indent=2) + '\n', encoding='utf-8')
        write_review_csv(result, args.output_dir / 'review.csv')
        print(json.dumps(review_summary(result)))
    else:
        print(json.dumps(result, ensure_ascii=True))
