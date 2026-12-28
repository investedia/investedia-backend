// Exact producer bytes; only these public snapshots may leave private trial storage.
import { bounded } from "./index-publication.mjs";
import { readProducerOutput } from "./live-publication.mjs";
const FILES = { markets: "markets.json", fx: "fx-ecb.json", "news-prices": "news-prices.json" };
export const SNAPSHOT_LIMIT = 4 * 1024 * 1024;

export function snapshotDate(data, job) {
  const value = (job === "markets" || job === "news-prices") ? data?.asof : job === "fx" ? data?.as_of : null;
  const pattern = (job === "markets" || job === "news-prices") ? /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/ : /^\d{4}-\d{2}-\d{2}$/;
  const time = typeof value === "string" && pattern.test(value) ? Date.parse(value) : NaN;
  if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 10) !== value.slice(0, 10) || time > Date.now() + 300000)
    throw new Error("Invalid snapshot date");
  if (job === "news-prices") {
    const rows = Object.entries(data.assets ?? {});
    if (data.held || rows.length < 30 || rows.length > 500 || Array.isArray(data.assets)
        || rows.some(([s, row]) => !/^(?:[A-Za-z0-9.^=-]{1,80}|FRED:[A-Za-z0-9_]{1,64})$/.test(s)
          || row?.s !== s || row.held || typeof row.n !== "string" || !row.n
          || !["stocks", "crypto", "fx", "rate"].includes(row.t)
          || !Array.isArray(row.sp) || row.sp.length < 6 || row.sp.length > 22
          || ![row.p, row.d, row.w, ...row.sp].every(Number.isFinite))) throw Error("Invalid news prices");
  } else if (job === "markets") {
    if (!Array.isArray(data.assets) || !data.assets.length || data.assets.length > 1000
        || data.assets.some(a => typeof a?.s !== "string" || !a.s || a.s.length > 80)
        || new Set(data.assets.map(a => a.s)).size !== data.assets.length) throw new Error("Invalid markets snapshot");
  } else if (job === "fx") {
    if (data.schema !== "investedia.fx-ecb/v1" || !data.usd || Object.keys(data.usd).length < 20
        || Object.entries(data.usd).some(([code, rate]) => !/^[A-Z]{3}$/.test(code) || !Number.isFinite(rate) || rate <= 0))
      throw new Error("Invalid FX snapshot");
  } else throw new Error("Unsupported snapshot");
  return value;
}

export async function publishSnapshot(port, env, job, summary) {
  if (env.DATA_PUBLICATION_ENABLED !== "true" || !env.TRIAL_STORE) throw new Error("Snapshot publication disabled");
  if (job === "hist-data") return publishHistory(port, env.TRIAL_STORE);
  if (!Object.hasOwn(FILES, job))
    throw new Error("Snapshot publication disabled");
  const bytes = await readProducerOutput(port, job, SNAPSHOT_LIMIT);
  const data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  const asOf = snapshotDate(data, job);
  const extra = {};
  if (job === "news-prices") {
    const symbols = Object.keys(data.assets).sort();
    if (Date.now() - Date.parse(asOf) > 2 * 3600000
        || await hash(new TextEncoder().encode(symbols.join(","))) !== summary?.symbols_sha256)
      throw Error("Stale or incomplete news prices");
    extra.count = String(symbols.length);
  }
  const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), x => x.toString(16).padStart(2, "0")).join("");
  const key = "published/data/" + FILES[job], old = await env.TRIAL_STORE.head(key);
  if (old) {
    const previous = old.customMetadata?.asof;
    if (!previous || !Number.isFinite(Date.parse(previous)) || Date.parse(previous) > Date.parse(asOf)) throw new Error("Newer snapshot preserved");
    if (old.size === bytes.byteLength && previous === asOf && old.customMetadata?.sha256 === sha256) return { written: false, as_of: asOf, sha256 };
    if (job === "news-prices" && Date.parse(previous) === Date.parse(asOf)) throw Error("Conflicting prices");
  }
  await env.TRIAL_STORE.put(key, bytes, { httpMetadata: { contentType: "application/json; charset=utf-8" }, customMetadata: { asof: asOf, sha256, ...extra } });
  return { written: true, as_of: asOf, sha256 };
}

const HISTORY = "published/data/hist-data/";
const hash = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
  x => x.toString(16).padStart(2, "0")).join("");

// A single bounded pack and an atomic range directory avoid one R2 write per ticker.
async function publishHistory(port, store) {
  const bytes = await readProducerOutput(port, "hist-data", 12 * 1024 * 1024);
  const decoder = new TextDecoder("utf-8", { fatal: true }), charts = {};
  let newest = 0;
  for (let offset = 0; offset < bytes.length;) {
    let end = bytes.indexOf(10, offset);
    if (end < 0) end = bytes.length;
    const row = bytes.subarray(offset, end);
    if (!row.length || row.length > 65536) throw Error("Invalid chart size");
    const data = JSON.parse(decoder.decode(row)), symbol = data.s;
    if (!/^[A-Z0-9]{1,16}$/.test(symbol) || charts[symbol] || data.held || data.src !== "Yahoo Finance"
        || ![data.hi52, data.lo52].every(Number.isFinite)
        || !["1M","3M","YTD","1Y","5Y"].every(k => data.perf?.[k] === null || Number.isFinite(data.perf?.[k])))
      throw Error("Invalid chart");
    for (const [bars, min] of [[data.daily, 180], [data.weekly, 52]]) {
      if (!Array.isArray(bars) || bars.length < min || bars.length > 400
          || bars.some((r,i) => !Array.isArray(r) || r.length !== 6 || !r.every(Number.isFinite)
            || !Number.isSafeInteger(r[0]) || r[0] <= (i ? bars[i-1][0] : 0) || r[0]*1000 > Date.now()+300000))
        throw Error("Incomplete chart");
    }
    const daily = data.daily.at(-1)[0], weekly = data.weekly.at(-1)[0];
    charts[symbol] = { offset, length: row.length, daily, weekly, sha256: await hash(row) };
    newest = Math.max(newest, daily);
    offset = end + 1;
  }
  const symbols = Object.keys(charts).sort();
  if (await hash(new TextEncoder().encode(symbols.join(","))) !== "08932839ae1d8836b791d513b35fd3d456e7dc96b6958a682f2819cdb71c6d39"
      || Date.now() - newest * 1000 > 4 * 86400000) throw Error("Incomplete or stale history");
  const version = await hash(bytes), as_of = new Date(newest * 1000).toISOString();
  const saved = await store.get(HISTORY + "current.json");
  if (saved) {
    if (!Number.isSafeInteger(saved.size) || saved.size > 65536) throw Error("Invalid history directory");
    const previous = JSON.parse(await saved.text());
    for (const s of symbols) {
      const old = previous.charts[s], next = charts[s];
      if (!Number.isSafeInteger(old.daily) || !Number.isSafeInteger(old.weekly)
          || next.daily < old.daily || next.weekly < old.weekly || (next.daily === old.daily && next.sha256 !== old.sha256))
        throw Error("Newer history preserved");
    }
    if (version === previous.version) return { written: false, as_of, sha256: version };
  }
  const directory = JSON.stringify({ version, size: bytes.length, charts });
  if (directory.length > 65536) throw Error("Oversized history directory");
  await store.put(HISTORY + version, bytes, { sha256: version, customMetadata: { sha256: version } });
  await store.put(HISTORY + "current.json", directory);
  return { written: true, as_of, sha256: version };
}

// Only these two internal inputs and the exact public quote GETs. No ambient credentials.
export async function priceEgress(request, env, upstream = fetch) {
  const deny = () => new Response("Price input unavailable", { status: 403 });
  if (env.TRIAL_ENABLED !== "true" || request.method !== "GET") return deny();
  const url = request.url;
  try {
    if (url === "http://snapshot-input/markets") {
      const obj = await env.TRIAL_STORE.get("published/data/markets.json");
      if (!Number.isSafeInteger(obj?.size) || obj.size < 2 || obj.size > SNAPSHOT_LIMIT) return deny();
      const bytes = await obj.arrayBuffer();
      if (bytes.byteLength !== obj.size || await hash(bytes) !== obj.customMetadata?.sha256
          || snapshotDate(JSON.parse(new TextDecoder().decode(bytes)), "markets") !== obj.customMetadata.asof) return deny();
      return new Response(bytes);
    }
    const news = url === "http://snapshot-input/news";
    if (!news && !/^https:\/\/query1\.finance\.yahoo\.com\/v8\/finance\/chart\/(?:[A-Za-z0-9.=-]|%5E|%3D){1,80}\?range=1mo&interval=1d$/.test(url)
        && !/^https:\/\/fred\.stlouisfed\.org\/graph\/fredgraph\.csv\?id=[A-Za-z0-9_]{1,64}$/.test(url)) return deny();
    const options = { method: "GET", headers: { "User-Agent": "Mozilla/5.0" }, redirect: "manual", signal: AbortSignal.timeout(30000) };
    const response = news ? await env.LIVE_API.fetch("https://api.investedia.com/v1/news", options) : await upstream(url, options);
    if (response.status !== 200) { await response.body?.cancel(); return deny(); }
    return new Response(await bounded(response, news ? 12 * 1024 * 1024 : SNAPSHOT_LIMIT));
  } catch { return deny(); }
}
