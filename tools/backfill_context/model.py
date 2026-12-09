"""Writer and verifier prompts, response parsing, and transports (dry / replay / azure).

The model never sees anything but the pack rows and the deterministic draft. It returns JSON paragraphs that cite row
ids (E1, E2 …); the runner maps them to record ids and runs the deterministic checker before anything else.
"""
import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request

from .common import PROMPT_VERSION, nice_date
from .compose import compose

# USD per 1M tokens: input, cached input, output (Azure Global list price; confirm against the ledger tariff)
PRICES = {"gpt-4.1-mini": (0.40, 0.10, 1.60), "gpt-4.1-nano": (0.10, 0.025, 0.40)}
LEDGER_MODEL = {"gpt-4.1-mini": "gpt-4.1-mini-2025-04-14", "gpt-4.1-nano": "gpt-4.1-nano-2025-04-14"}
MAX_OUT = {"T3-full": 1100, "T2-context": 800, "T1-brief+": 500, "T0-keep": 300}
VERIFY_MAX_OUT = 200
API_VERSION = "2024-10-21"

WRITER_RULES = """You write historical context for one Investedia news article. Newsroom register, plain English.
Use ONLY the evidence rows given. Never use your own knowledge. Never add a number, date, name or event that is not in a cited row.
Return JSON: {"paragraphs":[{"l":LAYER,"c":["E1",...],"t":TEXT}],"computed":[{"expr":"a/b-1","result":"-25.5%","used_as":"about a quarter"}]}
LAYER is one of: event, before, context, later, retro. Order: event first; before/context use only rows marked at_time;
later/retro use rows marked after or retro and come last. Every paragraph cites the rows it uses (c).
Rules:
- event: what the article reports, attributed to the source ("..., Reuters reported on 3 May 2019").
- Cause and effect (because, due to, led to, driven by, triggered, as a result, sparked, fuelled) only in the event paragraph and only attributed to the source. Elsewhere put events side by side without causal words.
- No market reaction unless a cited row gives it. No forecasts of your own. No advice.
- Numbers: copy them from the rows (rounding is fine). Any new number you calculate must be listed in computed with its formula.
- Banned words: amid, underscore, highlight the, landscape, navigate, pivotal, testament, delve, crucial, notably, robust, bolster, seamless, soar, plunge, skyrocket, rattle, in the wake of, paving the way, game-changer, signals a/that, reflects a/the, marked a significant. Say "article", never "story".
- Length: TARGET words. Shorter is fine when rows run out; never pad. No headings, no bullet points, no conclusion paragraph.
- Rows marked weak or unrelated to this article's subject: leave them out.
You get a deterministic DRAFT that already passes the rules. Rewrite it into natural prose, drop repetitive or irrelevant sentences, keep citations correct."""

VERIFY_RULES = """You check sentences against evidence rows. For each numbered sentence, decide whether every fact in it is stated
in its cited rows (paraphrase is fine; rounding is fine; calculations listed under computed are fine).
Return JSON {"unsupported":[sentence numbers],"notes":"short reason"}. Return {"unsupported":[]} when all are supported."""

TARGET_WORDS = {"T3-full": "250-450", "T2-context": "180-300", "T1-brief+": "90-180", "T0-keep": "60-110"}


def row_line(r):
    flag = " weak" if r.get("weak") else ""
    src = (r.get("source") or {}).get("name") or ""
    return f"{r['eid']}|{r['time']}{flag}|{r['date']}|{r['kind']}|{src}|{(r['text'] or '').strip()}"


def writer_messages(pack, draft=None, issues=None):
    draft = draft or compose(pack)
    eid_of = {}
    for r in pack["evidence"]:
        eid_of.setdefault(r["record"], r["eid"])
    d = {"paragraphs": [{"l": p["l"], "c": [eid_of.get(c, c) for c in p["c"]], "t": p["t"]} for p in draft["paragraphs"]]}
    user = (f"ARTICLE {pack['id']} · {nice_date(pack['date'])} · {pack.get('country') or ''} · source: "
            f"{(pack.get('source') or {}).get('name')}\nHEADLINE: {pack['headline']}\nTARGET: {TARGET_WORDS[pack['tier']]} words\n"
            "EVIDENCE (eid|time|date|kind|source|text):\n" + "\n".join(row_line(r) for r in pack["evidence"]) +
            "\nDRAFT:\n" + json.dumps(d, ensure_ascii=False))
    if issues:
        user += "\nYOUR PREVIOUS ANSWER FAILED THESE CHECKS; fix them:\n" + "\n".join(f"- {r} paragraph {i}: {m}" for r, i, m in issues[:12])
    return [{"role": "system", "content": WRITER_RULES}, {"role": "user", "content": user}]


def verify_messages(pack, art):
    rows = {}
    for r in pack["evidence"]:
        rows.setdefault(r["record"], []).append(r)
    lines, n = [], 0
    for p in art["paragraphs"]:
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", p["t"]):
            n += 1
            lines.append(f"S{n} [{p['l']}] cites {','.join(p['c'])}: {s}")
    ev = "\n".join(row_line(r) + f" (record {r['record']})" for rec in {c for p in art["paragraphs"] for c in p["c"]}
                   for r in rows.get(rec, []))
    comp = json.dumps(art.get("computed") or [])
    return [{"role": "system", "content": VERIFY_RULES},
            {"role": "user", "content": f"EVIDENCE:\n{ev}\nCOMPUTED: {comp}\nSENTENCES:\n" + "\n".join(lines)}]


def parse_writer(pack, text):
    """Model JSON -> article dict with record ids. Raises ValueError on malformed output."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON object")
    obj = json.loads(m.group(0))
    rec = {r["eid"]: r["record"] for r in pack["evidence"]}
    paras = []
    for p in obj.get("paragraphs") or []:
        cites = []
        for c in p.get("c") or []:
            c = str(c)
            cites.append(rec.get(c, c))
        paras.append({"l": p.get("l"), "c": list(dict.fromkeys(cites)), "t": (p.get("t") or "").strip()})
    comp = [c for c in obj.get("computed") or [] if isinstance(c, dict) and {"expr", "result"} <= set(c)]
    for c in comp:
        c.setdefault("used_as", "")
    return {"id": pack["id"], "paragraphs": paras, "computed": comp}


def est_tokens(messages):
    return sum(len(m["content"].encode()) for m in messages) // 3 + 16


def cost(model, tin, tout, cached=0):
    i, c, o = PRICES[model]
    return ((tin - cached) * i + cached * c + tout * o) / 1e6


class Reply:
    __slots__ = ("text", "tin", "tout", "cached", "latency", "request_id", "usage_confirmed")

    def __init__(self, text, tin, tout, cached=0, latency=0.0, request_id=None, usage_confirmed=True):
        self.text, self.tin, self.tout, self.cached = text, tin, tout, cached
        self.latency, self.request_id, self.usage_confirmed = latency, request_id, usage_confirmed


class DryTransport:
    """Zero-cost stand-in: returns the deterministic draft as the 'model' answer, with token counts estimated from the
    real request so throughput and cost projections use realistic sizes. Makes no network requests.
    Results are stored under "dry:<model>" so a free draft is never mistaken for model output or skipped by a paid run."""
    paid = False
    label = "dry"

    def __init__(self, latency=0.0):
        self.latency = latency

    async def chat(self, model, messages, max_tokens, pack=None, kind="write"):
        if self.latency:
            await asyncio.sleep(self.latency)
        if kind == "verify":
            text = '{"unsupported":[]}'
        else:
            a = compose(pack)
            eid_of = {}
            for r in pack["evidence"]:
                eid_of.setdefault(r["record"], r["eid"])
            text = json.dumps({"paragraphs": [{"l": p["l"], "c": [eid_of.get(c, c) for c in p["c"]], "t": p["t"]}
                                              for p in a["paragraphs"]], "computed": []}, ensure_ascii=False)
        return Reply(text, est_tokens(messages), min(max_tokens, len(text.encode()) // 4 + 8), 0, self.latency)


class ReplayTransport:
    """Answers from a recorded JSONL file {key, text, tin, tout} keyed by article id + kind; for tests and re-checks."""
    paid = False

    def __init__(self, path):
        self.rec = {}
        with open(path) as f:
            for line in f:
                o = json.loads(line)
                self.rec[(o["id"], o.get("kind", "write"))] = o

    async def chat(self, model, messages, max_tokens, pack=None, kind="write"):
        o = self.rec.get((pack["id"], kind))
        if not o:
            raise RuntimeError("replay_missing")
        return Reply(o["text"], o.get("tin", est_tokens(messages)), o.get("tout", 0))


class AzureTransport:
    """Azure OpenAI chat completions over HTTPS (stdlib only). Usage must come back from the provider; a reply without
    usage is marked unconfirmed and the runner stops new spending (same rule as backend #148)."""
    paid = True

    def __init__(self, endpoint, key, deployments, timeout=90):
        if not str(endpoint).startswith("https://") or not key:
            raise ValueError("azure_settings_invalid")
        self.endpoint, self.key, self.deployments, self.timeout = endpoint.rstrip("/"), key, deployments, timeout

    def _post(self, url, body):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"api-key": self.key, "Content-Type": "application/json"})
        t = time.time()
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.load(r)
            rid = r.headers.get("apim-request-id") or r.headers.get("x-request-id")
        return data, time.time() - t, rid

    async def chat(self, model, messages, max_tokens, pack=None, kind="write"):
        dep = self.deployments.get(model)
        if not dep or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", dep):
            raise ValueError("deployment_missing")
        url = f"{self.endpoint}/openai/deployments/{dep}/chat/completions?api-version={API_VERSION}"
        body = {"messages": messages, "max_tokens": max_tokens, "temperature": 0.2,
                "response_format": {"type": "json_object"}}
        try:
            data, latency, rid = await asyncio.to_thread(self._post, url, body)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(float(e.headers.get("retry-after") or 5)) from None
            raise RuntimeError(f"http_{e.code}") from None
        u = data.get("usage") or {}
        ok = isinstance(u.get("prompt_tokens"), int) and isinstance(u.get("completion_tokens"), int)
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0) if ok else 0
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return Reply(text, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), cached, latency, rid, ok)


class RateLimited(Exception):
    def __init__(self, wait):
        super().__init__(f"rate_limited_{wait}")
        self.wait = wait


def azure_from_env():
    deps = {"gpt-4.1-mini": os.environ.get("AZURE_OPENAI_DEPLOYMENT_MINI") or os.environ.get("AZURE_OPENAI_DEPLOYMENT") or "gpt-4.1-mini",
            "gpt-4.1-nano": os.environ.get("AZURE_OPENAI_DEPLOYMENT_NANO") or "gpt-4.1-nano"}
    return AzureTransport(os.environ.get("AZURE_OPENAI_ENDPOINT", ""), os.environ.get("AZURE_OPENAI_API_KEY", ""), deps)


__all__ = ["PRICES", "LEDGER_MODEL", "MAX_OUT", "VERIFY_MAX_OUT", "PROMPT_VERSION", "writer_messages", "verify_messages",
           "parse_writer", "est_tokens", "cost", "DryTransport", "ReplayTransport", "AzureTransport", "RateLimited",
           "azure_from_env", "Reply"]
