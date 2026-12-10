"""Deterministic publication checks for saved articles and citation-bound drafts.

Existing generation validators retain citation, numeric-token and editorial checks.
This module adds unit/magnitude comparison and protects the publication boundary.
Machine checks never certify factual correctness or authorize publication.
"""
import argparse
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

try:
    from tools.archive_quality_v3 import accuracy_signals, quantity_intervals
except ModuleNotFoundError:
    from archive_quality_v3 import accuracy_signals, quantity_intervals


class PublicationBlocked(ValueError):
    pass


def result(issues):
    status = 'blocked' if any(issue['blocking'] for issue in issues) else 'requires_source_verification' if issues else 'passes_machine_checks'
    return {'schema': 'investedia.archive-publication-check/v1', 'status': status, 'issues': issues,
            'publication_authorized': False}


def issue(rule, evidence, *, blocking=False, field=None):
    return {'rule': rule, 'blocking': blocking, 'severity': 'important', 'lane': 'source_verification',
            'field': field, 'evidence': evidence}


def review_article(article, baseline=None):
    if not isinstance(article, dict):
        return result([issue('malformed_article', {}, blocking=True)])
    issues = []
    headline = article.get('headline')
    if not isinstance(headline, str) or not headline.strip():
        issues.append(issue('missing_headline', {}, blocking=True, field='headline'))
    elif headline.count('\ufffd') >= 3:
        issues.append(issue('corrupt_headline_encoding', {'replacement_characters': headline.count('\ufffd')},
                            blocking=True, field='headline'))
    source = article.get('source') or {}
    if not isinstance(source, dict):
        source = {}
    try:
        url = urlsplit(source.get('url') or '')
        valid = url.scheme in ('http', 'https') and url.hostname and not url.username and not url.password
    except ValueError:
        valid = False
    if not valid or not isinstance(source.get('name'), str) or not source['name'].strip():
        issues.append(issue('invalid_primary_source', {'source': source}, blocking=True, field='source'))
    published = article.get('published_at')
    if published is not None:
        try:
            if datetime.fromisoformat(published).utcoffset() is None:
                raise ValueError('Publication timestamp requires a timezone')
        except (ValueError, TypeError):
            issues.append(issue('invalid_publication_timestamp', {'published_at': published}, blocking=True, field='published_at'))
    if baseline:
        for field in ('id', 'date', 'date_precision', 'published_at', 'url', 'canonical', 'source', 'attribution'):
            if field in baseline and baseline[field] != article.get(field):
                issues.append(issue('protected_article_identity_changed', {'original': baseline[field], 'candidate': article.get(field)},
                                    blocking=True, field=field))
    screened = dict(article, source=source)
    for field in ('headline', 'summary'):
        if not isinstance(screened.get(field) or '', str):
            screened[field] = ''
    for field in ('location', 'backfill_provenance'):
        if not isinstance(screened.get(field) or {}, dict):
            screened[field] = {}
    for rule, severity, lane, evidence, action in accuracy_signals(screened):
        issues.append({**issue(rule, evidence), 'severity': severity, 'lane': lane, 'action': action})
    return result(issues)


def require_article(article):
    checked = review_article(article)
    if checked['status'] == 'blocked':
        rules = sorted({row['rule'] for row in checked['issues'] if row['blocking']})
        raise PublicationBlocked('archive_publication_blocked:' + ','.join(rules))
    return checked


def scoped_quantities(text):
    # Packet renderers put the currency after the amount. Use the same normalizer
    # as archive screening after converting that unambiguous representation.
    suffix = r'(?P<number>-?\d[\d,]*(?:\.\d+)?)\s*(?P<scale>trillion|billion|million|trn|bln|bn|mln|mil|mn|[bm])?\s+(?P<currency>USD|EUR|GBP|JPY|INR|CNY)\b'
    normalized = re.sub(suffix, lambda match: match['currency'] + ' ' + match['number'] + ' ' + (match['scale'] or ''), text, flags=re.I)
    quantities = quantity_intervals(normalized)
    for match in re.finditer(r'(?<!\w)(-?\d+(?:\.\d+)?)\s*(basis points?|bps|percentage points?)\b', text, re.I):
        number = Decimal(match[1])
        scale = Decimal('.01') if match[2].lower().startswith(('basis', 'bps')) else Decimal(1)
        precision = Decimal(10) ** number.as_tuple().exponent * scale / 2
        quantities.setdefault('percentage-point-change', []).append((number * scale, precision))
    return quantities


def review_draft(record, draft):
    """Complement check_draft with exact cited quantity scopes. No model calls."""
    if not isinstance(draft, dict) or not isinstance(draft.get('headline'), str) or not isinstance(draft.get('paragraphs'), list) or any(
            not isinstance(paragraph, dict) or not isinstance(paragraph.get('text'), str) for paragraph in draft['paragraphs']):
        return result([issue('malformed_draft', {}, blocking=True)])
    facts = {fact['id']: fact['text'] for fact in record['facts']}
    fields = [('headline', draft.get('headline') or '', list(facts))]
    for index, paragraph in enumerate(draft.get('paragraphs') or []):
        fields.append((f'paragraphs/{index}', paragraph.get('text') or '', paragraph.get('facts') or []))
    issues = []
    for field, text, citations in fields:
        if not citations or any(citation not in facts for citation in citations):
            issues.append(issue('missing_cited_quantity_scope', {'citations': citations}, blocking=True, field=field))
            continue
        evidence = ' '.join(facts[citation] for citation in citations)
        if field == 'headline':
            evidence += ' ' + (record.get('headline_seed') or '')
        known, candidate = scoped_quantities(evidence), scoped_quantities(text)
        for unit, values in candidate.items():
            if unit not in known:
                issues.append(issue('quantity_unit_requires_verification', {'unit': unit, 'citations': citations}, field=field))
                continue
            for value, precision in values:
                if any(abs(value - expected) <= max(precision, tolerance) for expected, tolerance in known[unit]):
                    continue
                ambiguous = unit in {'dollar_unspecified', 'yen_or_yuan_unspecified'}
                issues.append(issue('quantity_not_in_cited_evidence', {'unit': unit, 'value': str(value),
                    'cited_values': [str(expected) for expected, _ in known[unit]], 'citations': citations},
                    blocking=not ambiguous, field=field))
    return result(issues)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('article', type=Path)
    parser.add_argument('--baseline', type=Path)
    args = parser.parse_args()
    original = json.loads(args.baseline.read_bytes()) if args.baseline else None
    checked = review_article(json.loads(args.article.read_bytes()), original)
    print(json.dumps(checked))
    raise SystemExit({'blocked': 1, 'requires_source_verification': 2, 'passes_machine_checks': 0}[checked['status']])
