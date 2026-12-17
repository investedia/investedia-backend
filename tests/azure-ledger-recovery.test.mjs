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
  db.prepare('INSERT INTO reservation(run,ceiling,reserved_microeur,allocation,automatic_model) VALUES (?,?,?,?,?)')
    .run('fixture/2/1',1000,1000,'unknown',model);
  const hold={run:'fixture/2/1',evidence_sha256:'a'.repeat(64),http_status:500};
  assert.equal(ledger.apply('POST /automatic/hold',hold,100).status,200);
  assert.equal(ledger.apply('POST /automatic/hold',hold,100).status,200);
  assert.equal(ledger.apply('POST /automatic/hold',{...hold,evidence_sha256:'b'.repeat(64)},100).status,409);
  const status=await ledger.apply('GET /admin/status',{},100).json();
  assert.equal(status.open_run,null);
  assert.equal(status.held_unknown_usage[0].reserved_microusd,1000);
  assert.equal(status.available_microusd,5500000-28-1000);
  db.prepare('INSERT INTO credit_snapshot VALUES (1,?,?,?,?,?)').run(10000000,1000000,25,100000,'fixture');
  db.prepare('INSERT INTO automation_policy VALUES (1,?,?,?)').run(model,1000,'a'.repeat(64));
  db.prepare("UPDATE reservation SET allocation='pilot' WHERE run='fixture/1/1'").run();
  ledger.configured=true;
  const next={run:'fixture/3/1',microusd:1000,model,evidence_sha256:'c'.repeat(64),packet_review_sha256:'d'.repeat(64)};
  assert.equal(ledger.apply('POST /automatic/reserve',next,100).status,201);
  assert.equal(ledger.apply('POST /automatic/reserve',{...next,run:'fixture/4/1'},100).status,409);
  db.close();
});
