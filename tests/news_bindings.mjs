import { readFile } from "node:fs/promises";
// Exercise the real orchestration with platform bindings replaced, not the producer.
const source = (await readFile(new URL("../workers/news-trial/index.js", import.meta.url), "utf8"))
  .replace('import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";',
    'class DurableObject { constructor(ctx, env) { this.ctx=ctx; this.env=env; } } class WorkerEntrypoint {}')
  .replace(/"(\.\/[a-z-]+\.mjs)"/g, (_, path) => JSON.stringify(new URL("../workers/news-trial/" + path, import.meta.url).href));
export const { NewsTrial, TrialEgress } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
