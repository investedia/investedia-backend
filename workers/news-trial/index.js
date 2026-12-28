import { runScheduled } from "./scheduled.mjs";
import { publishSnapshot, priceEgress } from "./snapshot-publication.mjs";
import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";
import { checkpoint, checkpointInputs, pending, clear, retire, stateOptions } from "./pending.mjs";
import { prepareLiveInputs, postLiveInputs, OlderFeed } from "./live-publication.mjs";
import { readIndexInput, publishedIds, publishIndexExports } from "./index-publication.mjs";
import { storeTrialLibrary, publishLibraryPage } from "./library.mjs";
import { egress, route, trialTier, trialJob, safeDiagnostic } from "./policy.mjs";

export class TrialEgress extends WorkerEntrypoint {
  fetch(request) {
    if (this.ctx.props.job === "news-prices") return priceEgress(request, this.env);
    if (this.ctx.props.job === "resume") return new Response("Resume offline", { status: 403 });
    if (this.ctx.props.job === "library-index") return readIndexInput(request, this.env);
    return egress(request, this.ctx.props.job === "news" ? this.env.GEMINI_API_KEY : "", this.env.TRIAL_ENABLED === "true", fetch, this.ctx.props.job === "calendar" ? this.env.FRED_API_KEY : "", this.ctx.props.job === "news" && this.env.AZURE_BACKUP_ENABLED === "true" ? { endpoint: this.env.AZURE_OPENAI_ENDPOINT, key: this.env.AZURE_OPENAI_API_KEY } : {});
  }
}
export class NewsTrial extends DurableObject {
  busy = false;
  async startContainer(job) {
    const c = this.ctx.container;
    if (c.running) await c.destroy();
    c.start({ image: c.images.base, instance: "basic", enableInternet: false });
    await c.setInactivityTimeout(15 * 60 * 1000);
    const proxy = this.ctx.exports.TrialEgress({ props: { job } });
    await c.interceptOutboundHttps("*", proxy);
    if (job === "news" && this.env.AZURE_BACKUP_ENABLED === "true" && this.env.AZURE_OPENAI_ENDPOINT && this.env.AZURE_OPENAI_API_KEY) await c.interceptOutboundHttps("azure-backup.invalid", proxy);
    await c.interceptAllOutboundHttp(proxy);
    for (let i = 0; i < 60; i++) {
      try { if ((await c.getTcpPort(8080).fetch("http://container/health")).ok) return c; } catch {}
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error("Container unavailable");
  }
  async buildIndex() {
    const ids = await publishedIds(this.env.TRIAL_STORE);
    const c = await this.startContainer("library-index");
    const result = await c.getTcpPort(8080).fetch("http://container/run?job=library-index", { method: "POST", body: JSON.stringify({ ids }) });
    if (!result.ok) { await result.body?.cancel(); throw new Error("Index generation failed"); }
    const summary = JSON.parse(result.headers.get("X-Trial-Summary"));
    await result.body?.cancel();
    const published = await publishIndexExports({ fetch: request => c.getTcpPort(8080).fetch(request) }, this.env.TRIAL_STORE);
    return { ...summary, ...published };
  }
  async publishIndex() {
    if (this.env.PUBLISH_LIBRARY_ENABLED !== "true") return new Response("Article publication disabled", { status: 409 });
    if (this.busy) return new Response("Trial already running", { status: 409 });
    this.busy = true;
    try { return Response.json(await this.buildIndex()); }
    catch { return Response.json({ error: "index_publication_failed", previous_index_preserved: true }, { status: 502 }); }
    finally { try { if (this.ctx.container.running) await this.ctx.container.destroy(); } finally { this.busy = false; } }
  }
  async publishLibrary() {
    if (this.env.PUBLISH_LIBRARY_ENABLED !== "true") return new Response("Article publication disabled", { status: 409 });
    if (this.busy) return new Response("Trial already running", { status: 409 });
    this.busy = true;
    try {
      const cursor = await this.ctx.storage.get("library:publish:cursor");
      const result = await publishLibraryPage(this.env.TRIAL_STORE, cursor);
      if (result.cursor) await this.ctx.storage.put("library:publish:cursor", result.cursor);
      else await this.ctx.storage.delete("library:publish:cursor");
      return Response.json({ examined: result.examined, written: result.written, done: result.cursor === null });
    } catch {
      return Response.json({ error: "article_publication_failed", existing_articles_preserved: true }, { status: 502 });
    } finally { this.busy = false; }
  }
  async fetch(request = new Request("http://trial/run")) {
    if (new URL(request.url).pathname === "/publish-library-index") return this.publishIndex();
    if (new URL(request.url).pathname === "/publish-library") return this.publishLibrary();
    const job = trialJob(request);
    if (!job) return new Response("Unknown trial job", { status: 400 });
    const prefix = job === "news" ? "trial" : `trial/${job}`;
    let tier = trialTier(request);
    if (!tier) return new Response("Unknown news tier", { status: 400 });
    if (this.busy) return new Response("Trial already running", { status: 409 });
    if (this.env.TRIAL_ENABLED !== "true" || (job === "news" && !this.env.GEMINI_API_KEY)) return new Response("Trial disabled", { status: 409 });
    if (["news", "calendar"].includes(job) && this.env.LIVE_INGEST_ENABLED === "true"
        && (!this.env.LIVE_API || !this.env.LIVE_INGEST_TOKEN?.trim() || /[\r\n]/.test(this.env.LIVE_INGEST_TOKEN.trim()) || (job === "news" && this.env.PUBLISH_LIBRARY_ENABLED !== "true")))
      return new Response("Live ingestion prerequisites missing", { status: 409 });
    this.busy = true;
    const c = this.ctx.container;
    let stage = job === "news" ? "pending" : "seed", record, resumed = false;
    try {
      let result, summary, liveInputs;
      const store = this.env.TRIAL_STORE;
      const saved = job === "news" ? await pending(this.env) : null;
      if (saved?.complete) return Response.json(saved.complete);
      if (saved) {
        resumed = true;
        record = saved.record;
        tier = record.tier;
        result = saved.bundle;
        liveInputs = saved.inputs;
        stage = "resume";
        await this.startContainer("resume");
        const response = await c.getTcpPort(8080).fetch("http://container/run?job=resume&tier=" + tier, {
          method: "POST", body: result, headers: { "X-Live-Export": record.mode === "live" && !liveInputs ? "1" : "0" },
        });
        await response.body?.cancel();
        if (!response.ok) throw Error("Resume failed");
        const original = JSON.parse(response.headers.get("X-Trial-Summary"));
        if (original?.trial !== true || original.tier !== tier || original.finished_at !== record.finished_at
            || original.library_articles !== record.summary.library_articles) throw Error("Resume summary mismatch");
        summary = { ...record.summary, resumed: true };
      } else {
        stage = "seed";
        const seed = await this.env.TRIAL_STORE.get(`${prefix}/state.json.gz`) || await this.env.TRIAL_STORE.get(`${prefix}/state.json`)
          || await this.env.TRIAL_STORE.get(`${prefix}/seed.json.gz`) || await this.env.TRIAL_STORE.get(`${prefix}/seed.json`);
        if (!seed || seed.size > 32 * 1024 * 1024) return new Response("Trial seed missing or too large", { status: 409 });
        stage = "container";
        await this.startContainer(job);
        const port = c.getTcpPort(8080);
        stage = "producer";
        const recover = job === "news" && this.env.ALLOW_STALE_NEWS_STATE === "true"
          && request.headers.get("X-Manual-Recovery") === "1";
        const response = await port.fetch(`http://container/run?tier=${tier}&job=${job}`, { method: "POST", body: await seed.arrayBuffer(), headers: { ...(recover ? { "X-Allow-Stale-News": "1" } : {}), "X-Data-Export": ["markets", "fx", "hist-data", "news-prices"].includes(job) && this.env.DATA_PUBLICATION_ENABLED === "true" ? "1" : "0", "X-Fred-Enabled": job === "calendar" && this.env.FRED_API_KEY ? "1" : "0", "X-Azure-Enabled": job === "news" && this.env.AZURE_BACKUP_ENABLED === "true" && this.env.AZURE_OPENAI_ENDPOINT && this.env.AZURE_OPENAI_API_KEY ? "1" : "0", "X-Live-Export": ["news", "calendar"].includes(job) && this.env.LIVE_INGEST_ENABLED === "true" ? "1" : "0" } });
        if (!response.ok) {
          let failure; try { failure = await response.json(); } catch {}
          if (job === "news" && failure?.error === "stale_state") {
            console.warn("stale_state");
            return Response.json({ error: "stale_state", stage: "seed", tier, production_untouched: true }, { status: 502 });
          }
          const diagnostic = failure?.error === "generation_failed" ? safeDiagnostic(failure.diagnostic) : null;
          if (diagnostic) return Response.json({ error: "trial_failed", stage, tier, diagnostic, production_untouched: true }, { status: 502 });
          throw new Error("Producer failed");
        }
        result = await response.arrayBuffer();
        const bytes = new Uint8Array(result);
        if (bytes.length > 32 * 1024 * 1024 || bytes[0] !== 31 || bytes[1] !== 139) throw new Error("Invalid compressed result");
        const header = response.headers.get("X-Trial-Summary");
        if (!header || header.length > 4096) throw new Error("Invalid summary");
        summary = JSON.parse(header);
        if (summary?.trial !== true || (job === "news" ? summary.tier !== tier : summary.job !== job)) throw new Error("Invalid result");
        if (job === "news") {
          stage = "checkpoint";
          record = await checkpoint(this.env, summary, result);
        }
      }
      if (!liveInputs && ["news", "calendar"].includes(job) && this.env.LIVE_INGEST_ENABLED === "true") {
        stage = "live-export";
        liveInputs = await prepareLiveInputs({ fetch: (url, init) => job === "news" ? c.getTcpPort(8080).fetch(url, init) : c.getTcpPort(8080).fetch(url) }, job);
        if (record) {
          stage = "checkpoint";
          await checkpointInputs(store, record, liveInputs);
        }
      }
      if (["news", "library"].includes(job)) {
        stage = "library";
        // Reacquire the port after each HTTP/1.0 response closes its connection.
        const library = await storeTrialLibrary({ fetch: request => c.getTcpPort(8080).fetch(request) }, this.env.TRIAL_STORE, summary.library_articles);
        summary.library_written = library.written;
        if (job === "news" && this.env.PUBLISH_LIBRARY_ENABLED === "true") {
          const published = await storeTrialLibrary({ fetch: request => c.getTcpPort(8080).fetch(request) }, this.env.TRIAL_STORE, summary.library_articles, "published", this.env.LIVE_INGEST_ENABLED === "true" ? "export" : "saved");
          summary.published_articles_written = published.written;
          stage = "index";
          summary.library_index = await this.buildIndex();
        }
      }
      if (liveInputs) {
        stage = "live-ingest";
        summary.live_ingest = await postLiveInputs(liveInputs, this.env);
      }
      if (["markets", "fx", "hist-data", "news-prices"].includes(job) && this.env.DATA_PUBLICATION_ENABLED === "true") {
        stage = "snapshot-publication";
        summary.published_snapshot = await publishSnapshot({ fetch: request => c.getTcpPort(8080).fetch(request) }, this.env, job, summary);
      }
      // Keep the large archive opaque here; parsing it in the Worker can exhaust memory.
      stage = "storage";
      await this.env.TRIAL_STORE.put(`${prefix}/latest.json.gz`, result, { httpMetadata: { contentType: "application/gzip" } });
      await this.env.TRIAL_STORE.put(`${prefix}/state.json.gz`, result, { httpMetadata: { contentType: "application/gzip" },
        ...(record ? stateOptions(record, summary) : {}) });
      if (record) await clear(store, record);
      return Response.json(summary);
    } catch (error) {
      if (resumed && error instanceof OlderFeed) {
        stage = "superseded";
        try { await retire(this.env.TRIAL_STORE, record, stage); }
        catch { stage = "storage"; }
      }
      return Response.json({ error: "trial_failed", stage, tier, ...(resumed ? { resumed } : {}), production_untouched: this.env.PUBLISH_LIBRARY_ENABLED !== "true" && this.env.LIVE_INGEST_ENABLED !== "true" && this.env.DATA_PUBLICATION_ENABLED !== "true" }, { status: 502 });
    } finally {
      try { if (c.running) await c.destroy(); } finally { this.busy = false; }
    }
  }
}
export default { fetch: route, scheduled: runScheduled };
