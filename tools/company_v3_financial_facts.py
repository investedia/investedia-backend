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


def build(snapshot, entity_id, expected_cik):
    cik = str(int(expected_cik))
    if str(int(snapshot['cik'])) != cik or not entity_id:
        raise ValueError('SEC entity identity mismatch')
    output = {}
    fields = [(taxonomy, concept, field) for taxonomy, allowed in [('us-gaap', CONCEPTS), ('ifrs-full', IFRS)]
              for concept, field in sorted(snapshot['facts'].get(taxonomy, {}).items()) if concept in allowed]
    for taxonomy, concept, field in fields:
        for unit, rows in sorted(field['units'].items()):
            if not re.fullmatch(r'[A-Z]{3}', unit):
                continue
            for row in rows:
                accession = row.get('accn', '')
                if row.get('form') not in FORMS or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession):
                    continue
                start = date.fromisoformat(row['start']) if row.get('start') else None
                end, filed = date.fromisoformat(row['end']), date.fromisoformat(row['filed'])
                value = Decimal(str(row['val']))
                if not value.is_finite() or (start and start > end) or end > filed:
                    raise ValueError('Invalid SEC fact')
                fact = {'company_id': entity_id, 'cik': cik.zfill(10), 'concept': taxonomy + ':' + concept,
                        'definition': field.get('description'), 'value': str(value), 'currency': unit,
                        'start': start.isoformat() if start else None, 'end': end.isoformat(),
                        'filed': filed.isoformat(), 'form': row['form'], 'accession': accession,
                        'source': f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.html",
                        'verification': 'structured_source_candidate'}
                output[json.dumps(fact, sort_keys=True)] = fact
    return {'schema': 'investedia.company-financial-evidence/v1', 'facts': [output[k] for k in sorted(output)]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('company_id')
    parser.add_argument('cik')
    args = parser.parse_args()
    print(json.dumps(build(json.loads(args.snapshot.read_bytes(), parse_float=Decimal), args.company_id, args.cik)))
