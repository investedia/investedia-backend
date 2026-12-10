// Investedia news scheduler: asks GitHub to start the news robots on time, never twice, and checks the articles arrive.
// Separate from the live price Worker on purpose: a bug here can never touch prices. See README.md for setup.
import { DurableObject } from 'cloudflare:workers';
import { tick, freshState } from './engine.mjs';
import { MIN } from './core.mjs';
import { makeDeps } from './deps.mjs';

const readConfig = env => ({
  enabled: env.SCHEDULER_ENABLED === 'true',
  dispatch: env.DISPATCH_ENABLED === 'true',          // false = observe only: decide and report, never call GitHub's dispatch API
  newsUrl: env.NEWS_URL || 'https://api.investedia.com/v1/news',
  globeUrl: env.GLOBE_URL || 'https://api.investedia.com/v1/globe',
  siteUrl: (env.SITE_URL || 'https://www.investedia.com').replace(/\/$/, '')
});
export class SchedulerState extends DurableObject {
  async run() {
    const now = Date.now(), lease = await this.ctx.storage.get('lease');
    if (lease && lease > now) return { busy: true };                 // a previous pass is still running: skip, never overlap
    await this.ctx.storage.put('lease', now + 4 * MIN);
    try {
      const state = (await this.ctx.storage.get('state')) || freshState();
      const { state: next, log } = await tick({ now, state, deps: makeDeps(this.env), config: readConfig(this.env) });
      await this.ctx.storage.put('state', next);
      for (const l of log) console.log(JSON.stringify({ cron: 'scheduler', ...l }));
      return { ok: true };
    } finally { await this.ctx.storage.delete('lease'); }
  }
  async status() {
    const s = (await this.ctx.storage.get('state')) || freshState(), n = s.news;
    return { lastTick: s.lastTick, jobs: s.jobs, token: { status: s.token.status, expiresAt: s.token.expiresAt },
      news: { feedAgeMin: n.feedAgeMin, archiveLagHours: n.archiveLagHours, lastVerified: n.lastVerified, tracking: Object.keys(n.items).length },
      activeAlerts: Object.keys(s.alerts.keys) };
  }
}

const same = (a, b) => { if (a.length !== b.length) return false; let d = 0; for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i); return d === 0; };
export default {
  async scheduled(event, env) { await env.SCHEDULER.get(env.SCHEDULER.idFromName('main')).run(); },
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname !== '/status' || req.method !== 'GET' || !env.STATUS_TOKEN) return new Response('Not found', { status: 404 });
    if (!same(req.headers.get('authorization') || '', `Bearer ${env.STATUS_TOKEN}`)) return new Response('Unauthorized', { status: 401 });
    return Response.json(await env.SCHEDULER.get(env.SCHEDULER.idFromName('main')).status(), { headers: { 'cache-control': 'no-store' } });
  }
};
