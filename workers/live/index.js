// Investedia live crypto relay (Cloudflare Worker, free plan).
// Visitors call THIS worker (our own subdomain), not Coinbase, so no third party sees their IP.
// One edge-cached snapshot of Coinbase's public market data (top 100 coins) is shared by everyone and refreshed at most every 3 seconds.
const ALLOWED = ['https://investedia.com', 'https://www.investedia.com', 'https://investedia.pages.dev'];
const TTL = 3, TOP = 100;

const cors = (req) => {
  const o = req.headers.get('Origin') || '';
  const ok = ALLOWED.includes(o);
  return { ...(ok ? { 'Access-Control-Allow-Origin': o } : {}), 'Vary': 'Origin', 'Access-Control-Allow-Methods': 'GET, POST, OPTIONS', 'Access-Control-Allow-Headers': 'If-None-Match, Content-Type', 'Access-Control-Max-Age': '86400' };
};

// One call returns every Coinbase spot product with price, 24h change, 24h range, volume and market cap.
async function snapshot() {
  const out = {};
  try {
    const r = await fetch('https://api.coinbase.com/api/v3/brokerage/market/products?product_type=SPOT&limit=1000', { headers: { 'User-Agent': 'Investedia live relay (info@investedia.com)' } });
    if (!r.ok) throw new Error(String(r.status));
    const rows = ((await r.json()).products || []).filter(x => x.quote_currency_id === 'USD' && !x.is_disabled && !x.trading_disabled && +x.price > 0 && +x.approximate_quote_24h_volume > 0 && !/^(USDT|USDC|DAI|PYUSD|EURC|GUSD|PAX|TUSD)$/.test(x.base_currency_id));
    rows.sort((x, y) => (+y.market_cap || 0) - (+x.market_cap || 0) || (+y.approximate_quote_24h_volume) - (+x.approximate_quote_24h_volume));
    for (const x of rows.slice(0, TOP)) out[x.product_id] = { p: +x.price, pc: +x.price_percentage_change_24h || 0, h: +x.high_24h || null, l: +x.low_24h || null, v: Math.round(+x.approximate_quote_24h_volume || 0), mc: Math.round(+x.market_cap || 0), n: (x.base_name || x.base_currency_id).replace(/\s+/g, ' ').trim() };
  } catch { /* upstream error: return what we have (nothing) so the caller serves 503 and the page falls back */ }
  return { t: Date.now(), source: 'Coinbase public market data', ttl: TTL, p: out };
}

// ---- Non-crypto prices, news and globe: /v1 (see v1/). Provider adapters live in providers/. ----
import { refresh, handlePrices, handleStatus } from './v1/prices.js';
import { refreshNews, handleNews, handleGlobe, ingestNews, historyCapabilities } from './v1/news.js';
import { ingestLibrary, handleLibrary } from './v1/library.js';
import { runAlerts, runPriceAlerts, alertsReady, unsubscribe, sendPreview, FREE_SMART } from './v1/alerts.js';
import { handleMarkets } from './v1/markets.js';
import { ingestCalls, readCalls } from './v1/calls.js';
import { joinWaitlist } from './v1/waitlist.js';
import { ingestConnections, readConnections } from './v1/connections.js';
import { ingestCalendar, readCalendar } from './v1/calendar.js';
import { handleGreeting } from './v1/briefing.js';
export { refresh };
const json = (h, status, body, cache = 'no-store') => new Response(JSON.stringify(body), { status, headers: { ...h, 'Content-Type': 'application/json', 'Cache-Control': cache } });

// Secrets may have been saved with lowercase names in Cloudflare (e.g. supabase_service_key): accept both spellings.
const ALIAS = ['SUPABASE_SERVICE_KEY', 'BREVO_API_KEY', 'VAPID_PRIVATE_KEY', 'BREVO_SENDER_EMAIL'];
const withAliases = env => { const out = Object.create(env); for (const k of ALIAS) if (!env[k] && env[k.toLowerCase()]) Object.defineProperty(out, k, { value: env[k.toLowerCase()] }); return out; };
export default {
  async scheduled(event, env0, ctx) {
    const env = withAliases(env0);
    const log = (o) => console.log(JSON.stringify(o)), fail = (k) => (e) => log({ cron: k, error: String(e).slice(0, 200) });
    if (event.cron === '*/5 * * * *') { if (env.NEWS_CRON === 'on') ctx.waitUntil(refreshNews(env).then(r => log({ cron: 'news', fetched: r.fetched, candidates: r.candidates, added: r.added, wrote: r.wrote, gemini_ok: r.gemini_ok, feeds_failed: r.feeds_failed })).catch(fail('news'))); }
    else ctx.waitUntil(refresh(env).then(r => log({ cron: 'prices', ok: r.ok, sent: r.sent, wrote: r.wrote, changed: r.changed, reason: r.reason })).catch(fail('prices'))
      // price-move smart alerts every 10 minutes, from the snapshot the price run just wrote
      .then(async () => { if (!alertsReady(env) || Math.floor(event.scheduledTime / 120e3) % 5) return; let px = null; try { px = JSON.parse(await env.PRICES.get('px'))?.p || null; } catch {} const a = await runPriceAlerts(env, px); if (!a.skipped) log({ cron: 'price-alerts', ...a }); }).catch(fail('price-alerts')));
  },
  async fetch(req, env0, ctx) {
    const env = withAliases(env0);
    const h = cors(req), url = new URL(req.url);
    if (req.method === 'GET' && url.pathname === '/v1/briefing/greeting') {
      const ck = new Request(url.toString()), hit = await caches.default.match(ck);
      if (hit) return new Response(hit.body, { headers: { ...Object.fromEntries(hit.headers), ...h } });
      const res = await handleGreeting(req, env, h);
      if (res.ok) ctx.waitUntil(caches.default.put(ck, res.clone()));
      return res;
    }
    if (req.method === 'POST' && url.pathname === '/v1/ingest/connections') {
      const r=await ingestConnections(req,env);
      if(r.status===200&&r.body.written)ctx.waitUntil(Promise.all(['/v1/connections','/v1/connections?window=48h','/v1/news','/v1/globe','/v1/status'].map(path=>caches.default.delete(new Request(url.origin+path+'#v1')))));
      return json({},r.status,r.body);
    }
    if (req.method === 'GET' && url.pathname === '/v1/connections') {
      if(url.search&&url.search!=='?window=48h')return json(h,400,{error:'unsupported connections window'});
      const recent=url.search==='?window=48h';
      const cache=caches.default,key=new Request(url.origin+'/v1/connections'+url.search+'#v1'),hit=await cache.match(key);
      if(hit){const res=new Response(hit.body,hit);for(const [k,v] of Object.entries(h))res.headers.set(k,v);res.headers.set('Cache-Control','public, max-age=300');res.headers.set('Cloudflare-CDN-Cache-Control','public, max-age=300');return res;}
      const r=await readConnections(env,Date.now(),recent),res=json(h,r.status,r.body,r.status===200?'public, max-age=300':'no-store');
      res.headers.set('Cloudflare-CDN-Cache-Control',r.status===200?'public, max-age=300':'no-store');
      if(r.status===200)ctx.waitUntil(cache.put(key,res.clone()));return res;
    }
    if (req.method === 'POST' && url.pathname === '/v1/ingest/calendar') {
      let r; try { r = await ingestCalendar(req, env); } catch (e) { r = { status: 500, body: { error: 'internal' } }; }
      if (r.status === 200) ctx.waitUntil(caches.default.delete(new Request(url.origin + '/v1/calendar#v1', { method: 'GET' })));
      return json({}, r.status, r.body);
    }
    if (req.method === 'GET' && url.pathname === '/v1/calendar') {
      const cache = caches.default, key = new Request(url.origin + '/v1/calendar#v1', { method: 'GET' }), hit = await cache.match(key);
      if (hit) { const r = new Response(hit.body, hit); for (const [k, v] of Object.entries(h)) r.headers.set(k, v); return r; }
      const r = await readCalendar(env), res = json(h, r.status, r.body, r.status === 200 ? 'public, max-age=300' : 'no-store');
      if (r.status === 200) ctx.waitUntil(cache.put(key, res.clone()));
      return res;
    }
    if (req.method === 'POST' && url.pathname === '/v1/waitlist') {
      if (!ALLOWED.includes(req.headers.get('Origin') || '')) return json(h, 403, { error: 'forbidden' });
      const r = await joinWaitlist(req, env); return json(h, r.status, r.body);
    }
    if (url.pathname.startsWith('/v1/markets/')) {
      const result=await handleMarkets(req,env,ctx);const headers=new Headers(result.headers);
      for(const [name,value] of Object.entries(h))headers.set(name,value);
      return new Response(result.body,{status:result.status,headers});
    }
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: h });
    if (req.method === 'GET' && url.pathname === '/v1/ingest/news/capabilities') return json(h, 200, await historyCapabilities(env));
    if (req.method === 'POST' && url.pathname === '/v1/ingest/news') {
      let r; try { r = await ingestNews(req, env); } catch (e) { console.log(JSON.stringify({ route: 'ingest', error: String(e).slice(0, 200) })); r = { status: 500, body: { error: 'internal' } }; /* details stay in the log above, not in the response */ }
      if (r.status === 200 && r.body.written) ctx.waitUntil(Promise.all(['/v1/news', '/v1/globe'].map(path => caches.default.delete(new Request(url.origin + path + '#v1', { method: 'GET' })))));
      // push alerts for followers (off unless ALERTS_ENABLED and keys are set); never delays or fails the ingest
      if (r.status === 200 && r.body.written && r.body.added?.length) ctx.waitUntil(runAlerts(env, r.body.added).catch(e => console.log(JSON.stringify({ route: 'alerts', error: String(e).slice(0, 200) }))));
      const { added, ...shown } = r.body || {}; return json({}, r.status, added ? { ...shown, added: added.length } : r.body);
    }
    if (req.method === 'POST' && url.pathname === '/v1/ingest/library') {
      let r; try { r = await ingestLibrary(req, env); } catch (e) { console.log(JSON.stringify({ route: 'ingest-library', error: String(e).slice(0, 200) })); r = { status: 500, body: { error: 'internal' } }; }
      return json({}, r.status, r.body);
    }
    if ((req.method === 'GET' || req.method === 'POST') && url.pathname === '/v1/alerts/unsubscribe') {
      const r = await unsubscribe(url, env, req.method).catch(() => ({ status: 500, html: 'Something went wrong.' }));
      return new Response(r.html, { status: r.status, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } });
    }
    if (req.method === 'POST' && url.pathname === '/v1/alerts/preview') {
      const r = await sendPreview(req, env).catch(() => ({ status: 500, body: { error: 'internal' } })); return json({}, r.status, r.body);
    }
    if (req.method === 'GET' && url.pathname === '/v1/alerts/config') {
      // public part of the push setup: the site needs the VAPID public key to subscribe a browser; off until the owner turns alerts on
      return json(h, 200, { data: { enabled: alertsReady(env), vapidPublicKey: alertsReady(env) && env.VAPID_PRIVATE_KEY ? env.VAPID_PUBLIC_KEY : null, freeSmartAlerts: FREE_SMART, smartPeriodDays: 7 } }, 'public, max-age=300');
    }
    if (req.method === 'GET' && url.pathname === '/v1/library') {
      let r; try { r = await handleLibrary(url, env); } catch { r = { status: 500, body: { error: 'internal' } }; }
      return json(h, r.status, r.body, 'public, max-age=300');
    }
    if (req.method === 'POST' && url.pathname === '/v1/ingest/calls') {
      let r; try { r = await ingestCalls(req, env); } catch (e) { console.log(JSON.stringify({ route: 'ingest-calls', error: String(e).slice(0, 200) })); r = { status: 500, body: { error: 'internal' } }; }
      if (r.status === 200 && r.body.written) ctx.waitUntil(caches.default.delete(new Request(url.origin + '/v1/calls#v1', { method: 'GET' })));
      return json({}, r.status, r.body);
    }
    if (req.method === 'GET' && url.pathname === '/v1/calls') {
      // 10 s edge cache; ETag so a browser that already has the latest list gets a tiny 304
      const cache = caches.default, key = new Request(url.origin + '/v1/calls#v1', { method: 'GET' });
      let text, etag, hit = await cache.match(key);
      if (hit) { text = await hit.text(); etag = hit.headers.get('ETag'); }
      else { const r = await readCalls(env); if (!r) return json(h, 404, { error: 'no live calls yet' });
        text = r.text; etag = r.etag ? `"${r.etag}"` : null;
        ctx.waitUntil(cache.put(key, new Response(text, { headers: { 'Content-Type': 'application/json', 'Cache-Control': 'public, max-age=10', ...(etag ? { ETag: etag } : {}) } }))); }
      const base = { ...h, 'Cache-Control': 'public, max-age=10', ...(etag ? { ETag: etag } : {}), 'Access-Control-Expose-Headers': 'ETag' };
      if (etag && req.headers.get('If-None-Match') === etag) return new Response(null, { status: 304, headers: base });
      return new Response(text, { headers: { ...base, 'Content-Type': 'application/json' } });
    }
    if (req.method === 'GET' && ['/v1/prices', '/v1/status', '/v1/news', '/v1/globe'].includes(url.pathname)) {
      // 15 s shared edge cache in front of KV: many visitors cost one KV read per location per 15 s
      const cache = caches.default, key = new Request(url.origin + url.pathname + url.search + '#v1', { method: 'GET' });
      const hit = await cache.match(key);
      if (hit) return new Response(await hit.text(), { headers: { ...h, 'Content-Type': 'application/json', 'Cache-Control': 'public, max-age=15', 'X-Inv-Cache': 'hit' } });
      let r;
      try { r = url.pathname === '/v1/prices' ? await handlePrices(url, env, ctx) : url.pathname === '/v1/news' ? await handleNews(env) : url.pathname === '/v1/globe' ? await handleGlobe(env) : await handleStatus(env); }
      catch (e) { console.log(JSON.stringify({ route: url.pathname, error: String(e).slice(0, 200) })); r = { status: 500, body: { error: 'internal', meta: { state: 'unavailable', version: 1 } } }; }
      const res = json(h, r.status, r.body, r.status === 200 ? 'public, max-age=15' : 'no-store');
      if (r.status === 200) { res.headers.set('X-Inv-State', r.body.meta?.state || 'ok'); ctx.waitUntil(cache.put(key, new Response(JSON.stringify(r.body), { headers: { 'Content-Type': 'application/json', 'Cache-Control': 'public, max-age=15' } }))); }
      return res;
    }
    if (req.method !== 'GET' || url.pathname !== '/ticker') return new Response('Not found', { status: 404, headers: h });
    const cache = caches.default, key = new Request(url.origin + '/__ticker', { method: 'GET' });
    let res = await cache.match(key);
    if (!res) {
      const snap = await snapshot();
      if (!Object.keys(snap.p).length) return new Response(JSON.stringify({ error: 'upstream unavailable' }), { status: 503, headers: { ...h, 'Content-Type': 'application/json', 'Cache-Control': 'no-store' } });
      res = new Response(JSON.stringify(snap), { headers: { 'Content-Type': 'application/json', 'Cache-Control': `public, max-age=${TTL}` } });
      ctx.waitUntil(cache.put(key, res.clone()));
    }
    const body = await res.text();
    return new Response(body, { headers: { ...h, 'Content-Type': 'application/json', 'Cache-Control': `public, max-age=${TTL}` } });
  }
};
