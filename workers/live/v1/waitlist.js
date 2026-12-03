// Pro waitlist: stores an email + consent record in KV. Off unless WAITLIST_ENABLED === 'on'.
// No payments, no accounts, no emails sent from here. Records keyed by SHA-256 of the lowercase email (dedupe).
export const CONSENT_V = 'pro-waitlist-v1';
const EMAIL = /^[^\s@<>()]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}$/;
const MAX_BODY_BYTES = 2048;
const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join('');
const sha = async s => hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)));
export async function joinWaitlist(req, env, now = Date.now()) {
  if (env.WAITLIST_ENABLED !== 'on') return { status: 404, body: { error: 'not found' } };
  const tooLarge = { status: 413, body: { error: 'body too large' } };
  if (Number(req.headers.get('Content-Length')) > MAX_BODY_BYTES) return tooLarge;
  const reader = req.body?.getReader();
  if (!reader) return { status: 400, body: { error: 'invalid body' } };
  let b;
  try {
    const body = new Uint8Array(MAX_BODY_BYTES);
    let length = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (length + value.byteLength > MAX_BODY_BYTES) return tooLarge;
      body.set(value, length);
      length += value.byteLength;
    }
    b = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body.subarray(0, length)));
  } catch { return { status: 400, body: { error: 'invalid body' } }; }
  finally { reader.cancel().catch(() => {}); }
  const email = typeof b?.email === 'string' ? b.email.trim().toLowerCase() : '';
  if (!EMAIL.test(email) || email.length > 254) return { status: 422, body: { error: 'invalid email' } };
  if (b?.consent !== true) return { status: 422, body: { error: 'consent required' } };
  if (b?.website) return { status: 200, body: { ok: true } }; // honeypot: bots fill hidden field
  const ip = req.headers.get('CF-Connecting-IP') || 'x', day = new Date(now).toISOString().slice(0, 10);
  const rk = 'wl-rate:' + (await sha(ip + day)).slice(0, 32);
  const n = Number((await env.PRICES.get(rk)) ?? 0);
  if (!Number.isSafeInteger(n) || n < 0) return { status: 503, body: { error: 'temporarily unavailable' } };
  if (n >= 5) return { status: 429, body: { error: 'too many requests' } };
  await env.PRICES.put(rk, String(n + 1), { expirationTtl: 86400 });
  const key = 'waitlist:' + await sha(email);
  if (!(await env.PRICES.get(key))) await env.PRICES.put(key, JSON.stringify({ email, consent: CONSENT_V, source: String(b.source || '').slice(0, 40), created_at: new Date(now).toISOString() }));
  return { status: 200, body: { ok: true } }; // same answer whether new or existing (no account enumeration)
}
