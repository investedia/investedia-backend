#!/usr/bin/env python3
"""How many historical articles the remaining Azure credit can generate or enrich (17 Dec 2026).

  articles = floor( min( (credit_eur - EUR 5 reserve) / max_eur_per_usd , ledger USD still available ) / cost per article )
  cost per article = input tokens x input price + output tokens x output price   (one model call per article)

Inputs that matter, and where each one must come from:
  --credit-eur          remaining Azure credit as the portal shows it (owner; mark it --credit-verified only then)
  --usd-available       the ledger's `available_microusd` / 1e6 from /admin/status (default: the full $5.50 cap)
  --tokens-in/-out      measured tokens per article; default = the 133 usage-confirmed historical-v3 runs of 8 Dec 2026
                        (7,611 calls: 5,936,874 in, 1,030,262 out; read from the runs' public report annotations),
                        or --pilot-report out/report.json from the four-call pilot (replaces the default)
  --acceptance-rate     share of drafts that pass the automatic checks (8 Dec 2026: 6,581 of 7,611 = 0.865)
  prices                Azure Retail Prices API, Germany West Central, 17 Dec 2026 (higher of Global and Data Zone)
Also prints the Gemini side when --gemini-requests-per-day is given (the key's limit from Google AI Studio).
No network access; nothing is spent."""
import argparse, json, math, sys
from fractions import Fraction
from pathlib import Path

EUR_RESERVE = Fraction(5)
LEDGER_CAP_USD = Fraction('5.50')
PRICES = {  # USD per 1M tokens (input, output); probe run 50181449325
    'gpt-4.1-nano': {'global': ('0.10', '0.40'), 'data_zone': ('0.11', '0.44')},
    'gpt-4.1-mini': {'global': ('0.40', '1.60'), 'data_zone': ('0.44', '1.76')},
}
MEASURED = {'source': '133 historical-v3 runs on 8 Dec 2026 (measured, gpt-4.1-nano, prompts v3.3-v3.8)', 'articles': 7611,
            'input_tokens': 5_936_874, 'output_tokens': 1_030_262, 'accepted': 6581}


def per_article_tokens(report=None):
    if report:
        calls = report.get('calls_with_usage') or report.get('calls')
        if not calls or not report.get('input_tokens'):
            raise ValueError('pilot report has no usable token counts')
        return (Fraction(report['input_tokens'], calls), Fraction(report['output_tokens'], calls),
                f"pilot report {report.get('run') or ''} (measured, {report.get('model')})".strip())
    return (Fraction(MEASURED['input_tokens'], MEASURED['articles']), Fraction(MEASURED['output_tokens'], MEASURED['articles']),
            MEASURED['source'])


def capacity(credit_eur, tokens_in, tokens_out, price_in, price_out, max_eur_per_usd=1, usd_available=LEDGER_CAP_USD,
             reserve_eur=EUR_RESERVE, acceptance_rate=1):
    """All money arguments in EUR/USD units, prices in USD per 1M tokens. Returns a dict of exact and rounded figures."""
    credit_eur, max_eur_per_usd = Fraction(str(credit_eur)), Fraction(str(max_eur_per_usd))
    usd_available, reserve_eur = Fraction(str(usd_available)), Fraction(str(reserve_eur))
    if max_eur_per_usd <= 0 or tokens_in < 0 or tokens_out < 0:
        raise ValueError('invalid input')
    headroom_eur = max(Fraction(0), credit_eur - reserve_eur)
    usd_from_credit = headroom_eur / max_eur_per_usd
    budget = max(Fraction(0), min(usd_from_credit, usd_available))
    cost = (Fraction(tokens_in) * Fraction(str(price_in)) + Fraction(tokens_out) * Fraction(str(price_out))) / 1_000_000
    articles = math.floor(budget / cost) if cost > 0 else 0
    return {'headroom_eur': float(headroom_eur), 'usd_from_credit': float(usd_from_credit),
            'usd_budget': float(budget), 'binding_limit': 'ledger USD cap' if usd_available < usd_from_credit else 'credit above EUR 5 reserve',
            'cost_per_article_usd': float(cost), 'articles': articles,
            'accepted_articles': math.floor(articles * Fraction(str(acceptance_rate)))}


def gemini_capacity(requests_per_day, robot_calls_per_day, articles_per_call=1):
    """Spare Gemini requests per day after the news robot, times articles written per request. None if unknown."""
    if requests_per_day is None:
        return None
    return max(0, int(requests_per_day) - int(math.ceil(robot_calls_per_day))) * articles_per_call


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--credit-eur', required=True, help='remaining Azure credit in EUR')
    ap.add_argument('--credit-verified', action='store_true', help='set only when the figure was read in the Azure portal')
    ap.add_argument('--max-eur-per-usd', default='1.0')
    ap.add_argument('--usd-available', default='5.50', help="ledger available_microusd / 1e6")
    ap.add_argument('--pilot-report', help='report.json of the four-call pilot (measured tokens per article)')
    ap.add_argument('--tokens-in', type=float)
    ap.add_argument('--tokens-out', type=float)
    ap.add_argument('--acceptance-rate', default='1', help='share of drafts expected to pass review (0-1)')
    ap.add_argument('--gemini-requests-per-day', type=int, help="the key's requests-per-day limit from Google AI Studio")
    ap.add_argument('--robot-calls-per-day', type=float, default=60, help='Gemini calls the news robot uses per day')
    ap.add_argument('--gemini-articles-per-call', type=int, default=1)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    report = json.loads(Path(a.pilot_report).read_text()) if a.pilot_report else None
    tin, tout, source = per_article_tokens(report)
    if a.tokens_in is not None and a.tokens_out is not None:
        tin, tout, source = Fraction(str(a.tokens_in)), Fraction(str(a.tokens_out)), 'stated estimate (--tokens-in/--tokens-out)'
    rows = []
    for model, tiers in PRICES.items():
        for tier, (pin, pout) in tiers.items():
            rows.append({'model': model, 'price_tier': tier, 'price_in': pin, 'price_out': pout,
                         **capacity(a.credit_eur, tin, tout, pin, pout, a.max_eur_per_usd, a.usd_available,
                                  acceptance_rate=a.acceptance_rate)})
    out = {'credit_eur': a.credit_eur, 'credit_status': 'verified' if a.credit_verified else 'ESTIMATE (not verified)',
           'usd_available': a.usd_available, 'tokens_per_article': [float(tin), float(tout)], 'token_source': source,
           'rows': rows, 'gemini_spare_articles_per_day': gemini_capacity(a.gemini_requests_per_day, a.robot_calls_per_day,
                                                                          a.gemini_articles_per_call)}
    if a.json:
        print(json.dumps(out, indent=1))
        return 0
    print(f"Credit EUR {a.credit_eur} ({out['credit_status']}); ledger USD available {a.usd_available}; "
          f"tokens per article {float(tin):.1f} in / {float(tout):.1f} out from {source}")
    print('| model | price | $/1M in | $/1M out | cost per article | USD budget | binding limit | articles | accepted |')
    print('|---|---|---|---|---|---|---|---|---|')
    for r in rows:
        print(f"| {r['model']} | {r['price_tier']} | {r['price_in']} | {r['price_out']} | ${r['cost_per_article_usd']:.6f} | "
              f"${r['usd_budget']:.2f} | {r['binding_limit']} | {r['articles']:,} | {r['accepted_articles']:,} |")
    g = out['gemini_spare_articles_per_day']
    print('Gemini spare articles per day: ' + ('unknown (give --gemini-requests-per-day from Google AI Studio)' if g is None else f'{g:,}'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
