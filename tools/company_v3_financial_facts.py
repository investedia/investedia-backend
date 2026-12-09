"""Convert an official SEC companyfacts snapshot to evidence-bearing candidate facts."""
import argparse
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re

CONCEPTS = {
    'RevenueFromContractWithCustomerExcludingAssessedTax', 'Revenues', 'NetIncomeLoss',
    'OperatingIncomeLoss', 'Assets', 'Liabilities', 'NetCashProvidedByUsedInOperatingActivities',
    'PaymentsToAcquirePropertyPlantAndEquipment', 'PaymentsOfDividends',
    'PaymentsForRepurchaseOfCommonStock', 'LongTermDebtCurrent', 'LongTermDebtNoncurrent',
}
FORMS = {'10-K', '10-K/A', '10-Q', '10-Q/A', '20-F', '20-F/A', '40-F', '40-F/A'}
IFRS = {'Revenue', 'ProfitLoss', 'ProfitLossFromOperatingActivities', 'Assets', 'Liabilities',
        'CashFlowsFromUsedInOperatingActivities', 'PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities',
        'DividendsPaidClassifiedAsFinancingActivities', 'PaymentsForRepurchaseOfOwnShares'}


def build(snapshot, entity_id, expected_cik, *, quarantine_invalid=False):
    cik = str(int(expected_cik))
    if str(int(snapshot['cik'])) != cik or not entity_id:
        raise ValueError('SEC entity identity mismatch')
    output, rejected = {}, []
    fields = [(taxonomy, concept, field) for taxonomy, allowed in [('us-gaap', CONCEPTS), ('ifrs-full', IFRS)]
              for concept, field in sorted(snapshot['facts'].get(taxonomy, {}).items()) if concept in allowed]
    for taxonomy, concept, field in fields:
        for unit, rows in sorted(field['units'].items()):
            if not re.fullmatch(r'[A-Z]{3}', unit):
                continue
            for ordinal, row in enumerate(rows):
                accession = row.get('accn', '')
                if row.get('form') not in FORMS or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession):
                    continue
                pointer = f'/facts/{taxonomy}/{concept}/units/{unit}/{ordinal}'
                try:
                    start = date.fromisoformat(row['start']) if row.get('start') else None
                    end, filed = date.fromisoformat(row['end']), date.fromisoformat(row['filed'])
                    value = Decimal(str(row['val']))
                    if not value.is_finite() or (start and start > end) or end > filed:
                        raise ValueError('Invalid SEC fact')
                except (ValueError, KeyError, TypeError, ArithmeticError) as error:
                    if not quarantine_invalid:
                        raise ValueError('Invalid SEC fact') from error
                    rejected.append({'source_pointer': pointer, 'accession': accession,
                                     'concept': taxonomy + ':' + concept, 'currency': unit,
                                     'source_row': {key: str(value) if isinstance(value, Decimal) else value
                                                    for key, value in row.items()},
                                     'reason': 'invalid_value_or_reporting_dates'})
                    continue
                fact = {'company_id': entity_id, 'cik': cik.zfill(10), 'concept': taxonomy + ':' + concept,
                        'definition': field.get('description'), 'value': str(value), 'currency': unit,
                        'start': start.isoformat() if start else None, 'end': end.isoformat(),
                        'filed': filed.isoformat(), 'form': row['form'], 'accession': accession,
                        'source': f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.html",
                        'verification': 'structured_source_candidate'}
                key = json.dumps(fact, sort_keys=True)
                if key not in output:
                    output[key] = dict(fact, source_contexts=[])
                output[key]['source_contexts'].append({'pointer': pointer, 'fiscal_year': row.get('fy'),
                    'fiscal_period': row.get('fp'), 'frame': row.get('frame')})
    return {'schema': 'investedia.company-financial-evidence/v1', 'facts': [output[k] for k in sorted(output)],
            'rejected_facts': rejected}


def reconcile(snapshot, extracted):
    """Check every emitted fact against its original JSON row and identity."""
    pointers = 0
    for fact in extracted['facts']:
        if int(fact['cik']) != int(snapshot['cik']):
            raise ValueError('Extracted company identity mismatch')
        taxonomy, concept = fact['concept'].split(':', 1)
        field = snapshot['facts'][taxonomy][concept]
        if fact['definition'] != field.get('description'):
            raise ValueError('Accounting definition mismatch')
        for context in fact['source_contexts']:
            ordinal = int(context['pointer'].rsplit('/', 1)[-1])
            if context['pointer'] != f"/facts/{taxonomy}/{concept}/units/{fact['currency']}/{ordinal}":
                raise ValueError('Source pointer mismatch')
            row = field['units'][fact['currency']][ordinal]
            if (Decimal(fact['value']) != Decimal(str(row['val'])) or fact['start'] != row.get('start')
                    or fact['end'] != row['end'] or fact['filed'] != row['filed']
                    or fact['accession'] != row['accn'] or fact['form'] != row['form']):
                raise ValueError('Source fact reconciliation mismatch')
            if (context['fiscal_year'] != row.get('fy') or context['fiscal_period'] != row.get('fp')
                    or context['frame'] != row.get('frame')):
                raise ValueError('Fiscal source context mismatch')
            pointers += 1
    return {'facts_checked': len(extracted['facts']), 'source_rows_checked': pointers,
            'quarantined_rows': len(extracted['rejected_facts']),
            'scope': 'exact structured-source reconciliation; filing-level editorial review pending'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('company_id')
    parser.add_argument('cik')
    args = parser.parse_args()
    print(json.dumps(build(json.loads(args.snapshot.read_bytes(), parse_float=Decimal), args.company_id, args.cik)))
