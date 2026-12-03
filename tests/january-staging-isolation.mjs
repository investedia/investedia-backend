import assert from 'node:assert/strict';

// Supply pre-created synthetic users. Never print tokens or run against a live project.
const env = process.env;
const origin = new URL(env.INV_STAGE_URL);
const expected = new URL(env.INV_STAGE_APPROVED_ORIGIN);
const production = new URL(env.INV_PRODUCTION_ORIGIN);
assert.equal(origin.origin, expected.origin);
assert.notEqual(origin.origin, production.origin);
assert.ok(origin.protocol === 'https:' || origin.hostname === '127.0.0.1');
const key = env.INV_STAGE_PUBLIC_KEY;
assert.ok(key);

async function request(path, token, options = {}) {
  const response = await fetch(new URL(path, origin), {
    ...options,
    redirect: 'error',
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
  assert.equal(login.data.user.email, email);
  return { id: login.data.user.id, token: login.data.access_token };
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
  assert.deepEqual((await request('/rest/v1/member_plans?user_id=eq.' + a.id, b.token)).data, []);
  console.log('Anonymous denial, own save/read and cross-account isolation passed.');
} finally {
  const paths = [query, deniedQuery, ...(watchCreated ? [watchQuery] : [])];
  const cleanup = await Promise.all(paths.map(path => request(path, a.token, { method: 'DELETE' })));
  assert.ok(cleanup.every(result => result.status === 204), 'Clean up synthetic fixtures with account A');
}
