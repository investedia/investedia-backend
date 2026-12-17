#!/usr/bin/env python3
"""Capped four-call Azure pilot for historical article drafts (17 Dec 2026).

Two phases, both used by .github/workflows/azure-history-pilot.yml:

  prepare  (no secrets, no network)  builds the 4 exact request bodies from data/azure-pilot/items.json and computes the
           hard worst-case cost of each call. The workflow reserves exactly that amount in the ledger.
  run      (Azure secrets)           sends each request ONCE (no retries; at most 4 calls), records the API's `usage`
           figures, writes 4 drafts plus a cost report. Any failure stops the run; its worst case is counted as spent.

Worst case per call = (request bytes + framing allowance) x input price + MAX_OUTPUT_TOKENS x output price. A token always
covers at least one byte of the request, so the request's UTF-8 size bounds its input tokens; the API cannot return more
than max_tokens output tokens. Prices are the higher of the Global and Data Zone list prices for the probed region.
Output is a review artifact only: nothing is published. Stdlib only; secrets are never printed."""
import argparse, hashlib, json, math, os, re, sys, time, urllib.error, urllib.request
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ITEMS = ROOT / 'data/azure-pilot/items.json'
ALLOCATION = 'historical-pilot-4'
CALLS = 4
MAX_OUTPUT_TOKENS = 1000
MAX_REQUEST_BYTES = 8000
FRAMING_TOKENS = 256          # chat-format tokens added around the messages; generous on purpose
TOTAL_CAP_MICROUSD = 100_000  # owner limit for this pilot: $0.10 worst case in total
API_VERSION = '2024-10-21'
PROMPT_VERSION = 'azure-pilot-4.v1'
# USD per 1M tokens (input, output). Azure Retail Prices API, Germany West Central (x-ms-region of the resource),
# read by .github/workflows/azure-capacity-probe.yml on 17 Dec 2026 (Actions run 50181449325).
GLOBAL_PRICES = {'gpt-4.1-nano': ('0.10', '0.40'), 'gpt-4.1-mini': ('0.40', '1.60')}
DATA_ZONE_PRICES = {'gpt-4.1-nano': ('0.11', '0.44'), 'gpt-4.1-mini': ('0.44', '1.76')}
LEDGER_MODEL = {'gpt-4.1-nano': 'gpt-4.1-nano-2025-04-14', 'gpt-4.1-mini': 'gpt-4.1-mini-2025-04-14'}


def bound_prices(model):
    """Higher of the Global and Data Zone price for each direction, in micro-USD per token (exact fractions)."""
    g, d = GLOBAL_PRICES[model], DATA_ZONE_PRICES[model]
    return tuple(max(Fraction(a), Fraction(b)) for a, b in zip(g, d))


def cost_microusd(model, input_tokens, output_tokens, prices=None):
    pin, pout = prices or bound_prices(model)
    return Fraction(input_tokens) * pin + Fraction(output_tokens) * pout


def worst_microusd(model, request_bytes):
    """Hard upper bound for one attempt, rounded up to a whole micro-USD."""
    return math.ceil(cost_microusd(model, request_bytes + FRAMING_TOKENS, MAX_OUTPUT_TOKENS))


SYSTEM = ('You are an editor at Investedia, a financial news site, writing historical articles in a professional '
          'newsroom register (Reuters, Bloomberg). Use ONLY the numbered facts you are given. Do not add any number, date, '
          'name, place, cause, consequence, comparison or background that is not in the facts, and do not speculate. '
          'Keep every figure exactly as written in the facts. Attribute the information to the named source. '
          'Use British English and dates written like 7 March 2002. Call the piece an article, never a story. '
          'No investment advice, no opinions, no calls to action. Reply with JSON only.')


def prompt_for(item):
    facts = '\n'.join(f'{k}: {v}' for k, v in item['facts'].items())
    sources = '; '.join(s['name'] for s in item['sources'])
    return (f'Write one historical article draft from these facts.\n'
            f'Event date: {item["date"]}\nCountry: {item["country_name"]}\nSource: {sources}\n'
            f'Facts:\n{facts}\n\n'
            'Return JSON exactly in this shape: {"headline": "...", "summary": "...", '
            '"paragraphs": [{"text": "...", "facts": ["F1"]}]}. '
            'Headline: sentence case, at most 100 characters. Summary: one sentence. '
            '3 to 5 paragraphs, 120 to 260 words in total. Every paragraph lists the facts (F1, F2, ...) it uses.')


def request_body(item):
    body = {'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt_for(item)}],
            'max_tokens': MAX_OUTPUT_TOKENS, 'temperature': 0.2, 'response_format': {'type': 'json_object'}}
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode()


def load_items(path=ITEMS):
    doc = json.loads(Path(path).read_text())
    items = doc.get('items') or []
    keys = [i.get('key') for i in items]
    if len(items) != CALLS or len(set(keys)) != CALLS:
        raise ValueError(f'exactly {CALLS} distinct pilot items are required')
    for i in items:
        if i.get('rights_tier') != 'A' or not i.get('facts') or not i.get('sources'):
            raise ValueError(f'item {i.get("key")} is not licence-cleared or has no facts/sources')
    return items


def prepare(model, out_dir, items_path=ITEMS):
    if model not in LEDGER_MODEL:
        raise ValueError('model must be one of ' + ', '.join(sorted(LEDGER_MODEL)))
    out = Path(out_dir)
    (out / 'requests').mkdir(parents=True, exist_ok=True)
    calls = []
    for item in load_items(items_path):
        body = request_body(item)
        if len(body) > MAX_REQUEST_BYTES:
            raise ValueError(f'request {item["key"]} is {len(body)} bytes, above the {MAX_REQUEST_BYTES}-byte limit')
        (out / 'requests' / f'{item["key"]}.json').write_bytes(body)
        calls.append({'key': item['key'], 'draft_id': item['draft_id'], 'bytes': len(body),
                      'sha256': hashlib.sha256(body).hexdigest(), 'worst_microusd': worst_microusd(model, len(body))})
    total = sum(c['worst_microusd'] for c in calls)
    if total > TOTAL_CAP_MICROUSD:
        raise ValueError(f'worst case {total} micro-USD exceeds the {TOTAL_CAP_MICROUSD} micro-USD pilot cap')
    pin, pout = bound_prices(model)
    plan = {'schema': 'investedia.azure-pilot-plan.v1', 'prompt_version': PROMPT_VERSION, 'model': model,
            'deployment': model, 'ledger_model': LEDGER_MODEL[model], 'allocation': ALLOCATION,
            'max_output_tokens': MAX_OUTPUT_TOKENS, 'framing_tokens': FRAMING_TOKENS,
            'bound_prices_usd_per_1m': [float(pin), float(pout)], 'calls': calls, 'microusd': total}
    (out / 'plan.json').write_text(json.dumps(plan, indent=1) + '\n')
    return plan


NUMBER = re.compile(r'\d[\d,]*(?:\.\d+)?')


def numbers_in(text):
    return {n.replace(',', '').rstrip('.') for n in NUMBER.findall(text or '')}


def check_draft(item, draft):
    """Automatic pre-checks for the editorial rubric (docs/AZURE-PILOT-RUBRIC.md). They flag; they do not accept."""
    flags = []
    if not isinstance(draft, dict) or not isinstance(draft.get('headline'), str) or not isinstance(draft.get('paragraphs'), list):
        return ['invalid_shape']
    paragraphs = [p for p in draft['paragraphs'] if isinstance(p, dict) and isinstance(p.get('text'), str)]
    if len(paragraphs) != len(draft['paragraphs']) or not 3 <= len(paragraphs) <= 5:
        flags.append('paragraph_count')
    text = ' '.join([draft['headline'], str(draft.get('summary') or '')] + [p['text'] for p in paragraphs])
    words = len(text.split())
    if not 100 <= words <= 320:
        flags.append(f'word_count:{words}')
    if len(draft['headline']) > 100:
        flags.append('headline_too_long')
    known = set(item['facts'])
    for p in paragraphs:
        cited = p.get('facts')
        if not isinstance(cited, list) or not cited or any(c not in known for c in cited):
            flags.append('paragraph_without_valid_fact_citation')
            break
    allowed = numbers_in(' '.join(item['facts'].values()) + ' ' + item['date'])
    allowed |= {str(int(x)) for x in item['date'].split('-')}
    invented = sorted(numbers_in(text) - allowed)
    if invented:
        flags.append('numbers_not_in_facts:' + ','.join(invented[:10]))
    if re.search(r'\bstor(y|ies)\b', text, re.I):
        flags.append('house_style_story')
    if re.search(r'\b(should|recommend|buy|sell)\b', text, re.I):
        flags.append('possible_advice_wording')
    return flags


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def run(plan_path, reservation_path, out_dir, items_path=ITEMS, opener=None, env=None):
    env = os.environ if env is None else env
    out = Path(out_dir)
    plan = json.loads(Path(plan_path).read_text())
    reservation = json.loads(Path(reservation_path).read_text())
    if reservation.get('reserved_microusd') != plan['microusd'] or plan['microusd'] > TOTAL_CAP_MICROUSD:
        raise SystemExit('Ledger reservation does not match the pilot worst case; no Azure call was made.')
    if len(plan['calls']) != CALLS:
        raise SystemExit('The plan must hold exactly 4 calls; no Azure call was made.')
    endpoint = '/'.join(env['AZURE_OPENAI_ENDPOINT'].strip().split('/')[:3])
    if not endpoint.startswith('https://'):
        raise SystemExit('Azure endpoint must be https; no Azure call was made.')
    url = f'{endpoint}/openai/deployments/{plan["deployment"]}/chat/completions?api-version={API_VERSION}'
    send = opener or urllib.request.build_opener(NoRedirect()).open
    items = {i['key']: i for i in load_items(items_path)}
    (out / 'drafts').mkdir(parents=True, exist_ok=True)
    model, report_calls = plan['model'], []
    spent_upper = Fraction(0)
    stop = None
    for call in plan['calls']:
        body = (out / 'requests' / f'{call["key"]}.json').read_bytes()
        if hashlib.sha256(body).hexdigest() != call['sha256'] or len(body) != call['bytes']:
            stop = 'request_changed_after_reservation'
            break
        if spent_upper + call['worst_microusd'] > plan['microusd']:
            stop = 'worst_case_would_exceed_reservation'
            break
        entry = {'key': call['key'], 'draft_id': call['draft_id'], 'worst_microusd': call['worst_microusd']}
        report_calls.append(entry)
        started = time.monotonic()
        req = urllib.request.Request(url, data=body, method='POST',
                                     headers={'Content-Type': 'application/json', 'api-key': env['AZURE_OPENAI_API_KEY']})
        try:
            with send(req, timeout=120) as resp:
                result = json.loads(resp.read().decode())
            entry['http_status'] = 200
        except urllib.error.HTTPError as error:
            entry.update(http_status=error.code, usage_unknown=True, request_id=(error.headers or {}).get('apim-request-id'))
        except Exception as error:  # timeout or connection reset: the call may still be billed
            entry.update(http_status=None, error=type(error).__name__, usage_unknown=True)
        entry['seconds'] = round(time.monotonic() - started, 3)
        if entry.get('usage_unknown'):
            spent_upper += call['worst_microusd']
            stop = 'azure_usage_unconfirmed'
            break
        usage = result.get('usage') if isinstance(result, dict) else None
        t_in = (usage or {}).get('prompt_tokens')
        t_out = (usage or {}).get('completion_tokens')
        if type(t_in) is not int or type(t_out) is not int or t_in <= 0 or t_out < 0:
            entry['usage_unknown'] = True
            spent_upper += call['worst_microusd']
            stop = 'azure_usage_missing'
            break
        entry.update(input_tokens=t_in, output_tokens=t_out, response_model=result.get('model'),
                     request_id=result.get('id'))
        spent_upper += cost_microusd(model, t_in, t_out)
        if t_in > call['bytes'] + FRAMING_TOKENS or t_out > MAX_OUTPUT_TOKENS:
            stop = 'usage_above_worst_case'
        if result.get('model') != plan['ledger_model']:
            entry['model_mismatch'] = True
            stop = stop or 'response_model_mismatch'
        choice = (result.get('choices') or [{}])[0]
        entry['finish_reason'] = choice.get('finish_reason')
        try:
            draft = json.loads((choice.get('message') or {}).get('content') or '')
        except ValueError:
            draft = None
        item = items[call['key']]
        flags = check_draft(item, draft)
        entry['flags'] = flags
        (out / 'drafts' / f'{call["key"]}.json').write_text(json.dumps({
            'key': item['key'], 'draft_id': item['draft_id'], 'article_id': item['article_id'], 'date': item['date'],
            'country_codes': item['country_codes'], 'draft': draft, 'automatic_flags': flags,
            'facts': item['facts'], 'sources': item['sources'], 'attribution': item['attribution'],
            'origin': item['origin'], 'ai_written': True, 'published': False, 'model': plan['ledger_model'],
            'prompt_version': plan['prompt_version'], 'notice': 'Draft for editorial review only. Not investment advice.'},
            indent=1, ensure_ascii=False) + '\n')
        if stop:
            break
    return write_report(plan, report_calls, stop, out, env)


def write_report(plan, calls, stop, out, env):
    model = plan['model']
    known = [c for c in calls if 'input_tokens' in c]
    t_in = sum(c['input_tokens'] for c in known)
    t_out = sum(c['output_tokens'] for c in known)
    unknown = [c for c in calls if c.get('usage_unknown')]
    usage_confirmed = bool(calls) and not unknown and not any(c.get('model_mismatch') for c in calls) \
        and stop is None and len(known) == len(calls)
    upper = cost_microusd(model, t_in, t_out) + sum(c['worst_microusd'] for c in unknown)
    report = {
        'schema': 'investedia.azure-pilot-report.v1', 'prompt_version': plan['prompt_version'],
        'run': '/'.join(env.get(k, '') for k in ('GITHUB_REPOSITORY', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT')),
        'model': plan['ledger_model'], 'allocation': plan['allocation'], 'calls': len(calls),
        'calls_with_usage': len(known), 'input_tokens': t_in, 'output_tokens': t_out,
        'cost_usd_global_price': float(cost_microusd(model, t_in, t_out, tuple(Fraction(p) for p in GLOBAL_PRICES[model])) / 1_000_000),
        'cost_usd_data_zone_price': float(cost_microusd(model, t_in, t_out, tuple(Fraction(p) for p in DATA_ZONE_PRICES[model])) / 1_000_000),
        'unknown_attempts': len(unknown), 'cost_usd_upper': math.ceil(upper) / 1_000_000,
        'reserved_microusd': plan['microusd'], 'usage_confirmed': usage_confirmed, 'stop': stop,
        'drafts_flagged': sum(1 for c in known if c.get('flags')), 'per_call': calls,
    }
    (out / 'report.json').write_text(json.dumps(report, indent=1) + '\n')
    lines = ['# Azure pilot cost report', '',
             f'- Model: `{report["model"]}`; allocation `{report["allocation"]}`; run `{report["run"]}`',
             f'- Calls: {report["calls"]} attempted, {report["calls_with_usage"]} with usage figures; unknown attempts: {report["unknown_attempts"]}',
             f'- Tokens (API `usage`): {t_in} input, {t_out} output',
             f'- Cost at Global list price: ${report["cost_usd_global_price"]:.6f}; at Data Zone price: ${report["cost_usd_data_zone_price"]:.6f}',
             f'- Upper bound incl. unknown attempts: ${report["cost_usd_upper"]:.6f}; reserved: ${plan["microusd"] / 1e6:.6f}',
             f'- Usage confirmed for the ledger: {usage_confirmed}; stop: {stop or "none"}', '',
             '| call | draft | tokens in | tokens out | worst case (micro-USD) | flags |', '|---|---|---|---|---|---|']
    for c in calls:
        lines.append(f"| {c['key']} | {c['draft_id']} | {c.get('input_tokens', '?')} | {c.get('output_tokens', '?')} | "
                     f"{c['worst_microusd']} | {', '.join(c.get('flags') or []) or ('usage unknown' if c.get('usage_unknown') else '')} |")
    (out / 'cost-report.md').write_text('\n'.join(lines) + '\n')
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--model', required=True, choices=sorted(LEDGER_MODEL))
    p.add_argument('--out', default='out')
    r = sub.add_parser('run')
    r.add_argument('--plan', required=True)
    r.add_argument('--reservation', required=True)
    r.add_argument('--out', default='out')
    a = ap.parse_args(argv)
    if a.cmd == 'prepare':
        plan = prepare(a.model, a.out)
        print(json.dumps({'model': plan['model'], 'calls': len(plan['calls']), 'microusd': plan['microusd'],
                          'per_call_worst_microusd': [c['worst_microusd'] for c in plan['calls']]}))
        return 0
    report = run(a.plan, a.reservation, a.out)
    print(json.dumps({k: report[k] for k in ('calls', 'calls_with_usage', 'input_tokens', 'output_tokens',
                                               'cost_usd_upper', 'usage_confirmed', 'stop', 'drafts_flagged')}))
    return 0 if report['usage_confirmed'] else 1


if __name__ == '__main__':
    sys.exit(main())
