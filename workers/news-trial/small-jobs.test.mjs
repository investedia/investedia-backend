import test from "node:test";
import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { publishSnapshot } from "./snapshot-publication.mjs";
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

for (const job of ["hist-data"]) {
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
    env.DATA_PUBLICATION_ENABLED = "true";
    await assert.rejects(runScheduled(event, env));
    await route(new Request("https://trial/run?job=" + job, { method: "POST", headers: { Authorization: "Bearer offline" } }), env);
    assert.equal(calls, 2);
  });
}
