// Single writer: manual and scheduled news share the same Durable Object.
import { TARGETS } from "./live-publication.mjs";

const ROOT = "trial/pending/", RECORD = ROOT + "current.json";
const MAX_AGE = 2 * 60 * 60 * 1000, MAX_RECORD = 16384;
const LIMITS = { bundle: 32 * 1024 * 1024, news: TARGETS.news[1], connections: TARGETS.connections[1], library: TARGETS.library[1] };
const sha = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
  b => b.toString(16).padStart(2, "0")).join("");
const key = (record, name) => ROOT + record.id + "/" + name;
const mode = env => env.LIVE_INGEST_ENABLED === "true" ? "live" : env.PUBLISH_LIBRARY_ENABLED === "true" ? "publish" : "private";

function valid(record) {
  const { id, summary, tier, finished_at, parts, attempts } = record;
  if (!/^[a-f0-9-]{36}$/.test(id) || !["priority", "broad"].includes(tier) || summary?.trial !== true
      || summary.tier !== tier || summary.finished_at !== finished_at || !Number.isFinite(Date.parse(finished_at))
      || !Number.isSafeInteger(attempts) || attempts < 0 || !parts?.bundle
      || !Number.isSafeInteger(summary.library_articles) || summary.library_articles < 0 || summary.library_articles > 10000
      || !["private", "publish", "live"].includes(record.mode)) return false;
  const names = Object.keys(parts).sort().join(",");
  if (names !== "bundle" && (record.mode !== "live" || !["bundle,connections,news", "bundle,connections,library,news"].includes(names))) return false;
  return Object.entries(parts).every(([name, p]) => Number.isSafeInteger(p?.size) && p.size > 0
    && p.size <= LIMITS[name] && /^[a-f0-9]{64}$/.test(p.sha256));
}

async function commit(store, record) {
  const body = JSON.stringify(record);
  if (!valid(record) || new TextEncoder().encode(body).length > MAX_RECORD) throw Error("Invalid news checkpoint");
  await store.put(RECORD, body);
}

async function part(store, record, name, bytes) {
  const sha256 = await sha(bytes);
  await store.put(key(record, name), bytes, { sha256 });
  record.parts[name] = { size: bytes.byteLength, sha256 };
}

export async function checkpoint(env, summary, bytes) {
  const { tier, finished_at, library_articles, started_at, articles, failed_sources, new_articles } = summary;
  const record = { id: crypto.randomUUID(), tier, finished_at, attempts: 0, mode: mode(env), parts: {},
    summary: { trial: true, tier, started_at, finished_at, articles, failed_sources, new_articles, library_articles } };
  // Establish a recoverable bundle BEFORE any export GET. Retry only these
  // idempotent writes once if storage fails before the first commit point.
  const save = async () => {
    if (!record.parts.bundle) await part(env.TRIAL_STORE, record, "bundle", bytes);
    await commit(env.TRIAL_STORE, record);
  };
  try { await save(); }
  catch (error) { await save(); throw error; }
  return record;
}

export async function checkpointInputs(store, record, inputs) {
  for (const [name, bytes] of Object.entries(inputs)) await part(store, record, name, bytes);
  await commit(store, record);
}

export async function retire(store, record, reason) {
  // Keep the original run-specific parts, including damaged bytes, for review.
  await store.put(ROOT + "aside/" + crypto.randomUUID() + ".json", JSON.stringify({ reason, record }));
  await store.delete(RECORD);
  console.warn("news_pending_" + reason);
}

export async function clear(store, record) {
  await store.delete(RECORD);
  try { await store.delete(Object.keys(LIMITS).map(name => key(record, name))); }
  catch { console.warn("news_pending_cleanup_failed"); }
}

export async function pending(env) {
  const store = env.TRIAL_STORE, saved = await store.get(RECORD);
  if (!saved) return null;
  if (!Number.isSafeInteger(saved.size) || saved.size > MAX_RECORD) {
    await store.put(ROOT + "aside/" + crypto.randomUUID() + ".invalid", saved.body);
    await store.delete(RECORD);
    console.warn("news_pending_invalid");
    return null;
  }
  const text = await saved.text();
  let record;
  try { record = JSON.parse(text); if (!valid(record)) throw Error(); }
  catch { await retire(store, text, "invalid"); return null; }

  // A crash after state.put must not replay ingestion or consume a new model call.
  const state = await store.head("trial/state.json.gz");
  if (state?.customMetadata?.pending === record.id) {
    let receipt;
    try {
      receipt = JSON.parse(state.customMetadata.receipt);
      if (!Number.isSafeInteger(receipt?.library_written)) throw Error();
    } catch { await retire(store, record, "invalid"); return null; }
    await clear(store, record);
    return { complete: { ...record.summary, ...receipt, resumed: true } };
  }
  const age = Date.now() - Date.parse(record.finished_at);
  const reason = age < 0 || age >= MAX_AGE ? "expired" : record.attempts >= 3 ? "exhausted"
    : record.mode !== mode(env) ? "mode_changed" : null;
  if (reason) { await retire(store, record, reason); return null; }
  record.attempts++;
  await commit(store, record);
  const inputs = {};
  let bundle;
  for (const name of Object.keys(LIMITS)) {
    const spec = record.parts[name];
    if (!spec) continue;
    const object = await store.get(key(record, name));
    const bytes = object?.size === spec.size ? new Uint8Array(await object.arrayBuffer()) : null;
    if (!bytes || bytes.byteLength !== spec.size || await sha(bytes) !== spec.sha256) {
      await retire(store, record, "checksum");
      return null;
    }
    if (name === "bundle") bundle = bytes.buffer;
    else inputs[name] = bytes;
  }
  return { record, bundle, inputs: inputs.news ? inputs : null };
}

export function stateOptions(record, summary) {
  const { library_written, published_articles_written, library_index, live_ingest } = summary;
  const receipt = JSON.stringify({ library_written, published_articles_written, library_index, live_ingest });
  return { customMetadata: { pending: record.id, receipt }, sha256: record.parts.bundle.sha256 };
}
