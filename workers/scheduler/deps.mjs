// Real network clients (GitHub, the public site and API, Brevo mail). Kept free of Cloudflare-only imports so tests can load it.
const UA = 'investedia-scheduler/1 (+https://www.investedia.com)';
const timeout = ms => AbortSignal.timeout(ms);

export function makeDeps(env, fetchImpl = fetch) {
  const gh = (path, init = {}) => fetchImpl(`https://api.github.com/repos/${env.TARGET_REPO}/${path}`, {
    ...init, signal: timeout(10000),
    headers: { authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`, accept: 'application/vnd.github+json', 'x-github-api-version': '2022-11-28', 'user-agent': UA, ...(init.headers || {}) }
  });
  return {
    github: {
      async listRuns(workflow) {
        try {
          const r = await gh(`actions/workflows/${workflow}/runs?per_page=12&exclude_pull_requests=true`);
          const exp = r.headers.get('github-authentication-token-expiration');
          const expiresAt = exp ? new Date(exp.replace(' UTC', 'Z').replace(' ', 'T')).toISOString() : null;
          if (!r.ok) { await r.body?.cancel(); return { ok: false, status: r.status, expiresAt }; }
          const j = await r.json();
          return { ok: true, status: 200, expiresAt, runs: (j.workflow_runs || []).map(x => ({ id: x.id, status: x.status, conclusion: x.conclusion, event: x.event, created_at: x.created_at })) };
        } catch { return { ok: false, status: 0 }; }
      },
      async dispatch(workflow, inputs) {
        try {
          const r = await gh(`actions/workflows/${workflow}/dispatches`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ ref: 'main', inputs }) });
          await r.body?.cancel(); return { status: r.status };
        } catch { return { status: 0 }; }
      }
    },
    http: {
      async getJson(url) {
        try { const r = await fetchImpl(url, { signal: timeout(15000), headers: { 'user-agent': UA, accept: 'application/json' } }); if (!r.ok) { await r.body?.cancel(); return { ok: false, status: r.status }; } return { ok: true, status: 200, json: await r.json() }; }
        catch { return { ok: false, status: 0 }; }
      },
      async status(url) {
        try { const r = await fetchImpl(url, { signal: timeout(10000), headers: { 'user-agent': UA } }); await r.body?.cancel(); return r.status; } catch { return 0; }
      }
    },
    mail: {
      async send({ subject, body }) {
        if (!env.BREVO_API_KEY || !env.ALERT_EMAIL_TO || !env.BREVO_SENDER_EMAIL) { console.warn(JSON.stringify({ cron: 'scheduler', alert_not_emailed: subject })); return true; }
        try {
          const r = await fetchImpl('https://api.brevo.com/v3/smtp/email', { method: 'POST', signal: timeout(10000), headers: { 'api-key': env.BREVO_API_KEY, 'content-type': 'application/json', accept: 'application/json' },
            body: JSON.stringify({ sender: { email: env.BREVO_SENDER_EMAIL, name: 'Investedia scheduler' }, to: [{ email: env.ALERT_EMAIL_TO }], subject, textContent: body, tags: ['scheduler-alert'] }) });
          await r.body?.cancel(); return r.status >= 200 && r.status < 300;
        } catch { return false; }
      }
    }
  };
}

