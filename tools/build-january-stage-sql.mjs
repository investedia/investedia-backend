import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';

const stages = [
  './january-stage-watchlists.sql',
  '../supabase/migrations/20261112_push_alerts.sql',
  '../supabase/migrations/20261112b_alerts_v2.sql',
  '../supabase/migrations/20261203_account_isolation.sql'
];
assert.ok(process.argv[2], 'Supply a new output SQL file');
const files = await Promise.all(stages.map(stage => readFile(new URL(stage, import.meta.url), 'utf8')));
const inner = source => source.replace(/^begin;\r?\n/im, '').replace(/^commit;\s*$/im, '');
const guard = `
do $stage_guard$
begin
  if to_regclass('auth.users') is null then raise exception 'Supabase Auth schema missing'; end if;
  if exists (select 1 from auth.users) then raise exception 'Use a fresh synthetic staging project with no auth users'; end if;
  if to_regclass('public.watchlists') is not null or to_regclass('public.member_plans') is not null
    or to_regclass('public.push_subscriptions') is not null or to_regclass('public.saved_articles') is not null
    then raise exception 'Existing account tables found. Review this staging project manually'; end if;
end
$stage_guard$;
`;
const sql = '-- Review and apply only in the approved empty synthetic staging project.\n' +
  'begin;\n' + guard + files.map(inner).join('\n\n') + '\ncommit;\n';
await writeFile(resolve(process.argv[2]), sql, {flag:'wx'});
console.log('Wrote the transaction-wrapped staging SQL. No database was contacted.');
