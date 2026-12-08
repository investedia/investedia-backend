"""Resume a sequential read-only SEC pilot. Existing snapshots are reused by CIK."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import time
import urllib.request

from tools.company_v3_financial_facts import build


def verify(roster, cache, user_agent):
    cache.mkdir(parents=True, exist_ok=True)
    results = []
    for company in roster['companies']:
        cik = company['cik']
        path = cache / (cik + '.json')
        url = f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json'
        try:
            if not path.exists():
                request = urllib.request.Request(url, headers={'User-Agent': user_agent, 'Accept-Encoding': 'identity'})
                try:
                    with urllib.request.urlopen(request, timeout=30) as response:
                        raw = response.read(30_000_001)
                    if len(raw) > 30_000_000:
                        raise ValueError('SEC snapshot exceeds budget')
                    data = json.loads(raw, parse_float=Decimal)
                    build(data, company['company_id'], cik)
                    temporary = path.with_suffix('.tmp')
                    temporary.write_bytes(raw)
                    temporary.replace(path)
                finally:
                    time.sleep(.25)
            raw = path.read_bytes()
            facts = build(json.loads(raw, parse_float=Decimal), company['company_id'], cik)['facts']
            results.append({**company, 'snapshot_sha256': sha256(raw).hexdigest(),
                            'source': url, 'facts': facts, 'status': 'structured_source_checked',
                            'fact_count': len(facts)})
        except Exception as error:
            results.append({**company, 'status': 'source_verification_required', 'error': type(error).__name__,
                            'reason': str(error)[:160]})
        report = {'schema': 'investedia.company-pilot-verification/v1',
                  'checked_at': datetime.now(timezone.utc).isoformat(), 'companies': results}
        (cache / 'report.json').write_text(json.dumps(report), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roster', type=Path)
    parser.add_argument('cache', type=Path)
    parser.add_argument('--user-agent', required=True)
    args = parser.parse_args()
    report = verify(json.loads(args.roster.read_bytes()), args.cache, args.user_agent)
    print(json.dumps({'companies': len(report['companies']),
                      'checked': sum(x['status'] == 'structured_source_checked' for x in report['companies'])}))
