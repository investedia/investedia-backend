import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

if (!process.env.PGLITE_MODULE) throw new Error('Supply the absolute path to the pinned PGlite module');
const { PGlite } = await import(pathToFileURL(resolve(process.env.PGLITE_MODULE)).href);
const a = '10000000-0000-4000-8000-000000000001';
const b = '10000000-0000-4000-8000-000000000002';
const db = await PGlite.create();
let restored;

async function as(database, role, identity, test, persist = false) {
  await database.exec('begin; set local role ' + role);
  try {
    await database.query("select set_config('request.jwt.claim.sub', $1, true)", [identity]);
    await test();
    await database.exec(persist ? 'commit' : 'rollback');
  } catch (error) {
    await database.exec('rollback');
    throw error;
  }
}

function denied(run) {
  return assert.rejects(run, failure => failure.code === '42501');
}

try {
  await db.exec(`
    create role anon;
    create role authenticated;
    create role service_role;
    create schema auth;
    create table auth.users (id uuid primary key);
    create function auth.uid() returns uuid language sql stable as
      'select nullif(current_setting(''request.jwt.claim.sub'', true), '''')::uuid';
    create function auth.jwt() returns jsonb language sql stable as
      'select jsonb_build_object(''email'',auth.uid()::text || ''@example.test'')';
    grant usage on schema auth to authenticated;
  `);
  const stages = [
    '../tools/january-stage-watchlists.sql',
    '../supabase/migrations/20261112_push_alerts.sql',
    '../supabase/migrations/20261112b_alerts_v2.sql'
  ];
  for (const stage of stages) await db.exec(await readFile(new URL(stage, import.meta.url), 'utf8'));
  // Model the hosted grant and a pre-existing, overly broad watchlist policy.
  await db.exec(`
    grant select, insert, update, delete on public.alert_contacts,public.smart_alerts to authenticated;
    grant select, insert, delete on public.push_subscriptions to authenticated;
    create policy old_watchlist_permissive on public.watchlists for all using (true) with check (true);
  `);
  const migration = new URL('../supabase/migrations/20261203_account_isolation.sql', import.meta.url);
  await db.exec(await readFile(migration, 'utf8'));
  await db.exec(await readFile(new URL('../tools/january-billing-storage.sql', import.meta.url),'utf8'));
  await db.query('insert into auth.users values ($1), ($2)', [a,b]);
  await db.query("insert into public.watchlists(user_id,items) values ($1, '[1]'), ($2, '[2]')", [a,b]);
  await db.query("insert into public.member_plans(user_id,plan) values ($1, 'free'), ($2, 'pro')", [a,b]);
  await db.query("insert into public.saved_articles(user_id,article_id) values ($1,'fixture-a'), ($2,'fixture-b')", [a,b]);
  await db.query("insert into billing_private.customer_bindings values ('fixture','customer-a',$1)",[a]);
  await db.exec("insert into billing_private.subscription_state(provider,subscription_id,customer_id,price_id,state,observed_at) values ('fixture','sub-a','customer-a','price-fixture','active',now())");
  await db.exec("insert into billing_private.processed_events(provider,event_id,received_digest,occurred_at) values ('fixture','event-a',repeat('0',64),now())");
  await assert.rejects(() => db.exec("insert into billing_private.processed_events(provider,event_id,received_digest,occurred_at) values ('fixture','event-a',repeat('0',64),now())"), error => error.code === '23505');

  await as(db, 'authenticated', a, async () => {
    assert.deepEqual((await db.query('select user_id from public.watchlists')).rows, [{user_id:a}]);
    assert.deepEqual((await db.query('select article_id from public.saved_articles')).rows, [{article_id:'fixture-a'}]);
    assert.deepEqual((await db.query('select plan from public.member_plans')).rows, [{plan:'free'}]);
    assert.equal((await db.query('delete from public.saved_articles where user_id=$1', [b])).affectedRows, 0);
    assert.equal((await db.query('update public.watchlists set items=\'[]\' where user_id=$1', [b])).affectedRows, 0);
    assert.equal((await db.query('update public.watchlists set items=\'[]\' where user_id=$1', [a])).affectedRows, 1);
    await db.query('insert into public.alert_contacts(user_id,email) values ($1,$2)', [a,a+'@example.test']);
    await db.query("insert into public.smart_alerts(user_id,type,channels) values ($1,'price','{push}')", [a]);
    assert.deepEqual((await db.query('select channels from public.smart_alerts')).rows, [{channels:['email']}]);
    await db.query("insert into public.push_subscriptions(endpoint,user_id,p256dh,auth) values ('https://example.test/a',$1,'fake','fake')",[a]);
  }, true);
  await as(db, 'authenticated', b, async () => {
    assert.deepEqual((await db.query('select user_id from public.watchlists')).rows, [{user_id:b}]);
    assert.deepEqual((await db.query('select article_id from public.saved_articles')).rows, [{article_id:'fixture-b'}]);
    for (const table of ['alert_contacts','smart_alerts','push_subscriptions']) {
      assert.deepEqual((await db.query('select user_id from public.' + table)).rows, []);
      assert.equal((await db.query('delete from public.' + table + ' where user_id=$1',[a])).affectedRows, 0);
    }
  });
  await as(db, 'authenticated', a, () => denied(() => db.query(
    "insert into public.saved_articles(user_id,article_id) values ($1,'denied')", [b])));
  await as(db, 'authenticated', a, () => denied(() => db.query(
    "update public.member_plans set plan='pro' where user_id=$1", [a])));
  await as(db, 'authenticated', a, () => denied(() => db.query('select public.member_plan($1)', [b])));
  await as(db, 'authenticated', a, () => denied(() => db.query('select * from billing_private.subscription_state')));
  await as(db, 'anon', '', () => denied(() => db.query('select * from public.watchlists')));

  const backup = await db.dumpDataDir('none');
  const checksum = createHash('sha256').update(Buffer.from(await backup.arrayBuffer())).digest('hex');
  restored = await PGlite.create({ loadDataDir: backup });
  assert.equal((await restored.query('select id from auth.users')).rows.length, 2);
  // Replay closure of synthetic A before restored account access is allowed.
  await restored.query('delete from auth.users where id=$1', [a]);
  for (const table of ['watchlists', 'saved_articles', 'member_plans']) {
    assert.deepEqual((await restored.query('select user_id from public.' + table)).rows, [{user_id:b}]);
  }
  for (const table of ['alert_contacts','smart_alerts','push_subscriptions','smart_alert_quota']) {
    assert.deepEqual((await restored.query('select user_id from public.' + table)).rows, []);
  }
  for (const table of ['customer_bindings','subscription_state']) {
    assert.deepEqual((await restored.query('select * from billing_private.' + table)).rows, []);
  }
  await as(restored, 'authenticated', a, async () => {
    assert.deepEqual((await restored.query('select user_id from public.watchlists')).rows, []);
  });
  console.log(JSON.stringify({ postgres: 'policy and recovery checks passed', restoredAccounts: 1, backupSha256: checksum }));
} finally {
  await restored?.close();
  await db.close();
}
