// Explicit paired-checkout suite. Stage the reviewed 6a27f6e8 catalog before running.
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createReadStream } from "node:fs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { join, resolve } from "node:path";
import { Readable } from "node:stream";
import { fakeStore } from "./index_store.mjs";
import { INDEX_LIMITS, publishIndexExports } from "../workers/news-trial/index-publication.mjs";

const frontend = resolve("../frontend"), baseline = ".local/cloudflare-library-index";
const path = "functions/assets/globe/library-index/[[path]].js";
const reader = source => import("data:text/javascript;base64," + source.toString("base64"));
const current = await reader(await readFile(join(frontend, path)));
const old = await reader(execFileSync("git", ["-c", "safe.directory=" + frontend.replaceAll("\\", "/"),
  "-C", frontend, "show", "6a27f6e8c3f76441b66c622293a103ee9f5fd8c8:" + path]));
const python = (...args) => execFileSync("python", ["-X", "utf8", ...args], { encoding: "utf8" });

test("Python, Worker and Pages have the same bounded contract", () => {
  const limits = JSON.parse(python("-c", "import sys,json; sys.path.insert(0,'workers/news-trial'); import index_job as i; " +
    "print(json.dumps({k:getattr(i,k) for k in sys.argv[1:]}))", ...Object.keys(INDEX_LIMITS)));
  assert.deepEqual(limits, INDEX_LIMITS);
  assert.deepEqual(current.INDEX_LIMITS, INDEX_LIMITS);
  assert.deepEqual(limits, { MAX_ROWS: 250000, PER_PAGE: 24, MAX_PAGES: 10417, MAX_ALL: 83886080,
    MAX_FILE: 33554432, MAX_MANIFEST: 524288, MAX_PAGE: 524288 });
});

for (const copies of [1, 2]) {
  test(copies + "x saved catalog builds, publishes and reconstructs every page", async t => {
    const dir = await mkdtemp(resolve(".local", "capacity-test-"));
    t.after(() => rm(dir, { recursive: true, force: true }));
    const result = JSON.parse(python("tests/catalog_fixture.py", String(copies), dir));
    t.diagnostic(JSON.stringify(result));
    assert.equal(result.rows, 108990 * copies);
    assert.equal(result.pages, copies === 1 ? 4542 : 9083);
    assert.equal(result.bytes, copies === 1 ? 28281609 : 59396957);
    const port = { fetch(url) {
      const file = new URL(url).searchParams.get("file");
      return new Response(Readable.toWeb(createReadStream(join(dir, file))));
    } };
    const { files, store, writes } = fakeStore();
    const published = await publishIndexExports(port, store);
    assert.equal(published.written, 29);
    const pointer = "published/library-index/current.json";
    assert.equal(writes.at(-1), pointer);
    assert.equal((await publishIndexExports(port, store)).written, 0);
    const manifest = JSON.parse(await (await store.get(pointer)).text());
    assert.equal(manifest.baseline_sha256, "edcf3fbeeb66a2b61c4c081bf8b55a6572a52df4abea88bd29f07901af562228");
    const catalog = files.get("published/library-index/versions/" + manifest.version + "/all.json").body;
    const saved = await readFile(join(baseline, "all.json"));
    if (copies === 1) assert.ok(catalog.equals(saved));
    const expected = JSON.parse(saved);
    if (copies === 2) {
      for (let i = 0; i < result.rows / 2; i++) {
        const row = expected[i];
        expected.push({ ...row, id: "synthetic-capacity-test-1-" + row.id });
      }
      const desc = (a, b) => a === b ? 0 : a < b ? 1 : -1;
      expected.sort((a, b) => desc(a.t, b.t) || desc(a.id, b.id));
    }
    assert.equal(manifest.pages.length, result.pages);
    for (const [i, [offset, length]] of manifest.pages.entries()) {
      const bytes = catalog.subarray(offset, offset + length);
      assert.deepEqual(JSON.parse("[" + bytes.toString("utf8") + "]"), expected.slice(i * 24, i * 24 + 24));
    }
    const last = "page-" + result.pages + ".json";
    const ctx = { params: { path: last }, request: new Request("https://example.invalid/" + last),
      next: () => new Response("static"), env: {
        ASSETS: { fetch: () => Response.json({ catalog_sha256: manifest.baseline_sha256 }) },
        ARTICLE_STORE: { get(key, options) {
          if (key === pointer) return store.get(key);
          const { body, options: metadata } = files.get(key);
          const { offset, length } = options.range;
          return { size: body.length, customMetadata: metadata.customMetadata, range: options.range,
            arrayBuffer: () => Uint8Array.from(body.subarray(offset, offset + length)).buffer };
        } },
      } };
    assert.equal(await (await old.onRequest(ctx)).text(), "static");
    assert.deepEqual(await (await current.onRequest(ctx)).json(), expected.slice((result.pages - 1) * 24));
  });
}
