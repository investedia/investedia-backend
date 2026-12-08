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
                findings.append({'id': key, 'bundle': path.stem, 'lane': lane,
                                 'flags': flags, 'related_id': previous})
    return {'schema': 'investedia.archive-audit/v1', 'input_sha256': digest.hexdigest(),
            'rows': sum(lanes.values()), 'lanes': dict(lanes), 'flags': dict(counts), 'findings': findings}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle_dir', type=Path)
    args = parser.parse_args()
    result = audit(args.bundle_dir)
    if not result['rows']:
        parser.error('no archive rows found')
    print(json.dumps(result, ensure_ascii=True))
