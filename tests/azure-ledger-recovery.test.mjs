import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import { AzureBudgetLedger } from '../workers/azure-budget-ledger/index.mjs';

test('lost response can replay exact usage and billing without a second charge', async () => {
  const db = new DatabaseSync(':memory:');
  const sql = { exec(query, ...args) {
    if (!args.length && query.includes(';')) {
      db.exec(query);
      return { toArray: () => [] };
    }
    const statement = db.prepare(query);
    if (/^\s*(SELECT|PRAGMA)\b/i.test(query)) {
      const rows = statement.all(...args);
      return { toArray: () => rows };
    }
    statement.run(...args);
    return { toArray: () => [] };
  } };
  const ledger = new AzureBudgetLedger({ storage: { sql } }, {});
  const run = 'fixture/1/1', model = 'gpt-4.1-nano-2025-04-14';
  db.prepare('INSERT INTO reservation(run,ceiling,reserved_microeur,allocation,automatic_model) VALUES (?,?,?,?,?)')
    .run(run,1000,1000,'fixture',model);
  const usage = { run, model, input_tokens: 120, output_tokens: 40, known_calls: 2 };
  const receipt = { run, billed_microusd: 28, billed_microeur: 25, evidence: 'fixture receipt' };
  const complete = payload => ledger.apply('POST /automatic/complete', payload, 100);
  const settle = payload => ledger.apply('POST /admin/settle', payload, 100);
  assert.equal(complete(usage).status, 200);
  assert.equal(complete(usage).status, 200);
  assert.equal(settle(receipt).status, 200);
  assert.equal(complete(usage).status, 200);
  assert.equal(settle(receipt).status, 200);
  assert.equal(settle({ ...receipt, billed_microusd: 0 }).status, 409);
  assert.equal(complete({ ...usage, known_calls: 1 }).status, 409);
  assert.equal(db.prepare('SELECT SUM(billed) AS total FROM reservation').get().total, 28);
  db.close();
});
