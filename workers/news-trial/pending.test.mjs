import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { gzipSync } from "node:zlib";
import { NewsTrial, TrialEgress } from "../../tests/news_bindings.mjs";
import { ingestNews } from "../live/v1/news.js";
import { ingestConnections } from "../live/v1/connections.js";
import { ingestLibrary } from "../live/v1/library.js";

const saved = async name => JSON.parse(await readFile(new URL("../../assets/globe/" + name + ".json", import.meta.url)));
const feed = await saved("news-live"), rows = feed.stories.slice(0, 12), article = rows[0];
const outputs = {
  news: { generated_at: feed.updated_at, stories: rows.slice(0, 2), stats: {} },
  connections: await saved("connections"),
  library: { days: { [article.published_at.slice(0, 10)]: [{ id: article.id, h: article.headline, t: article.published_at, c: article.category }] } },
};
const record = "trial/pending/current.json", state = "trial/state.json.gz", latest = "trial/latest.json.gz";
const sha = body => createHash("sha256").update(body).digest("hex");
const finished_at = new Date().toISOString();
const request = tier => new Request("http://trial/run?job=news&tier=" + tier);
const prefix = "published/library/articles/";
function fixture(fault) {
  const files = new Map(), metadata = new Map(), trace = [], live = new Map();
  const b = { fault, trace, files, live, generated: 0, resumes: 0, exports: 0 };
  const hit = name => {
    trace.push(name);
    if (b.fault === name) { b.fault = null; throw Error("offline injected failure"); }
  };
  const store = {
    head: async k => files.has(k) ? { size: files.get(k).length, customMetadata: metadata.get(k) } : null,
    get: async k => {
      const body = files.get(k);
      return body && { size: body.length, text: async () => body.toString(), arrayBuffer: async () => Uint8Array.from(body).buffer };
    },
    put: async (k, bytes, options = {}) => {
      const body = Buffer.from(bytes);
      if (options.sha256) assert.equal(sha(body), options.sha256);
      if (k === record) {
        const r = JSON.parse(bytes);
        assert.doesNotMatch(bytes, /offline-control|offline-model|credential/);
        if (r.attempts && JSON.parse(files.get(record)).attempts !== r.attempts) {
          const previous = JSON.parse(files.get(record));
          assert.deepEqual(r, { ...previous, attempts: previous.attempts + 1 });
        } else for (const [part, spec] of Object.entries(r.parts)) {
          const saved = files.get("trial/pending/" + r.id + "/" + part);
          assert.deepEqual(spec, { size: saved.length, sha256: sha(saved) });
        }
        hit(r.attempts ? "attempt" : r.parts.news ? "full-record" : "bundle-record");
      } else if (k.startsWith("trial/pending/")) hit(k.split("/").at(-1));
      else hit(k);
      files.set(k, body);
      metadata.set(k, options.customMetadata);
    },
    delete: async keys => {
      if (keys === record) hit("clear");
      for (const key of [keys].flat()) files.delete(key);
    },
  };
  files.set("trial/seed.json.gz", gzipSync(JSON.stringify({ files: { "news-live.json": feed } })));
  const receiver = { INGEST_TOKEN: "offline-control", PRICES: { get: async k => live.get(k) ?? null, put: async (k, v) => live.set(k, v) } };
  const handlers = { news: ingestNews, connections: ingestConnections, library: ingestLibrary };
  b.env = { TRIAL_ENABLED: "true", GEMINI_API_KEY: "offline-model", TRIAL_STORE: store,
    LIVE_INGEST_ENABLED: "true", LIVE_INGEST_TOKEN: receiver.INGEST_TOKEN, PUBLISH_LIBRARY_ENABLED: "true",
    LIVE_API: { async fetch(url, init) {
      const kind = url.split("/").at(-1);
      hit("ingest-" + kind);
      assert.deepEqual(Buffer.from(init.body), Buffer.from(JSON.stringify(outputs[kind])));
      if (b.refusal) return Response.json({ error: b.refusal }, { status: 409 });
      const result = await handlers[kind](new Request(url, init), receiver, Date.parse(feed.updated_at));
      return Response.json(result.body, { status: result.status });
    } } };
  b.restart = () => {
    let job, pages = 0;
    const container = { running: false, images: {}, start() { this.running = true; }, async destroy() { this.running = false; },
      async setInactivityTimeout() {}, async interceptOutboundHttps() {}, async interceptAllOutboundHttp() {},
      getTcpPort() { return { fetch: async (url, init) => {
        const { pathname, searchParams: params } = new URL(url);
        if (pathname === "/health") return new Response();
        if (pathname === "/run") {
          assert.equal(params.get("job"), job);
          if (job === "news") {
            b.generated++;
            b.summary = { trial: true, tier: params.get("tier"), finished_at, articles: rows.length, library_articles: rows.length };
            b.bundle = gzipSync(JSON.stringify({ files: { "news-live.json": feed }, summary: b.summary, connections: outputs.connections }));
          } else {
            assert.equal(job, "resume");
            b.resumes++;
            hit("resume");
            assert.equal(params.get("tier"), b.summary.tier);
            assert.deepEqual(Buffer.from(init.body), b.bundle);
            assert.deepEqual(Object.keys(init.headers), ["X-Live-Export"]);
          }
          return new Response(job === "news" ? b.bundle : "{}", { headers: { "X-Trial-Summary": JSON.stringify(b.summary) } });
        }
        if (pathname === "/output") {
          b.exports++;
          if (b.fault === "live-export") return new Response(null, { status: 404 });
          return Response.json(outputs[params.get("kind")]);
        }
        assert.equal(pathname, "/library");
        hit("page-" + ++pages);
        const cursor = Number(params.get("cursor"));
        return Response.json({ articles: rows.slice(cursor, cursor + 10), next: Math.min(cursor + 10, rows.length), total: rows.length });
      } }; },
    };
    const instance = new NewsTrial({ container, exports: { TrialEgress: ({ props }) => { job = props.job; } } }, b.env);
    instance.buildIndex = async () => {
      const bodies = rows.map(r => files.get(prefix + r.id + ".json"));
      const version = sha(Buffer.concat(bodies));
      await store.put("published/library-index/current.json", version);
      return { version };
    };
    return instance;
  };
  return b;
}

const pointer = "published/library-index/current.json";
const uninterrupted = fixture();
const initial = await uninterrupted.restart().fetch(request("priority"));
assert.equal(initial.status, 200, JSON.stringify([await initial.json(), uninterrupted.trace]));
for (const fault of ["bundle", "bundle-record", "live-export", "news", "connections", "library", "full-record",
  "page-2", "page-4", pointer, "ingest-news", "ingest-connections", latest, state, "clear"]) {
  test("restart after " + fault + " matches uninterrupted publication without regenerating", async () => {
    const b = fixture(fault);
    assert.equal((await b.restart().fetch(request("priority"))).status, 502);
    assert.equal(b.files.has(state), fault === "clear");
    assert.ok(b.files.has(record));
    const exports = b.exports;
    const complete = !!JSON.parse(b.files.get(record)).parts.news;
    b.fault = null;
    const response = await b.restart().fetch(request("broad"));
    assert.equal(response.status, 200);
    const summary = await response.json();
    assert.equal(summary.resumed, true);
    for (const [k,v] of Object.entries(b.summary)) assert.equal(summary[k], v);
    assert.ok(summary.live_ingest.news.ok && summary.live_ingest.connections.ok);
    assert.equal(b.generated, 1);
    assert.equal(b.resumes, fault === "clear" ? 0 : 1);
    if (complete) assert.equal(b.exports, exports);
    assert.deepEqual(b.files, uninterrupted.files);
    assert.deepEqual(b.live, uninterrupted.live);
    const order = [prefix + rows.at(-1).id + ".json", pointer, "ingest-news", "ingest-connections", latest, state, "clear"];
    for (let i = 1; i < order.length; i++) assert.ok(b.trace.indexOf(order[i - 1]) < b.trace.indexOf(order[i]));
  });
}

async function interrupted() {
  const b = fixture("ingest-news");
  assert.equal((await b.restart().fetch(request("priority"))).status, 502);
  return b;
}
const aside = b => JSON.parse([...b.files].find(([k]) => k.startsWith("trial/pending/aside/"))[1]);
for (const reason of ["expired", "checksum", "invalid", "mode_changed"]) {
  test(reason + " record is retained for review and cannot block generation", async () => {
    const b = await interrupted(), r = JSON.parse(b.files.get(record));
    if (reason === "expired") r.finished_at = r.summary.finished_at = new Date(Date.now() - 7200000).toISOString();
    if (reason === "checksum") b.files.get("trial/pending/" + r.id + "/connections")[0] ^= 1;
    if (reason === "mode_changed") b.env.LIVE_INGEST_ENABLED = "false";
    b.files.set(record, Buffer.from(reason === "invalid" ? "{" : JSON.stringify(r)));
    assert.equal((await b.restart().fetch(request("broad"))).status, 200);
    assert.equal(b.generated, 2);
    assert.equal(aside(b).reason, reason);
    assert.ok(b.files.has("trial/pending/" + r.id + "/bundle"));
  });
}
test("a failed attempt write retains the prior record, then only three retries are allowed", async () => {
  const b = await interrupted();
  for (const n of [0, 1, 2, 3]) {
    b.fault = n === 0 ? "attempt" : "resume";
    assert.equal((await b.restart().fetch(request("broad"))).status, 502);
    assert.equal(JSON.parse(b.files.get(record)).attempts, n);
    assert.equal(b.generated, 1);
  }
  assert.equal((await b.restart().fetch(request("broad"))).status, 200);
  assert.equal(aside(b).reason, "exhausted");
  assert.equal(b.generated, 2);
});
test("only the exact older-feed refusal supersedes a resume, without advancing state", async () => {
  const b = await interrupted();
  b.refusal = "other conflict";
  assert.equal((await b.restart().fetch(request("priority"))).status, 502);
  assert.ok(b.files.has(record));
  b.refusal = "older feed refused";
  const result = await b.restart().fetch(request("broad"));
  assert.equal(result.status, 502);
  assert.equal((await result.json()).stage, "superseded");
  assert.equal(aside(b).reason, "superseded");
  assert.equal(b.generated, 1);
  assert.ok(!b.files.has(state) && !b.files.has(record) && !b.live.size);
});
test("orphan parts are ignored and overlapping tiers cannot race a resume", async () => {
  const b = await interrupted(), instance = b.restart();
  const first = instance.fetch(request("broad"));
  assert.equal((await instance.fetch(request("priority"))).status, 409);
  assert.equal((await first).status, 200);
  b.files.set("trial/pending/orphan/bundle", b.bundle);
  assert.equal((await b.restart().fetch(request("priority"))).status, 200);
  assert.equal(b.generated, 2);
});
test("resume egress denies both providers and all other traffic before touching bindings", async () => {
  const proxy = new TrialEgress();
  proxy.ctx = { props: { job: "resume" } };
  proxy.env = new Proxy({}, { get() { assert.fail("resume accessed a binding"); } });
  for (const url of ["https://generativelanguage.googleapis.com/v1beta/models/flash:generateContent",
    "https://azure-backup.invalid/openai/deployments/gpt-4.1-nano/chat/completions?api-version=2024-10-21",
    "https://www.ecb.europa.eu/rss", "http://article-store/index-state.json.gz"]) {
    assert.equal((await proxy.fetch(new Request(url, { method: "POST" }))).status, 403);
  }
});
