import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';

// Supply pre-created synthetic users. Never print tokens or run against a live project.
const env = process.env;
const origin = new URL(env.INV_STAGE_URL);
const expected = new URL(env.INV_STAGE_APPROVED_ORIGIN);
const production = new URL(env.INV_PRODUCTION_ORIGIN);
assert.equal(origin.origin, expected.origin);
assert.notEqual(origin.origin, production.origin);
assert.equal(env.INV_STAGE_SYNTHETIC_ACCOUNTS, 'confirmed', 'Explicitly confirm disposable staging accounts');
assert.ok(origin.protocol === 'https:' && origin.pathname === '/' && !origin.username &&
  !origin.password && !origin.search && !origin.hash &&
  /^[a-z0-9]+\.supabase\.co$/.test(origin.hostname) &&
  origin.hostname !== 'lfjyoeusblhfpmgwbrhj.supabase.co', 'Expected a separate hosted Supabase project');
const key = env.INV_STAGE_PUBLIC_KEY;
assert.ok(/^sb_publishable_[a-z0-9_-]+$/i.test(key || ''), 'Supply a staging publishable key');

async function request(path, token, options = {}) {
  const response = await fetch(new URL(path, origin), {
    ...options,
    redirect: 'error',
    signal: AbortSignal.timeout(15000),
    headers: {
      apikey: key, 'Content-Type': 'application/json',
      ...(token ? { Authorization: 'Bearer ' + token } : {}), ...options.headers
    }
  });
  return { status: response.status, data: await response.json().catch(() => null) };
}

async function account(label) {
  const email = env['INV_STAGE_' + label + '_EMAIL'];
  const password = env['INV_STAGE_' + label + '_PASSWORD'];
  assert.ok(email && password);
  const login = await request('/auth/v1/token?grant_type=password', null, {
    method: 'POST', body: JSON.stringify({ email, password })
  });
  assert.equal(login.status, 200);
  assert.ok(login.data?.user?.email?.toLowerCase() === email.toLowerCase(), 'Test account identity mismatch');
  return { id: login.data.user.id, token: login.data.access_token,
    refreshToken: login.data.refresh_token, expiresIn: login.data.expires_in };
}

const settings = await request('/auth/v1/settings', null);
assert.equal(settings.status, 200);
assert.equal(settings.data?.disable_signup, true, 'Keep self-service registration disabled in hosted staging');
if (process.argv.includes('--require-google')) {
  assert.equal(settings.data?.external?.google,true, 'Configure the isolated Google test client first');
}

if (process.argv.includes('--verify-expiry')) {
  const session = await account('B');
  assert.ok(session.expiresIn >= 300 && session.expiresIn <= 360,
    'Configure a 300–360 second access-token lifetime in the staging project first');
  assert.equal((await request('/auth/v1/user', session.token)).status, 200);
  // Allow for JWT clock skew without using a forged or modified token.
  await delay((session.expiresIn + 70) * 1000);
  assert.ok([401,403].includes((await request('/auth/v1/user', session.token)).status),
    'The original staging token must be rejected after expiry');
  const refresh = await request('/auth/v1/token?grant_type=refresh_token', null, {
    method:'POST', body:JSON.stringify({refresh_token:session.refreshToken})
  });
  assert.equal(refresh.status, 200);
  assert.ok(refresh.data?.user?.id === session.id && refresh.data?.access_token !== session.token);
  const logout = await request('/auth/v1/logout?scope=local', refresh.data.access_token, {method:'POST'});
  assert.ok([200,204].includes(logout.status));
  const retry = await request('/auth/v1/token?grant_type=refresh_token', null, {
    method:'POST', body:JSON.stringify({refresh_token:refresh.data.refresh_token})
  });
  assert.ok([400,401,403].includes(retry.status), 'The signed-out refresh token must be rejected');
  console.log('Hosted access-token expiry, refresh and sign-out revocation passed.');
}

const a = await account('A');
const b = await account('B');
assert.notEqual(a.id, b.id);
const anonymous = await request('/rest/v1/saved_articles?select=article_id', null);
assert.ok([401, 403].includes(anonymous.status));
const article = 'staging-fixture-' + crypto.randomUUID();
const query = '/rest/v1/saved_articles?article_id=eq.' + article;
const deniedQuery = '/rest/v1/saved_articles?article_id=eq.' + article + '-denied';
const watchQuery = '/rest/v1/watchlists?user_id=eq.' + a.id;
assert.deepEqual((await request(watchQuery, a.token)).data, [], 'Use a fresh synthetic account A');
let watchCreated = false;
try {
  const own = await request('/rest/v1/saved_articles', a.token, {
    method: 'POST', body: JSON.stringify({ user_id: a.id, article_id: article })
  });
  assert.equal(own.status, 201);
  assert.equal((await request(query, a.token)).data.length, 1);
  assert.deepEqual((await request(query, b.token)).data, []);
  const cross = await request('/rest/v1/saved_articles', b.token, {
    method: 'POST', body: JSON.stringify({ user_id: a.id, article_id: article + '-denied' })
  });
  assert.equal(cross.status, 403);
  const watch = await request('/rest/v1/watchlists', a.token, {
    method: 'POST', body: JSON.stringify({ user_id: a.id, items: { a: [], c: [] } })
  });
  watchCreated = watch.status === 201;
  assert.ok(watchCreated);
  assert.equal((await request(watchQuery, a.token)).data.length, 1);
  const visible = await request(watchQuery, b.token);
  assert.equal(visible.status, 200);
  assert.deepEqual(visible.data, []);
  const savedWatch = { a: [{ src:'site', s:'Synthetic' }], c: [] };
  const update = await request(watchQuery, a.token, {
    method:'PATCH', body:JSON.stringify({items:savedWatch})
  });
  assert.equal(update.status, 204);
  const otherSessionForA = await account('A');
  assert.deepEqual((await request(watchQuery,otherSessionForA.token)).data[0]?.items,savedWatch);
  assert.deepEqual((await request('/rest/v1/member_plans?user_id=eq.' + a.id, b.token)).data, []);
  const contactPath = '/rest/v1/alert_contacts?user_id=eq.' + a.id;
  const existing = await request(contactPath,a.token);
  assert.equal(existing.status,200);
  assert.deepEqual(existing.data,[],'Use a fixture with no pre-existing alert contact');
  const contact = await request('/rest/v1/alert_contacts',a.token,{
    method:'POST', body:JSON.stringify({user_id:a.id,email:env.INV_STAGE_A_EMAIL,alerts_on:false})
  });
  assert.equal(contact.status,201);
  try {
    const ownContact = await request(contactPath + '&select=alerts_on',a.token);
    const otherContact = await request(contactPath + '&select=alerts_on',b.token);
    assert.deepEqual(ownContact.data,[{alerts_on:false}]);
    assert.deepEqual(otherContact.data,[]);
  } finally {
    assert.equal((await request(contactPath,a.token,{method:'DELETE'})).status,204);
  }
  console.log('Anonymous denial, own save/read, two-session watchlist and alert isolation passed.');
} finally {
  const paths = [query, deniedQuery, ...(watchCreated ? [watchQuery] : [])];
  const cleanup = await Promise.all(paths.map(path => request(path, a.token, { method: 'DELETE' })));
  assert.ok(cleanup.every(result => result.status === 204), 'Clean up synthetic fixtures with account A');
}
