import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// Smoke rehearsal with generated data only. No Supabase, Cloudflare or provider access.
const dir = await mkdtemp(join(tmpdir(), 'investedia-rehearsal-'));
const checksum = bytes => createHash('sha256').update(bytes).digest('hex');
try {
  const accountBackup = { accounts: ['fixture-a', 'fixture-b'],
    watchlists: [{ owner: 'fixture-a', items: ['A'] }, { owner: 'fixture-b', items: ['B'] }] };
  const deletionLedger = new Set(['fixture-a']);
  const restored = Object.fromEntries(Object.entries(accountBackup).map(([table, rows]) =>
    [table, rows.filter(row => !deletionLedger.has(typeof row === 'string' ? row : row.owner))]));
  assert.deepEqual(restored.accounts, ['fixture-b']);
  assert.deepEqual(restored.watchlists, [{ owner: 'fixture-b', items: ['B'] }]);
  const knownGood = Buffer.from(JSON.stringify({ schema: 'rehearsal.snapshot.v1', published: true }));
  const pointer = join(dir, 'pointer.json');
  const retained = join(dir, 'known-good.json');
  await writeFile(retained, knownGood);
  const expected = checksum(knownGood);
  const promote = async bytes => {
    if (checksum(bytes) !== expected) return false;
    await writeFile(pointer, expected);
    return true;
  };
  assert.equal(await promote(Buffer.from('corrupt')), false);
  assert.equal(await promote(await readFile(retained)), true);
  assert.equal(await readFile(pointer, 'utf8'), expected);
  console.log('Fixture recovery passed: deletion replay retained only account B; corrupt snapshot rejected and verified snapshot selected.');
} finally {
  await rm(dir, { recursive: true, force: true });
}
