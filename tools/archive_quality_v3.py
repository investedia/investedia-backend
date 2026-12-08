"""Read-only screening of dated public archive bundles. Review lanes are proposals."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit


def title_key(title):
    return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', title).casefold()))


def audit(directory):
    counts, lanes, headlines = Counter(), Counter(), {}
    findings = []
    sources, evidence_by_url, prior_titles = {}, {}, {}
    expanded = []
    digest = sha256()
    for path in sorted(directory.glob('????-??-??.json')):
        raw = path.read_bytes()
        digest.update(path.name.encode() + b'\0' + sha256(raw).digest())
        for key, row in sorted(json.loads(raw).items()):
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
            'expanded_findings': expanded}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle_dir', type=Path)
    args = parser.parse_args()
    result = audit(args.bundle_dir)
    if not result['rows']:
        parser.error('no archive rows found')
    print(json.dumps(result, ensure_ascii=True))
