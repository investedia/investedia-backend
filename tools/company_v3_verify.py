"""Resume a sequential read-only SEC pilot. Existing snapshots are reused by CIK."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import time
import urllib.error
import urllib.request

from tools.company_v3_financial_facts import build, reconcile


def official_snapshot(url, path, user_agent):
    if path.exists():
        return path.read_bytes()
    request = urllib.request.Request(url, headers={'User-Agent': user_agent, 'Accept-Encoding': 'identity'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(30_000_001)
        if len(raw) > 30_000_000:
            raise ValueError('SEC snapshot exceeds budget')
        json.loads(raw)
        temporary = path.with_suffix('.tmp')
        temporary.write_bytes(raw)
        temporary.replace(path)
        return raw
    finally:
        time.sleep(.25)


def check_unavailable(company, cache, user_agent):
    cik = company['cik']
    url = f'https://data.sec.gov/submissions/CIK{cik}.json'
    raw = official_snapshot(url, cache / (cik + '-submissions.json'), user_agent)
    data = json.loads(raw)
    if int(data['cik']) != int(cik):
        raise ValueError('SEC submissions identity mismatch')
    return {**company, 'status': 'identity_checked_financial_source_unavailable',
            'companyfacts_http_status': 404, 'source': url, 'snapshot_sha256': sha256(raw).hexdigest(),
            'sec_entity_name': data['name'], 'fact_count': 0,
            'last_filing_date': (data.get('filings', {}).get('recent', {}).get('filingDate') or [None])[0],
            'next_action': 'Obtain source-backed financial reports for this exact historical CIK. Do not substitute successor facts.'}


def verify(roster, cache, user_agent):
    cache.mkdir(parents=True, exist_ok=True)
    results = []
    for company in roster['companies']:
        cik = company['cik']
        path = cache / (cik + '.json')
        url = f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json'
        try:
            raw = official_snapshot(url, path, user_agent)
            data = json.loads(raw, parse_float=Decimal)
            extracted = build(data, company['company_id'], cik, quarantine_invalid=True)
            facts = extracted['facts']
            results.append({**company, 'snapshot_sha256': sha256(raw).hexdigest(),
                            'source': url, 'facts': facts, 'status': 'structured_source_checked',
                            'sec_entity_name': data.get('entityName'),
                            'fact_count': len(facts), 'reconciliation': reconcile(data, extracted),
                            'rejected_facts': extracted['rejected_facts']})
        except urllib.error.HTTPError as error:
            if error.code == 404:
                try:
                    results.append(check_unavailable(company, cache, user_agent))
                except Exception as identity_error:
                    results.append({**company, 'status': 'source_verification_required',
                                    'error': type(identity_error).__name__, 'reason': str(identity_error)[:160]})
            else:
                results.append({**company, 'status': 'source_verification_required',
                                'error': type(error).__name__, 'reason': str(error)[:160]})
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
