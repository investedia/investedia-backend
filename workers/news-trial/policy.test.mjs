import test from "node:test";
import { gzipSync } from "node:zlib";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { destination, egress, route, trialTier, trialJob, safeDiagnostic } from "./policy.mjs";

test("egress rejects production, secrets in URLs, non-HTTPS and all non-Gemini writes", () => {
  for (const url of ["https://api.investedia.com/v1/news/ingest", "https://127.0.0.1/", "http://www.ecb.europa.eu/",
    "https://www.ecb.europa.eu:8443/", "https://user:pass@www.ecb.europa.eu/", "https://www.ecb.europa.eu.evil.invalid/"])
    assert.equal(destination(url, "GET"), null);
  assert.equal(destination("https://www.ecb.europa.eu/rss", "POST"), null);
  assert.equal(destination("https://generativelanguage.googleapis.com/v1beta/models/flash:generateContent?key=x", "POST"), null);
  assert.equal(destination("https://www.ecb.europa.eu/rss", "GET"), "source");
});
test("redirects cannot escape allowlist, publisher requests receive no credentials", async () => {
  let calls = 0;
  const response = await egress(new Request("https://www.ecb.europa.eu/rss", { headers: { Authorization: "private", "x-goog-api-key": "private" } }),
    "test-key", true, async (url, init) => {
      calls++;
      assert.equal(init.headers.get("Authorization"), null);
      assert.equal(init.headers.get("x-goog-api-key"), null);
      assert.equal(init.redirect, "manual");
      return new Response(null, { status: 302, headers: { location: "https://api.investedia.com/" } });
    });
  assert.equal(response.status, 403);
  assert.equal(calls, 1);
});
test("only Gemini receives the proxy key; errors never echo upstream details", async () => {
  const response = await egress(new Request("https://generativelanguage.googleapis.com/v1beta/models/flash:generateContent", { method: "POST", body: "{}" }),
    "test-key", true, async (url, init) => {
      assert.equal(init.headers.get("x-goog-api-key"), "test-key");
      return new Response("sensitive upstream details", { status: 400 });
    });
  assert.equal(response.status, 400);
  assert.equal(await response.text(), "Trial upstream failed");
});
test("disabled egress and unauthenticated/default-disabled routes make no binding calls", async () => {
  const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "false" };
  assert.equal((await egress(new Request("https://www.ecb.europa.eu/"), "test-key", false, () => { throw Error("must not fetch"); })).status, 403);
  assert.equal((await route(new Request("https://trial/run", { method: "POST" }), env)).status, 401);
  assert.equal((await route(new Request("https://trial/run", { method: "POST", headers: { Authorization: "Bearer test-token" } }), env)).status, 409);
  assert.equal((await route(new Request("https://trial/run", { method: "POST", headers: { Authorization: "Bearer undefined" } }), {})).status, 401);
});

import { NewsTrial } from "../../tests/news_bindings.mjs";
function pendingWrites(b) {
  assert.match(b.puts[0], /^trial\/pending\/[a-f0-9-]{36}\/bundle$/);
  return [b.puts[0], "trial/pending/current.json"];
}
function bindings(fail = false, articles = []) {
  const puts = [], starts = [];
  const c = { running: false, images: { base: "image" },
    start(options) { starts.push(options); this.running = true; },
    async setInactivityTimeout() {}, async interceptAllOutboundHttp() {}, async interceptOutboundHttps(host) { assert.equal(host, "*"); },
    getTcpPort() { return { fetch: async url => {
      if (url.endsWith("/health")) return new Response();
      if (new URL(url).pathname === "/library") { const cursor = Number(new URL(url).searchParams.get("cursor")); return Response.json({ articles: articles.slice(cursor, cursor + 10), next: Math.min(cursor + 10, articles.length), total: articles.length }); }
      if (fail) return new Response("failed", { status: 422 });
      const u = new URL(url);
      const summary = u.searchParams.get("job") && u.searchParams.get("job") !== "news" ? { trial: true, job: u.searchParams.get("job"), library_articles: articles.length } : { trial: true, finished_at: new Date().toISOString(), tier: u.searchParams.get("tier") || "priority", library_articles: articles.length };
      return new Response(gzipSync(JSON.stringify({ files: {}, summary })), { headers: { "X-Trial-Summary": JSON.stringify(summary) } });
    } }; },
    async destroy() { this.running = false; } };
  const env = { TRIAL_ENABLED: "true", GEMINI_API_KEY: "test-key", TRIAL_STORE: {
    get: async name => name.endsWith("seed.json.gz") ? { size: 2, arrayBuffer: async () => new TextEncoder().encode("{}") } : null,
    put: async (name, value) => puts.push(name), delete: async () => {},
  } };
  return { instance: new NewsTrial({ container: c, exports: { TrialEgress: () => ({}) } }, env), c, puts, starts, env };
}
test("successful trial stores only isolated artifacts and stops the container", async () => {
  const b = bindings();
  assert.equal((await b.instance.fetch()).status, 200);
  assert.deepEqual(b.puts, [...pendingWrites(b), "trial/latest.json.gz", "trial/state.json.gz"]);
  assert.equal(b.starts[0].enableInternet, false);
  assert.equal(b.starts[0].env, undefined);
  assert.equal(b.c.running, false);
});
test("producer failure retains previous state and always stops container", async () => {
  const b = bindings(true);
  assert.equal((await b.instance.fetch()).status, 502);
  assert.deepEqual(b.puts, []);
  assert.equal(b.c.running, false);
});
test("overlapping requests cannot start a second container", async () => {
  const b = bindings();
  const first = b.instance.fetch();
  assert.equal((await b.instance.fetch()).status, 409);
  await first;
  assert.equal(b.starts.length, 1);
});

test("malformed compressed output or summary never advances state", async () => {
  for (const [body, header] of [["not gzip", '{"trial":true}'], [gzipSync("{}"), "invalid JSON"], [gzipSync("{}"), "x".repeat(4097)]]) {
    const b = bindings();
    b.c.getTcpPort = () => ({ fetch: async url => url.endsWith("/health") ? new Response() : new Response(body, { headers: { "X-Trial-Summary": header } }) });
    assert.equal((await b.instance.fetch()).status, 502);
    assert.deepEqual(b.puts, []);
    assert.equal(b.c.running, false);
  }
});

test("only the two fixed news tiers can reach a container", async () => {
  assert.equal(trialTier(new Request("https://trial/run")), "priority");
  assert.equal(trialTier(new Request("https://trial/run?tier=broad")), "broad");
  assert.equal(trialTier(new Request("https://trial/run?tier=../../other")), null);
  assert.equal(trialTier(new Request("https://trial/run?tier=priority&tier=broad")), null);
  let target;
  const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "true", GEMINI_API_KEY: "test-key", TRIAL_CONTAINER: {
    getByName: name => { assert.equal(name, "priority-trial"); return { fetch: async url => { target = url; return new Response(); } }; },
  } };
  const headers = { Authorization: "Bearer test-token" };
  assert.equal((await route(new Request("https://trial/run?tier=bad", { method: "POST", headers }), env)).status, 400);
  await route(new Request("https://trial/run?tier=broad", { method: "POST", headers }), env);
  assert.equal(target, "http://trial/run?tier=broad&job=news");
});
test("legacy HTTP feed requests are upgraded to HTTPS without opening arbitrary HTTP access", async () => {
  let target;
  const response = await egress(new Request("http://www.ecb.europa.eu/rss"), "test-key", true, async url => { target = url; return new Response("ok"); });
  assert.equal(response.status, 200);
  assert.equal(target, "https://www.ecb.europa.eu/rss");
  assert.equal((await egress(new Request("http://127.0.0.1/"), "test-key", true)).status, 403);
});
test("failure reports only a controlled stage and stops the container", async () => {
  const b = bindings(true);
  const response = await b.instance.fetch(new Request("http://trial/run?tier=broad"));
  assert.deepEqual(await response.json(), { error: "trial_failed", stage: "producer", tier: "broad", production_untouched: true });
  assert.deepEqual(b.puts, []);
});

test("calendar uses separate storage and a separate container without a Gemini key", async () => {
  assert.equal(trialJob(new Request("https://trial/run?job=calendar")), "calendar");
  assert.equal(trialJob(new Request("https://trial/run?job=../../other")), null);
  assert.equal(trialJob(new Request("https://trial/run?job=calendar&job=news")), null);
  let target;
  const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "true", TRIAL_CONTAINER: {
    getByName: name => { assert.equal(name, "calendar-trial"); return { fetch: async url => { target=url; return new Response(); } }; },
  } };
  const response = await route(new Request("https://trial/run?job=calendar", { method: "POST", headers: { Authorization: "Bearer test-token" } }), env);
  assert.equal(response.status, 200);
  assert.equal(target, "http://trial/run?tier=priority&job=calendar");
  const b=bindings(); await b.instance.fetch(new Request("http://trial/run?job=calendar"));
  assert.deepEqual(b.puts, ["trial/calendar/latest.json.gz", "trial/calendar/state.json.gz"]);
});
test("FRED gets only its own key and redirects cannot carry it elsewhere", async () => {
  let calls=0;
  const response = await egress(new Request("https://api.stlouisfed.org/fred/releases/dates?api_key=trial-proxy&file_type=json"), "", true,
    async (url, init) => { calls++; assert.equal(new URL(url).searchParams.get("api_key"), "a".repeat(32)); assert.equal(init.headers.get("x-goog-api-key"), null); return new Response(null,{status:302,headers:{location:"https://www.ecb.europa.eu/"}}); }, "a".repeat(32));
  assert.equal(response.status,502);assert.equal(calls,1);
  assert.equal(destination("https://api.stlouisfed.org/fred/series/observations", "POST"),null);
  assert.equal(destination("https://api.stlouisfed.org/private", "GET"),null);
});
test("diagnostics expose only bounded counters, booleans and HTTP codes", () => {
  const value={fetched:10,candidates:2,failed_source_count:1,gemini_ok:false,http_statuses:[429,401,"key",999],raw_key:"do-not-expose"};
  assert.deepEqual(safeDiagnostic(value),{fetched:10,candidates:2,failed_source_count:1,gemini_ok:false,http_statuses:[429,401]});
  assert.equal(safeDiagnostic({...value,fetched:-1}),null);
});

test("a result for another job cannot overwrite calendar state", async () => {
  const b=bindings();
  b.c.getTcpPort=()=>({fetch:async url=>url.endsWith("/health")?new Response():new Response(gzipSync("{}"),{headers:{"X-Trial-Summary":JSON.stringify({trial:true,tier:"priority"})}})});
  assert.equal((await b.instance.fetch(new Request("http://trial/run?job=calendar"))).status,502);
  assert.deepEqual(b.puts,[]);
});

test("FRED errors return fixed reasons without provider bodies or key values", async () => {
  const key = "a".repeat(32);
  const cases = [[400, "The value for variable api_key is not registered: " + key, "key_rejected"],
    [400, "Invalid realtime_end", "request_parameters"], [429, key, "rate_limited"], [503, key, "upstream_unavailable"], [400, key, "request_rejected"]];
  for (const [status, message, reason] of cases) {
    const response = await egress(new Request("https://api.stlouisfed.org/fred/releases/dates"), "", true,
      async () => Response.json({ error_message: message }, { status }), key);
    const body = await response.text(); assert.deepEqual(JSON.parse(body), { trial_fred_reason: reason }); assert.equal(body.includes(key), false);
  }
});
test("FRED key format fails before network and surrounding whitespace is normalized", async () => {
  let calls=0;
  const upstream=async url=>{calls++;assert.equal(new URL(url).searchParams.get("api_key"),"a".repeat(32));return Response.json({ok:true});};
  const bad=await egress(new Request("https://api.stlouisfed.org/fred/releases/dates"),"",true,upstream,"not-a-key");
  assert.deepEqual(await bad.json(),{trial_fred_reason:"key_format"});assert.equal(calls,0);
  assert.equal((await egress(new Request("https://api.stlouisfed.org/fred/releases/dates"),"",true,upstream,"  "+"a".repeat(32)+"\n")).status,200);
  assert.equal(calls,1);
});

test("malformed or oversized provider errors stay generic and bounded", async () => {
  for (const raw of ["not JSON", JSON.stringify({error_message:"x".repeat(20000)})]) {
    const response=await egress(new Request("https://api.stlouisfed.org/fred/releases/dates"),"",true,async()=>new Response(raw,{status:400}),"a".repeat(32));
    assert.deepEqual(await response.json(),{trial_fred_reason:"request_rejected"});
  }
});


test("data jobs use independent state without requiring AI credentials", async () => {
  for (const job of ["markets", "fx", "economy-history", "country-basics"]) {
    const b = bindings();
    delete b.instance.env.GEMINI_API_KEY;
    assert.equal((await b.instance.fetch(new Request(`https://trial/run?job=${job}`))).status, 200);
    assert.deepEqual(b.puts, [`trial/${job}/latest.json.gz`, `trial/${job}/state.json.gz`]);
    assert.equal(b.c.running, false);
    let name;
    const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "true", TRIAL_CONTAINER: {
      getByName: value => { name = value; return { fetch: async () => new Response() }; },
    } };
    assert.equal((await route(new Request(`https://trial/run?job=${job}`, { method: "POST", headers: { Authorization: "Bearer test-token" } }), env)).status, 200);
    assert.equal(name, `${job}-trial`);
  }
});
test("data providers allow only fixed read-only API paths and receive no credentials", async () => {
  for (const url of ["https://api.worldbank.org/v2/country/all/indicator/NY.GDP.MKTP.CD?format=json", "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?range=1mo&interval=1d"]) {
    assert.equal(destination(url, "GET"), "source");
    assert.equal(destination(url, "POST"), null);
    const response = await egress(new Request(url, { headers: { Authorization: "private" } }), "", true, async (target, init) => {
      assert.equal(init.headers.get("Authorization"), null);
      assert.equal(init.headers.get("x-goog-api-key"), null);
      return new Response("ok");
    });
    assert.equal(response.status, 200);
  }
  for (const url of ["https://api.worldbank.org/admin", "https://query1.finance.yahoo.com/account", "https://query2.finance.yahoo.com/v8/finance/chart/x"])
    assert.equal(destination(url, "GET"), null);
});


test("library export failure keeps the previous producer state and stops the container", async () => {
  const b = bindings();
  b.c.getTcpPort = () => ({ fetch: async url => {
    const path = new URL(url).pathname;
    if (path === "/health") return new Response();
    if (path === "/library") return new Response("unavailable", { status: 500 });
    const summary = { trial: true, finished_at: new Date().toISOString(), tier: "priority", library_articles: 1 };
    return new Response(gzipSync("{}"), { headers: { "X-Trial-Summary": JSON.stringify(summary) } });
  } });
  const response = await b.instance.fetch();
  assert.equal(response.status, 502);
  assert.equal((await response.json()).stage, "library");
  assert.deepEqual(b.puts, pendingWrites(b));
  assert.equal(b.c.running, false);
});

test("saved library transfer requires no AI key and shares the news lock", async () => {
  const b = bindings(); delete b.instance.env.GEMINI_API_KEY;
  assert.equal((await b.instance.fetch(new Request("https://trial/run?job=library"))).status, 200);
  assert.deepEqual(b.puts, ["trial/library/latest.json.gz", "trial/library/state.json.gz"]);
  let lock;
  const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "true", TRIAL_CONTAINER: {
    getByName: name => { lock = name; return { fetch: async () => new Response() }; },
  } };
  const response = await route(new Request("https://trial/run?job=library", { method: "POST", headers: { Authorization: "Bearer test-token" } }), env);
  assert.equal(response.status, 200); assert.equal(lock, "priority-trial");
});


test("article pages reacquire container ports after a closed producer response", async () => {
  const b = bindings();
  const rows = JSON.parse(await readFile(new URL("../../assets/globe/news-live.json", import.meta.url), "utf8")).stories.slice(0, 2);
  let handles = 0;
  b.instance.env.TRIAL_STORE.head = async () => null;
  b.c.getTcpPort = () => {
    handles++; let closed = false;
    return { fetch: async url => {
      const u = new URL(url);
      if (u.pathname === "/health") return new Response();
      if (closed) throw new Error("Network connection lost");
      closed = true;
      if (u.pathname === "/run") {
        const summary = { trial: true, finished_at: new Date().toISOString(), tier: "priority", library_articles: rows.length };
        return new Response(gzipSync("{}"), { headers: { "X-Trial-Summary": JSON.stringify(summary) } });
      }
      const cursor = Number(u.searchParams.get("cursor"));
      return Response.json({ articles: [rows[cursor]], next: cursor + 1, total: rows.length });
    } };
  };
  assert.equal((await b.instance.fetch()).status, 200);
  assert.equal(handles, 4);
  assert.deepEqual(b.puts, [...pendingWrites(b), ...rows.map(row => `trial/library/articles/${row.id}.json`), "trial/latest.json.gz", "trial/state.json.gz"]);
  assert.equal(b.c.running, false);
});


test("publication requires its separate flag and bearer authentication", async () => {
  const b = bindings();
  assert.equal((await b.instance.fetch(new Request("http://trial/publish-library"))).status, 409);
  const request = new Request("https://trial/publish-library", { method: "POST", headers: { Authorization: "Bearer test-token" } });
  const env = { TRIAL_TOKEN: "test-token", TRIAL_ENABLED: "false" };
  assert.equal((await route(request, env)).status, 409);
  assert.equal((await route(new Request("https://trial/publish-library", { method: "POST" }), { ...env, PUBLISH_LIBRARY_ENABLED: "true" })).status, 401);
  let target;
  env.PUBLISH_LIBRARY_ENABLED = "true";
  env.TRIAL_CONTAINER = { getByName: name => { assert.equal(name, "priority-trial"); return { fetch: async (url, init) => { target = [url, init.method]; return new Response(); } }; } };
  assert.equal((await route(request, env)).status, 200);
  assert.deepEqual(target, ["http://trial/publish-library", "POST"]);
});
test("publication checkpoints completed pages, preserves bytes and starts no container", async () => {
  const b = bindings();
  b.instance.env.PUBLISH_LIBRARY_ENABLED = "true"; b.instance.env.TRIAL_ENABLED = "false";
  const rows = JSON.parse(await readFile(new URL("../../assets/globe/news-live.json", import.meta.url), "utf8")).stories.slice(0, 2);
  const objects = new Map(rows.map(row => [`trial/library/articles/${row.id}.json`, JSON.stringify(row)]));
  const checkpoints = new Map();
  b.instance.ctx.storage = { get: async key => checkpoints.get(key), put: async (key, value) => checkpoints.set(key, value), delete: async key => checkpoints.delete(key) };
  b.instance.env.TRIAL_STORE = {
    head: async key => objects.has(key) ? {} : null,
    get: async key => objects.has(key) ? { size: objects.get(key).length, text: async () => objects.get(key) } : null,
    put: async (key, value) => objects.set(key, value),
    list: async options => { const row = rows[options.cursor ? 1 : 0]; return { objects: [{ key: `trial/library/articles/${row.id}.json`, size: 1 }], truncated: !options.cursor, cursor: options.cursor ? undefined : "next-page" }; },
  };
  const request = new Request("http://trial/publish-library", { method: "POST" });
  const first = b.instance.fetch(request);
  assert.equal((await b.instance.fetch(request)).status, 409);
  assert.deepEqual(await (await first).json(), { examined: 1, written: 1, done: false });
  assert.equal(checkpoints.get("library:publish:cursor"), "next-page");
  assert.deepEqual(await (await b.instance.fetch(request)).json(), { examined: 1, written: 1, done: true });
  assert.equal(checkpoints.size, 0);
  for (const row of rows) assert.equal(objects.get(`published/library/articles/${row.id}.json`), JSON.stringify(row));
  assert.equal((await (await b.instance.fetch(request)).json()).written, 0);
  assert.equal((await (await b.instance.fetch(request)).json()).written, 0);
  assert.equal(b.starts.length, 0); assert.equal(b.instance.busy, false);
});
test("failed publication retains its checkpoint and returns no raw exception", async () => {
  const b = bindings(); b.instance.env.PUBLISH_LIBRARY_ENABLED = "true";
  const changes = [];
  b.instance.ctx.storage = { get: async () => "saved-checkpoint", put: async (...args) => changes.push(args), delete: async (...args) => changes.push(args) };
  b.instance.env.TRIAL_STORE.list = async () => { throw Error("private provider response"); };
  const response = await b.instance.fetch(new Request("http://trial/publish-library", { method: "POST" }));
  assert.equal(response.status, 502);
  assert.deepEqual(await response.json(), { error: "article_publication_failed", existing_articles_preserved: true });
  assert.deepEqual(changes, []); assert.equal(b.starts.length, 0); assert.equal(b.instance.busy, false);
});

test("enabled news publication uses the validated saved copy before advancing state", async () => {
  const rows = JSON.parse(await readFile(new URL("../../assets/globe/news-live.json", import.meta.url), "utf8")).stories.slice(0, 2);
  const b = bindings(false, rows), objects = new Map();
  b.instance.env.PUBLISH_LIBRARY_ENABLED = "true";
  b.instance.env.TRIAL_STORE.head = async key => objects.has(key) ? {} : null;
  b.instance.env.TRIAL_STORE.get = async key => key.endsWith("seed.json.gz") ? { size: 2, arrayBuffer: async () => new TextEncoder().encode("{}") }
    : objects.has(key) ? { size: new TextEncoder().encode(objects.get(key)).length, text: async () => objects.get(key) } : null;
  b.instance.env.TRIAL_STORE.put = async (key, value) => { objects.set(key, value); b.puts.push(key); };
  b.instance.buildIndex = async () => {
    for (const row of rows) assert.ok(objects.has(`published/library/articles/${row.id}.json`));
    assert.equal(objects.has("trial/state.json.gz"), false);
    return { version: "verified-index" };
  };
  const response = await b.instance.fetch();
  assert.equal(response.status, 200);
  assert.equal((await response.json()).published_articles_written, rows.length);
  for (const row of rows) assert.equal(objects.get(`published/library/articles/${row.id}.json`), objects.get(`trial/library/articles/${row.id}.json`));
  assert.deepEqual(b.puts.slice(-2), ["trial/latest.json.gz", "trial/state.json.gz"]);
  const health = await route(new Request("https://trial/health", { headers: { Authorization: "Bearer test-token" } }), { TRIAL_TOKEN: "test-token", PUBLISH_LIBRARY_ENABLED: "true" });
  assert.equal((await health.json()).publication_enabled, true);
});


test("news provider failures log fixed categories without messages, keys or prompts", async () => {
  const captured = [], original = console.log;
  console.log = (...args) => captured.push(args);
  try {
    const cases = [
      [503, "UNAVAILABLE", "model overloaded never-log-this", "model_capacity"],
      [400, "INVALID_ARGUMENT", "API key not valid never-log-this", "key_rejected"],
      [400, "FAILED_PRECONDITION", "region not supported never-log-this", "region_restricted"],
      [429, "RESOURCE_EXHAUSTED", "quota exceeded never-log-this", "quota_or_rate_limit"],
      [429, "RESOURCE_EXHAUSTED", "Check your plan and billing details never-log-this", "quota_or_rate_limit"],
      [400, "FAILED_PRECONDITION", "Billing is not enabled never-log-this", "billing_restricted"],
      [403, "PERMISSION_DENIED", "not permitted never-log-this", "permission_denied"],
      [400, "INVALID_ARGUMENT", "invalid request never-log-this", "request_invalid"],
      [503, "PRIVATE_STATUS", "unavailable never-log-this", "upstream_unavailable"],
      [503, "UNAVAILABLE", "details https://example.invalid/region/not-supported?key=never-log-this", "upstream_unavailable"],
    ];
    for (const [status, provider, message, reason] of cases) {
      const response = await egress(new Request("https://generativelanguage.googleapis.com/v1beta/models/flash:generateContent", { method: "POST", body: "private-prompt" }),
        "private-key", true, async () => Response.json({ error: { status: provider, message } }, { status }));
      assert.equal(response.status, status); assert.equal(await response.text(), "Trial upstream failed");
      const record = captured.at(-1); assert.equal(record[0], "news_provider_failure");
      const diagnostic = JSON.parse(record[1]);
      assert.equal(diagnostic.reason, reason);
      assert.equal(diagnostic.provider_status, provider === "PRIVATE_STATUS" ? "unknown" : provider);
      assert.equal(diagnostic.http_status, status);
    }
    assert.doesNotMatch(JSON.stringify(captured), /never-log-this|private-key|private-prompt|PRIVATE_STATUS/);
  } finally { console.log = original; }
});
test("malformed and oversized news-provider errors stay bounded and unreadable", async () => {
  const captured = [], original = console.log; console.log = (...args) => captured.push(args);
  try {
    let cancelled = false;
    const huge = new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode("x".repeat(17000))); }, cancel() { cancelled = true; } });
    for (const body of ["<html>never-log-this</html>", huge]) {
      const response = await egress(new Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"), "private-key", true, async () => new Response(body, { status: 503 }));
      assert.equal(response.status, 503);
      assert.equal(JSON.parse(captured.at(-1)[1]).reason, "unreadable_provider_error");
    }
    assert.equal(cancelled, true);
    assert.doesNotMatch(JSON.stringify(captured), /never-log-this|private-key/);
  } finally { console.log = original; }
});
test("successful provider requests retain their response without failure logging", async () => {
  const original = console.log, captured = []; console.log = (...args) => captured.push(args);
  try {
    const response = await egress(new Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"), "private-key", true, async () => Response.json({ models: [] }));
    assert.deepEqual(await response.json(), { models: [] }); assert.deepEqual(captured, []);
  } finally { console.log = original; }
});


test("index endpoint serializes with generation and always releases its Container", async () => {
  const b = bindings(); const request = new Request("http://trial/publish-library-index", { method: "POST" });
  assert.equal((await b.instance.fetch(request)).status, 409);
  b.instance.env.PUBLISH_LIBRARY_ENABLED = "true"; b.instance.env.TRIAL_ENABLED = "false";
  let finish;
  b.instance.buildIndex = () => { b.c.running = true; return new Promise(resolve => { finish = resolve; }); };
  const first = b.instance.fetch(request);
  assert.equal((await b.instance.fetch(request)).status, 409);
  finish({ job: "library-index", gemini_calls: 0 });
  assert.equal((await first).status, 200); assert.equal(b.c.running, false); assert.equal(b.instance.busy, false);
  b.instance.buildIndex = async () => { b.c.running = true; throw Error("private failure details"); };
  const failed = await b.instance.fetch(request);
  assert.equal(failed.status, 502);
  assert.deepEqual(await failed.json(), { error: "index_publication_failed", previous_index_preserved: true });
  assert.equal(b.c.running, false); assert.equal(b.instance.busy, false);
});


test("live news prerequisites fail before any paid Container start", async () => {
  for (const token of [undefined, "test-live", "bad\nheader"]) {
    const b = bindings(); b.instance.env.LIVE_INGEST_ENABLED = "true";
    b.instance.env.LIVE_INGEST_TOKEN = token;
    assert.equal((await b.instance.fetch()).status, 409); assert.equal(b.starts.length, 0); assert.equal(b.instance.busy, false);
  }
});


test("live exports survive index Container restart and publish only after the article index", async () => {
  const rows = JSON.parse(await readFile(new URL("../../assets/globe/news-live.json", import.meta.url), "utf8")).stories.slice(0, 2);
  const b = bindings(false, rows), objects = new Map(); let phase = "producer";
  Object.assign(b.instance.env, { LIVE_INGEST_ENABLED: "true", LIVE_INGEST_TOKEN: "test-live", PUBLISH_LIBRARY_ENABLED: "true" });
  b.instance.env.TRIAL_STORE.head = async key => objects.has(key) ? {} : null;
  b.instance.env.TRIAL_STORE.get = async key => key.endsWith("seed.json.gz") ? { size: 2, arrayBuffer: async () => new TextEncoder().encode("{}") }
    : objects.has(key) ? { size: objects.get(key).length, text: async () => objects.get(key) } : null;
  b.instance.env.TRIAL_STORE.put = async (key, value) => { objects.set(key, value); b.puts.push(key); };
  const getPort = b.c.getTcpPort;
  b.c.getTcpPort = () => ({ fetch: async url => {
    assert.equal(phase, "producer");
    const u = new URL(url);
    if (u.pathname === "/output") return u.searchParams.get("kind") === "library" ? new Response(null, { status: 404 }) : Response.json({ stories: rows });
    return getPort().fetch(url);
  } });
  b.instance.buildIndex = async () => { for (const r of rows) assert.ok(objects.has(`published/library/articles/${r.id}.json`)); phase = "index-published"; return { version: "complete" }; };
  b.instance.env.LIVE_API = { fetch: (...args) => globalThis.fetch(...args) };
  const originalFetch = globalThis.fetch; const calls = [];
  globalThis.fetch = async url => { calls.push(url); assert.equal(phase, "index-published"); assert.equal(objects.has("trial/state.json.gz"), false); return Response.json({ ok: true }); };
  try {
    const response = await b.instance.fetch(); assert.equal(response.status, 200);
    assert.equal((await response.json()).live_ingest.news.ok, true);
    assert.deepEqual(calls, ["https://api.investedia.com/v1/ingest/news", "https://api.investedia.com/v1/ingest/connections"]);
    assert.deepEqual(b.puts.slice(-2), ["trial/latest.json.gz", "trial/state.json.gz"]);
  } finally { globalThis.fetch = originalFetch; }
  assert.equal(b.c.running, false); assert.equal(b.instance.busy, false);
});
test("failed live ingestion cannot advance producer state or expose upstream details", async () => {
  const b = bindings(); Object.assign(b.instance.env, { LIVE_INGEST_ENABLED: "true", LIVE_INGEST_TOKEN: "test-live", PUBLISH_LIBRARY_ENABLED: "true" });
  const getPort = b.c.getTcpPort;
  b.c.getTcpPort = () => ({ fetch: async url => new URL(url).pathname === "/output" ? Response.json({ value: "existing output" }) : getPort().fetch(url) });
  b.instance.buildIndex = async () => ({ version: "complete" });
  b.instance.env.LIVE_API = { fetch: (...args) => globalThis.fetch(...args) };
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response("private upstream details", { status: 503 });
  try {
    const response = await b.instance.fetch(); assert.equal(response.status, 502);
    const body = await response.json(); assert.equal(body.stage, "live-ingest"); assert.equal(body.production_untouched, false);
    assert.equal(JSON.stringify(body).includes("private"), false); assert.equal(b.puts.some(k => k.endsWith("/state.json.gz")), false);
  } finally { globalThis.fetch = original; }
  assert.equal(b.c.running, false); assert.equal(b.instance.busy, false);
});


test("snapshot publication is separately gated, precedes producer state, and failure retains state", async () => {
  const saved = await readFile(new URL("../../assets/globe/markets.json", import.meta.url));
  for (const mode of ["disabled", "enabled", "failed"]) {
    const b = bindings(), env = b.instance.env;
    env.DATA_PUBLICATION_ENABLED = mode === "disabled" ? "false" : "true";
    env.TRIAL_STORE.head = async () => null;
    env.TRIAL_STORE.put = async name => { if (mode === "failed" && name.startsWith("published/")) throw Error("storage failure"); b.puts.push(name); };
    let exported = false;
    b.c.getTcpPort = () => ({ fetch: async (url, options) => {
      if (url.endsWith("/health")) return new Response();
      if (url.includes("/output?kind=markets")) { exported = true; return new Response(saved); }
      assert.equal(options.headers["X-Data-Export"], mode === "disabled" ? "0" : "1");
      return new Response(gzipSync("{}"), { headers: { "X-Trial-Summary": JSON.stringify({ trial: true, job: "markets" }) } });
    } });
    const response = await b.instance.fetch(new Request("http://trial/run?job=markets", { method: "POST" }));
    assert.equal(response.status, mode === "failed" ? 502 : 200);
    assert.equal(exported, mode !== "disabled");
    assert.deepEqual(b.puts, mode === "failed" ? [] : [...(mode === "enabled" ? ["published/data/markets.json"] : []), "trial/markets/latest.json.gz", "trial/markets/state.json.gz"]);
    assert.equal(b.c.running, false);
  }
});

const backupUrl = "https://azure-backup.invalid/openai/deployments/gpt-4.1-nano/chat/completions?api-version=2024-10-21";
test("existing Azure backup receives only its configured key at the exact fixed deployment", async () => {
  const config = { endpoint: "https://unit-resource.openai.azure.com/", key: "offline-azure-key" };
  let calls = 0;
  const upstream = async (url, init) => {
    calls++; assert.equal(url, "https://unit-resource.openai.azure.com/openai/deployments/gpt-4.1-nano/chat/completions?api-version=2024-10-21");
    assert.equal(init.headers.get("api-key"), config.key); assert.equal(init.headers.get("x-goog-api-key"), null);
    assert.equal(init.headers.get("Authorization"), null); assert.equal(init.headers.get("Cookie"), null);
    assert.equal(init.redirect, "manual"); assert.equal(new TextDecoder().decode(init.body), "offline-prompt");
    return Response.json({ choices: [] });
  };
  const r = await egress(new Request(backupUrl, { method: "POST", body: "offline-prompt", headers: { Authorization: "browser-secret", Cookie: "browser-secret", "api-key": "placeholder" } }), "offline-google-key", true, upstream, "", config);
  assert.equal(r.status, 200); assert.equal(calls, 1);
  for (const url of ["https://www.ecb.europa.eu/rss", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"]) {
    await egress(new Request(url), "offline-google-key", true, async (_url, init) => {
      assert.equal(init.headers.get("api-key"), null); return new Response("ok");
    }, "", config);
  }
  for (const path of [backupUrl.replace("gpt-4.1-nano", "other-model"), backupUrl.replace("2024-10-21", "other-version"), backupUrl + "&extra=1"])
    assert.equal(destination(path, "POST"), null);
});
test("missing or unsafe Azure configuration fails before any external request; redirects/errors never expose secrets", async () => {
  for (const config of [{}, { endpoint: "http://unit.openai.azure.com", key: "offline-key" }, { endpoint: "https://unit.openai.azure.com.evil.invalid", key: "offline-key" }, { endpoint: "https://unit.openai.azure.com/private", key: "offline-key" }, { endpoint: "https://user:pass@unit.openai.azure.com", key: "offline-key" }, { endpoint: "https://unit.openai.azure.com", key: "line\nbreak" }]) {
    const r = await egress(new Request(backupUrl, { method: "POST", body: "{}" }), "google", true, () => { throw Error("must not fetch"); }, "", config);
    assert.equal(r.status, 403);
  }
  const config = { endpoint: "https://unit.openai.azure.com", key: "offline-key" };
  for (const upstream of [() => new Response(null, { status: 302, headers: { Location: "https://evil.invalid/" } }), () => new Response("private upstream detail", { status: 429 })]) {
    const r = await egress(new Request(backupUrl, { method: "POST", body: "{}" }), "google", true, upstream, "", config);
    assert.ok([429, 502].includes(r.status)); assert.doesNotMatch(await r.text(), /offline-key|private upstream|openai.azure/);
  }
});

test("backup configuration enables only the news producer and exact-host interception; real keys never reach Container requests", async () => {
  for (const job of ["news", "calendar"]) {
    const b = bindings(), hosts = [], options = [];
    Object.assign(b.env, { AZURE_BACKUP_ENABLED: "true", AZURE_OPENAI_ENDPOINT: "https://unit.openai.azure.com", AZURE_OPENAI_API_KEY: "offline-real-key" });
    b.c.interceptOutboundHttps = async host => hosts.push(host);
    const original = b.c.getTcpPort;
    b.c.getTcpPort = () => ({ fetch: async (url, init) => { if (init) options.push(init); return original().fetch(url, init); } });
    assert.equal((await b.instance.fetch(new Request("http://trial/run?job=" + job))).status, 200);
    assert.deepEqual(hosts, job === "news" ? ["*", "azure-backup.invalid"] : ["*"]);
    assert.equal(options[0].headers["X-Azure-Enabled"], job === "news" ? "1" : "0");
    assert.doesNotMatch(JSON.stringify(options), /offline-real-key|unit.openai.azure.com/);
    assert.equal(b.starts[0].env, undefined);
  }
});

test("configured Azure credentials alone never enable metered automatic backup", async () => {
  for (const enabled of [undefined, "false"]) {
    const b = bindings(), hosts = [], requests = [];
    Object.assign(b.env, { AZURE_BACKUP_ENABLED: enabled, AZURE_OPENAI_ENDPOINT: "https://unit.openai.azure.com", AZURE_OPENAI_API_KEY: "offline-key" });
    b.c.interceptOutboundHttps = async host => hosts.push(host);
    const original = b.c.getTcpPort;
    b.c.getTcpPort = () => ({ fetch: async (url, init) => { if (init) requests.push(init); return original().fetch(url, init); } });
    assert.equal((await b.instance.fetch()).status, 200);
    assert.deepEqual(hosts, ["*"]);
    assert.equal(requests[0].headers["X-Azure-Enabled"], "0");
  }
});

test("stale_state stops news before checkpointing and exposes only the fixed diagnostic", async () => {
  const b = bindings();
  b.c.getTcpPort = () => ({ fetch: async url => url.endsWith("/health") ? new Response()
    : Response.json({ error: "stale_state", details: "private" }, { status: 422 }) });
  const result = await b.instance.fetch();
  assert.equal(result.status, 502);
  assert.deepEqual(await result.json(), { error: "stale_state", stage: "seed", tier: "priority", production_untouched: true });
  assert.deepEqual(b.puts, []);
  assert.equal(b.c.running, false);
});

test("only explicit manual news recovery can override age, never timers or other jobs", async () => {
  assert.match(await readFile(new URL("./wrangler.toml", import.meta.url), "utf8"), /ALLOW_STALE_NEWS_STATE = "false"/);
  for (const enabled of [undefined, "false", "true"]) {
    for (const job of ["news", "calendar", "fx", "markets", "economy-history"]) {
      const b = bindings(), original = b.c.getTcpPort, flags = [];
      b.env.ALLOW_STALE_NEWS_STATE = enabled;
      b.env.TRIAL_TOKEN = "offline";
      b.env.TRIAL_CONTAINER = { getByName: () => ({ fetch: (url, init) => b.instance.fetch(new Request(url, init)) }) };
      b.c.getTcpPort = () => ({ fetch: async (url, init) => {
        if (url.includes("/run?")) flags.push(init.headers["X-Allow-Stale-News"]);
        return original().fetch(url, init);
      } });
      const manual = new Request("https://trial/run?job=" + job, { method: "POST",
        headers: { Authorization: "Bearer offline", "X-Manual-Recovery": "1", "X-Allow-Stale-News": "1" } });
      assert.equal((await route(manual, b.env)).status, 200);
      assert.equal((await b.instance.fetch(new Request("http://trial/run?job=" + job))).status, 200);
      assert.deepEqual(flags, [job === "news" && enabled === "true" ? "1" : undefined, undefined]);
    }
  }
});
test("feeds that moved are followed to their exact new address only", async () => {
  for (const [from, to] of [
    ["https://en.trend.az/feeds/index.rss", "https://www.trend.az/feeds/index.rss"],
    ["https://www.bea.gov/rss/rss.xml", "https://apps.bea.gov/rss/rss.xml"],
    ["https://www.newsday.co.zw/feed", "https://newsday.co.zw/feed/"],
    ["https://rthk.hk/rthk/news/rss/e_expressnews_efinance.xml", "http://rthk9.rthk.hk/rthk/news/rss/e_expressnews_efinance.xml"],
    ["https://www.handelsblatt.com/contentexport/feed/finanzen", "https://feeds.cms.handelsblatt.com/finanzen"],
    ["https://www.freemalaysiatoday.com/category/business/feed/", "https://cms.freemalaysiatoday.com/category/business/feed"],
    ["https://www.euractiv.com/feed/", "https://www.rapporteur.com/feed/"],
    ["https://www.centralbank.go.ke/feed/", "https://centralbank.go.ke/feed/"],
    ["https://www.bworldonline.com/feed/", "https://bworldonline.com/feed/"],
    ["https://www.capitalfm.co.ke/business/feed/", "https://capitalfm.africa/business/feed/"],
  ]) {
    const seen = [], secure = to.replace("http:", "https:");
    const upstream = async url => { seen.push(url); return url === from ? new Response(null, { status: 301, headers: { location: to } }) : new Response("feed"); };
    const response = await egress(new Request(from), "secret", true, upstream);
    assert.equal(await response.text(), "feed"); assert.deepEqual(seen, [from, secure]);
    assert.equal(destination(secure, "POST"), null);
    assert.equal(destination(secure.replace("https://", "https://other."), "GET"), null);
  }
});
