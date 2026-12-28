import test from "node:test";
import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { publishSnapshot, priceEgress } from "./snapshot-publication.mjs";
import { runScheduled, DATA_SCHEDULES } from "./scheduled.mjs";
import { route } from "./policy.mjs";

const root = new URL("../../assets/hist/", import.meta.url);
const charts = [], raw = new Map();
for (const name of (await readdir(root)).sort()) {
  const text = (await readFile(new URL(name, root), "utf8")).trim();
  const d = JSON.parse(text);
  raw.set(d, text);
  if (d.src === "Yahoo Finance" && d.s !== "TASI") charts.push(d);
}
const pack = rows => rows.map(d => raw.get(d) ?? JSON.stringify(d)).join("\n");
const now = Math.max(...charts.map(d => d.daily.at(-1)[0])) * 1000;
const directory = "published/data/hist-data/current.json";
function history() {
  const saved = new Map(), writes = [];
  const env = { DATA_PUBLICATION_ENABLED: "true", TRIAL_STORE: {
    get: async key => saved.has(key) ? { size: saved.get(key).length, text: () => saved.get(key) } : null,
    put: async (key, body) => { saved.set(key, body); writes.push(key); }
  } };
  return { saved, writes, env, run: rows => publishSnapshot({ fetch: () => new Response(pack(rows)) }, env, "hist-data") };
}
test("history commits the complete pack before ranges and refuses older charts", async t => {
  t.mock.method(Date, "now", () => now);
  const b = history();
  assert.ok((await b.run(charts)).written);
  assert.equal(b.writes.at(-1), directory);
  const index = JSON.parse(b.saved.get(directory)), bytes = b.saved.get(b.writes[0]);
  for (const chart of charts) {
    const { offset, length } = index.charts[chart.s];
    assert.equal(new TextDecoder().decode(bytes.subarray(offset, offset+length)), raw.get(chart));
  }
  assert.equal((await b.run(charts)).written, false);
  await assert.rejects(b.run([{ ...charts[0], daily: charts[0].daily.slice(0,-1) }, ...charts.slice(1)]), /Newer history/);
  assert.equal(b.writes.length, 2);
});
test("history rejects stale, missing, malformed and disabled output before publication", async t => {
  const b = history();
  const clock = t.mock.method(Date, "now", () => now + 5*86400000);
  await assert.rejects(b.run(charts), /stale/);
  clock.mock.mockImplementation(() => now);
  await assert.rejects(b.run(charts.slice(1)), /Incomplete/);
  await assert.rejects(b.run([{ ...charts[0], weekly: [] }, ...charts.slice(1)]), /Incomplete/);
  b.env.DATA_PUBLICATION_ENABLED = "false";
  await assert.rejects(b.run(charts), /disabled/);
  assert.deepEqual(b.writes, []);
});
test("history storage failure cannot publish ranges", async t => {
  t.mock.method(Date, "now", () => now);
  const b = history();
  b.env.TRIAL_STORE.put = async () => { throw Error("offline"); };
  await assert.rejects(b.run(charts), /offline/);
  assert.equal(b.saved.size, 0);
});

for (const job of ["hist-data", "news-prices"]) {
  test(job + " has an independent object and no default timer or unacknowledged handoff", async () => {
    const cron = Object.keys(DATA_SCHEDULES).find(k => DATA_SCHEDULES[k] === job);
    assert.ok(cron);
    let calls = 0;
    const env = { TRIAL_TOKEN: "offline", TRIAL_ENABLED: "true", TRIAL_STORE: { put() {} },
      TRIAL_CONTAINER: { getByName(name) {
        assert.equal(name, job + "-trial");
        calls++;
        return { fetch: () => Response.json({ trial: true, job, gemini_calls: 0 }) };
      } } };
    const event = { cron, scheduledTime: now };
    await runScheduled(event, env);
    env.SCHEDULED_JOBS = job;
    await assert.rejects(runScheduled(event, env));
    assert.equal(calls, 0);
    env.LIVE_API = {};
    env.DATA_PUBLICATION_ENABLED = "true";
    await assert.rejects(runScheduled(event, env));
    await route(new Request("https://trial/run?job=" + job, { method: "POST", headers: { Authorization: "Bearer offline" } }), env);
    assert.equal(calls, 2);
  });
}

const prices = await readFile(new URL("../../assets/globe/news-prices.json", import.meta.url));
const data = JSON.parse(prices);
const sha = async bytes => Buffer.from(await crypto.subtle.digest("SHA-256", bytes)).toString("hex");
const summary = { symbols_sha256: await sha(Buffer.from(Object.keys(data.assets).sort().join(","))) };

test("news prices publish exact saved bytes once and reject partial, stale or older output", async t => {
  const at = Date.parse(data.asof), clock = t.mock.method(Date, "now", () => at);
  let saved, writes = 0;
  const env = { DATA_PUBLICATION_ENABLED: "true", TRIAL_STORE: {
    head: () => saved,
    put: (key, bytes, options) => {
      assert.equal(key, "published/data/news-prices.json");
      assert.deepEqual(Buffer.from(bytes), prices);
      saved = { ...options, size: bytes.length };
      writes++;
    }
  } };
  const publish = body => publishSnapshot({ fetch: () => new Response(body) }, env, "news-prices", summary);
  assert.equal((await publish(prices)).written, true);
  assert.equal(saved.customMetadata.count, String(Object.keys(data.assets).length));
  assert.equal((await publish(prices)).written, false);
  const partial = JSON.parse(prices);
  delete partial.assets[Object.keys(partial.assets)[0]];
  await assert.rejects(publish(JSON.stringify(partial)), /incomplete/);
  const bad = JSON.parse(prices);
  Object.values(bad.assets)[0].sp = [];
  await assert.rejects(publish(JSON.stringify(bad)), /Invalid/);
  await assert.rejects(publish(JSON.stringify(data, null, 2)), /Conflicting/);
  clock.mock.mockImplementation(() => at + 3*3600000);
  await assert.rejects(publish(prices), /Stale/);
  clock.mock.mockImplementation(() => at);
  saved.customMetadata.asof = JSON.parse(await readFile(new URL("../../assets/globe/news-live.json", import.meta.url))).updated_at;
  await assert.rejects(publish(prices), /Newer/);
  env.DATA_PUBLICATION_ENABLED = "false";
  await assert.rejects(publish(prices), /disabled/);
  assert.equal(writes, 1);
});

test("price egress confines public GETs, validates R2 inputs and fails closed on upstream errors", async () => {
  const markets = await readFile(new URL("../../assets/globe/markets.json", import.meta.url));
  const obj = { size: markets.length, customMetadata: { asof: JSON.parse(markets).asof, sha256: await sha(markets) }, arrayBuffer: () => markets };
  const calls = [];
  const send = async (url, opts) => { calls.push([url, opts]); return new Response(prices); };
  const env = { TRIAL_ENABLED: "true", LIVE_API: { fetch: send }, TRIAL_STORE: { get: key => key === "published/data/markets.json" && obj } };
  const get = (url, method = "GET") => priceEgress(new Request(url, { method, headers: { "X-Test": "drop" } }), env, send);
  const news = "http://snapshot-input/news", market = "http://snapshot-input/markets";
  const yahoo = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=1mo&interval=1d";
  const fred = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10";
  assert.deepEqual(Buffer.from(await (await get(market)).arrayBuffer()), markets);
  obj.customMetadata.sha256 = "";
  assert.equal((await get(market)).status, 403);
  for (const url of [news, yahoo, fred]) assert.ok((await get(url)).ok);
  for (const url of [news+"?x", yahoo+"&x", fred+"&x", "http://snapshot-input/state", "https://azure-backup.invalid/"])
    assert.equal((await get(url)).status, 403);
  assert.equal((await get(news, "POST")).status, 403);
  assert.deepEqual(calls.map(c => c[0]), ["https://api.investedia.com/v1/news", yahoo, fred]);
  for (const [, options] of calls) {
    assert.equal(options.redirect, "manual");
    assert.deepEqual(options.headers, { "User-Agent": "Mozilla/5.0" });
  }
  env.LIVE_API.fetch = () => new Response(null, { status: 503 });
  assert.equal((await get(news)).status, 403);
  env.TRIAL_ENABLED = "false";
  assert.equal((await get(yahoo)).status, 403);
});

test("news price handoff preserves legacy prerequisites and all eight cron registrations", async () => {
  const file = await readFile(new URL("../../.github/workflows/news-prices.yml", import.meta.url), "utf8");
  assert.ok(file.includes("vars.LIBRARY_PUBLISH_ENABLED == 'true' && (github.event_name != 'schedule' || vars.CLOUDFLARE_NEWS_PRICES_ENABLED != 'true')"));
  assert.ok(file.includes("workflow_dispatch:"));
  assert.equal(DATA_SCHEDULES["17 */2 * * *"], "news-prices");
  const config = await readFile(new URL("./wrangler.toml", import.meta.url), "utf8");
  assert.equal(new Set(JSON.parse(/^crons = (.+)$/m.exec(config)[1])).size, 8);
});

import { NewsTrial } from "../../tests/news_bindings.mjs";
import { gzipSync } from "node:zlib";

for (const job of ["hist-data", "news-prices"]) {
  test(job + " publishes before isolated state and retains state on producer failure", async t => {
    t.mock.method(Date, "now", () => job === "hist-data" ? now : Date.parse(data.asof));
    const writes = [], prefix = "trial/" + job + "/";
    const result = { trial: true, job, gemini_calls: 0, ...summary };
    let failed = true;
    const container = {
      images: { base: "offline" }, start(opts) { assert.equal(opts.enableInternet, false); this.running = true; },
      destroy() { this.running = false; }, setInactivityTimeout() {}, interceptAllOutboundHttp() {}, interceptOutboundHttps() {},
      getTcpPort: () => ({ fetch(url, opts) {
        if (url.endsWith("/health")) return new Response();
        if (url.includes("/run?")) {
          assert.equal(new URL(url).searchParams.get("job"), job);
          assert.equal(opts.headers["X-Data-Export"], "1");
          assert.equal(opts.headers["X-Azure-Enabled"], "0");
          if (failed) return new Response(null, { status: 422 });
          return new Response(gzipSync(JSON.stringify({ summary: result })), { headers: { "X-Trial-Summary": JSON.stringify(result) } });
        }
        assert.equal(url, "http://container/output?kind=" + job);
        return new Response(job === "hist-data" ? pack(charts) : prices);
      } })
    };
    const env = { DATA_PUBLICATION_ENABLED: "true", TRIAL_ENABLED: "true", TRIAL_STORE: {
      get: key => key === prefix + "seed.json.gz" ? new Response(gzipSync("{}")) : null,
      head: () => null, put: key => writes.push(key)
    } };
    const instance = new NewsTrial({ container, exports: { TrialEgress: ({ props }) => assert.equal(props.job, job) } }, env);
    const run = () => instance.fetch(new Request("http://trial/run?job=" + job, { method: "POST" }));
    assert.equal((await run()).status, 502);
    assert.deepEqual(writes, []);
    failed = false;
    assert.equal((await (await run()).json()).published_snapshot.written, true);
    assert.deepEqual(writes.slice(-3), [job === "hist-data" ? directory : "published/data/news-prices.json",
      prefix + "latest.json.gz", prefix + "state.json.gz"]);
    assert.equal(container.running, false);
  });
}
