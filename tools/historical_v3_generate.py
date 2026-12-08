"""Azure-written historical articles from v3 evidence records, with strict checks.

The model receives one evidence record (numbered facts, each from a cited
source) and returns JSON: a headline and 3-5 paragraphs, each paragraph listing
the fact IDs it relies on. A draft is accepted by the machine checks only if:

* every paragraph cites existing fact IDs, the first cites the event fact F1,
  and at least 70% of the facts are used;
* every figure in a paragraph appears in the facts that paragraph cites, and
  every figure in the headline appears in the record;
* every month and year mentioned, and every capitalised name, appears in the
  record (no invented people, companies, places or dates);
* it contains no causal, speculative, promotional or advice language unless
  that wording is in the cited facts;
* length and structure fit the newsroom format.

A rejected draft falls back to the deterministic article, so a batch never
loses an event. Accepted drafts still go to editorial review; nothing is
published. Costs are taken from Azure's reported usage through AzureEditor,
which stops on unconfirmed usage.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path

from historical_v3_common import MONTHS, numbers_in, read_jsonl, render_deterministic, to_article, write_jsonl

ROOT = Path(__file__).resolve().parents[1]
PROMPT_VERSION = "historical-v3.8"
MIN_WORDS, MAX_WORDS = 110, 380
MIN_FACT_SHARE = 0.7
BANNED = re.compile(
    r"\b(?:because|due to|driven by|drove|in response to|aim(?:ed|ing)? to|in order to|prompt\w*|"
    r"spark\w*|trigger\w*|fuel\w*|amid|as a result|led to|caus\w*|reflect\w*|"
    r"likely|unlikely|probably|perhaps|expected to|may have|might|could have|appears to|seems|"
    r"investors should|buy|sell(?:ing)? opportunity|bullish|bearish|soar\w*|plung\w*|skyrocket\w*|"
    r"crash\w*|stunning|dramatic\w*|historic|unprecedented|massive|story|stories|"
    r"mark(?:s|ed|ing)? (?:a|an|the)|signal\w*|highlight\w*|underscor\w*|significant\w*|strateg\w*|"
    r"demonstrat\w*|illustrat\w*|aligns?|signif(?:y|ies|ied)|notabl\w*|key|major|ongoing efforts|purpose|"
    r"announc\w*|same date|the theme|event date|country involved|"
    r"analysts|experts|observers|critics)\b", re.IGNORECASE)
SENTENCE_WORDS = {"the", "this", "that", "it", "in", "at", "by", "on", "for", "over", "after", "before",
                  "during", "across", "a", "an", "with", "from", "while", "since", "its", "their", "both",
                  "by", "these", "those", "there", "as", "between", "within", "of", "to", "compared", "under",
                  "when", "then", "such", "each", "according", "data", "figures", "meanwhile", "however",
                  "also", "one", "two", "first", "second", "elsewhere", "overall", "taken", "together",
                  "throughout", "later", "earlier", "comparing", "prior"}
NUMBER_WORDS = re.compile(r"\b(?:three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|"
                          r"twenty|thirty|forty|fifty|hundred|thousand|million|billion|trillion|half|"
                          r"double[ds]?|tripl\w*|quarter)\b", re.IGNORECASE)

INSTRUCTIONS = """You write for Investedia, a financial newsroom (Reuters/Bloomberg register).
Write one historical article using ONLY the numbered facts below. Rules:
- Return JSON only, matching the schema. 3 to 5 paragraphs, 130 to 330 words in total.
- Write AT LEAST {first} separate paragraphs (never fewer): give each group of related facts its own
  paragraph instead of joining them into one long paragraph.
- Each paragraph lists in "facts" the IDs of every fact it uses. Paragraph 1 must use F1.
  Never write fact IDs (F1, F2...) or the word "Facts" in the article text.
- Use at least 70% of the facts. Lead with what happened, then the context.
- Every sentence must restate a fact. Never add a sentence that summarises, interprets or comments
  (no "this marks", "this reflects", "highlights", "significant", "strategy", "the move", "the purpose").
  If the facts run out, stop: a short article is correct, filler is wrong.
- Use each fact once. Never restate in a later paragraph what an earlier paragraph already said.
- A filing date is when a document was filed, not when something was announced or happened:
  never write "announced" unless the facts say so.
- A paragraph's "facts" list must include every fact whose number, date or year appears in that
  paragraph. Do not repeat a date or year from another fact unless you also list that fact.
- Copy every number, date, month and name exactly as written in the facts. Do not round,
  convert, add, subtract or compute anything new. Do not add facts, names, places or dates.
  Name an organisation or source (for example the World Bank) only if that exact name is in the facts.
- Do not explain causes or motives, speculate, predict, or give investment views.
  Avoid words such as because, due to, amid, likely, expected, analysts, soared, plunged.
- Keep source attributions (for example "World Bank data show") where the facts have them.
- Plain, precise sentences. No "story". Headline in sentence case (capital only for the first word and
  names, e.g. "Acme Corp reports revenue of $2 billion for 2015"). Headline: 40 to 110 characters, states the main fact of F1
  and includes one year written in F1 (for annual results, the fiscal year; never add "in <year>"
  on top of it). It may only use numbers and names that appear in the facts.

{plan}
Company names may use ordinary capitalisation (for example "Synaptics" for "SYNAPTICS").
Facts:
{facts}"""


def word_bounds(rec):
    """Length follows the evidence: no padding beyond what the facts support."""
    words = sum(len(f["text"].split()) for f in rec["facts"])
    return max(25, int(words * 0.8)), max(120, int(words * 1.6))


def paragraph_bounds(rec):
    return 2, 5


def prompt_for(rec):
    facts = "\n".join(f"{f['id']}: {f['text']}" for f in rec["facts"])
    low, high = word_bounds(rec)
    first, last = paragraph_bounds(rec)
    ids = [f["id"] for f in rec["facts"]]
    if len(ids) <= 3:   # few facts: the lead takes F1 alone, so the later paragraphs have something new to say
        plan = (f"Paragraph plan: paragraph 1 uses only F1; paragraph 2 uses {' and '.join(ids[1:])}. "
                "Do not mention any fact in more than one paragraph.")
    else:
        plan = (f"Use every fact ({', '.join(ids)}) exactly once, each in the paragraph that cites it; do not drop "
                "any fact. Do not mention any fact in more than one paragraph.")
    return INSTRUCTIONS.replace("{plan}", plan).replace("3 to 5 paragraphs, 130 to 330 words in total.",
                                f"{first} to {last} paragraphs, {low} to {high} words in total; do not pad.").replace("{first}", str(first)).format(date=rec["date"], precision=rec["date_precision"], country=rec["location"]["country"],
                               theme=rec["theme"], facts=facts)


def response_format(rec):
    ids = [f["id"] for f in rec["facts"]]
    return {"type": "json_schema", "json_schema": {"name": "historical_article", "strict": True, "schema": {
        "type": "object", "additionalProperties": False, "required": ["headline", "paragraphs"],
        "properties": {
            "headline": {"type": "string"},
            "paragraphs": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["text", "facts"],
                "properties": {"text": {"type": "string"},
                               "facts": {"type": "array", "items": {"type": "string", "enum": ids}}}}}}}}}


# ------------------------------------------------------------------ checks
def _norm_numbers(text):
    return {n.lstrip("-+") for n in numbers_in(text)}


def _month_years(text):
    return set(re.findall(r"\b(?:%s)\s+\d{4}\b" % "|".join(MONTHS), text))


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


TITLE_WORDS = {"Reports", "Report", "Revenue", "Revenues", "Billion", "Million", "Filing", "Net", "Loss", "Profit",
               "Completes", "Acquisition", "Files", "For", "In", "Of", "And", "To", "With", "Fiscal", "Year", "Annual",
               "Swings", "Posts", "Falls", "Rises", "Jumps", "Drops", "Declines", "Increase", "Decrease", "Sale"}
UP = re.compile(r"\b(?:up|rise[sn]?|rose|higher|increase[sd]?|jump(?:s|ed)?|grow(?:s|th)?|grew|surge[sd]?|gain(?:s|ed)?)\b", re.I)
DOWN = re.compile(r"\b(?:down|fall(?:s|en)?|fell|lower|decrease[sd]?|decline[sd]?|drop(?:s|ped)?|slump(?:s|ed)?|"
                  r"shr[iau]nk\w*)\b", re.I)
STOP = {"the", "a", "an", "of", "in", "on", "for", "and", "to", "its", "it", "was", "were", "with", "by", "at",
        "from", "that", "this", "as", "is", "be", "had", "has", "have", "which", "year", "same", "company"}


def _content(text):
    return {w for w in re.findall(r"[a-z0-9$%.,]+", text.lower().replace(",", "")) if w.strip(".") and w not in STOP}


def check_draft(rec, draft):
    """Return a list of rejection reasons (empty list = passes machine checks)."""
    reasons = []
    if not isinstance(draft, dict) or not isinstance(draft.get("paragraphs"), list) \
            or not isinstance(draft.get("headline"), str):
        return ["malformed"]
    facts = {f["id"]: f["text"] for f in rec["facts"]}
    evidence = " ".join(facts.values()) + " " + rec["headline_seed"] + " " + rec["location"]["country"] \
        + " " + rec["location"]["place"]
    evidence_lower = evidence.lower()
    paragraphs = draft["paragraphs"]
    first, last = paragraph_bounds(rec)
    if not first <= len(paragraphs) <= last:
        reasons.append("paragraph_count")
    used, words, seen_figures = set(), 0, set()
    entity = rec.get("entity") or {}
    entity_words = {w.lower() for n in (entity.get("name"), entity.get("name_at_filing")) if n
                    for w in re.findall(r"[\w&'.-]+", n)}
    for index, paragraph in enumerate(paragraphs):
        if not isinstance(paragraph, dict) or not isinstance(paragraph.get("text"), str):
            reasons.append("malformed")
            continue
        text, cited = paragraph["text"].strip(), paragraph.get("facts") or []
        words += len(text.split())
        if not cited or any(c not in facts for c in cited):
            reasons.append("bad_citation")
            continue
        if index == 0 and "F1" not in cited:
            reasons.append("lead_without_event_fact")
        if index > 0 and set(cited) <= used:
            reasons.append("paragraph_repeats_earlier_facts")
        # dollar amounts only: a rate can legitimately recur ("from 4% to 3%" after an earlier move to 4%)
        figures = set(re.findall(r"\$[\d.,]+(?: (?:billion|million|trillion))?", text))
        if figures & seen_figures:
            reasons.append("figure_repeated:" + ",".join(sorted(figures & seen_figures))[:40])
        seen_figures |= figures
        used.update(cited)
        cited_text = " ".join(facts[c] for c in cited)
        stray = _norm_numbers(text) - _norm_numbers(cited_text)
        if stray:
            reasons.append("number_not_in_cited_facts:" + ",".join(sorted(stray))[:40])
        if _month_years(text) - _month_years(cited_text):
            reasons.append("date_not_in_cited_facts")
        for word in NUMBER_WORDS.findall(text):
            if word.lower() not in cited_text.lower():
                reasons.append("spelled_number:" + word.lower())
        for match in BANNED.finditer(text):
            if match.group(0).lower() not in cited_text.lower():
                reasons.append("banned_wording:" + match.group(0).lower())
        cited_words = _content(cited_text) | _content(rec["location"]["country"])
        for sentence in _sentences(text):
            sw = _content(sentence)
            if len(sw) >= 4 and len(sw & cited_words) / len(sw) < 0.6:
                reasons.append("sentence_not_in_facts:" + sentence[:40])
        for pattern, opposite in ((UP, DOWN), (DOWN, UP)):
            if pattern.search(text) and not pattern.search(cited_text) and opposite.search(cited_text):
                reasons.append("direction_contradicts_facts")
        for sentence in _sentences(text):
            tokens = re.findall(r"[A-Z][\w'’.-]*", sentence)
            first = sentence.split()[0].strip("\"'“(") if sentence.split() else ""
            for token in tokens:
                clean = token.rstrip(".'’").replace("’s", "").replace("'s", "")
                if not clean:
                    continue
                if token == first and (clean.lower() in SENTENCE_WORDS or clean.lower() in evidence_lower):
                    continue
                if clean not in evidence and clean.lower().rstrip(",.") not in entity_words:
                    reasons.append("name_not_in_evidence:" + clean[:30])
    low, high = word_bounds(rec)
    if not low <= words <= high:
        reasons.append(f"length:{words} outside {low}-{high}")
    if len(used) < MIN_FACT_SHARE * len(facts):
        reasons.append("too_few_facts_used")
    headline = draft["headline"].strip()
    if not 20 <= len(headline) <= 120:
        reasons.append("headline_length")
    years = set(re.findall(r"\b(?:19|20)\d\d\b", rec["facts"][0]["text"])) | {rec["date"][:4]}
    if not any(y in headline for y in years):
        reasons.append("headline_without_year")
    if _norm_numbers(headline) - _norm_numbers(evidence):
        reasons.append("headline_number_not_in_evidence")
    if BANNED.search(headline):
        reasons.append("headline_banned_wording")
    if any(w in TITLE_WORDS for w in headline.split()[1:]):
        reasons.append("headline_title_case")
    all_facts = " ".join(facts.values())
    for pattern, opposite in ((UP, DOWN), (DOWN, UP)):
        if pattern.search(headline) and not pattern.search(all_facts) and opposite.search(all_facts):
            reasons.append("headline_direction_contradicts_facts")
    return sorted(set(reasons))


def to_v3_article(rec, draft, model):
    body = [p["text"].strip() for p in draft["paragraphs"]]
    citations = [sorted(set(p["facts"])) for p in draft["paragraphs"]]
    return to_article(rec, draft["headline"].strip(), body, writer="azure", model=model, fact_citations=citations)


# ------------------------------------------------------------------ batch
def run_batch(records, editor, model, *, deadline=None):
    """Generate, check and fall back. Returns (articles, results)."""
    articles, results = [], []
    for rec in records:
        if deadline and time.monotonic() > deadline:
            break
        started = time.monotonic()
        draft = editor(prompt_for(rec)) if editor else None
        reasons = check_draft(rec, draft) if editor else ["no_model"]
        if not reasons:
            articles.append(to_v3_article(rec, draft, model))
        else:
            articles.append(render_deterministic(rec))
        results.append({"event_id": rec["event_id"], "theme": rec["theme"], "region": rec["location"]["region"],
                        "year": rec["date"][:4], "accepted_by_checks": not reasons, "reasons": reasons,
                        "seconds": round(time.monotonic() - started, 3), "draft": draft})
    return articles, results


def summarise(results, editor, model, elapsed):
    accepted = sum(r["accepted_by_checks"] for r in results)
    reasons = Counter(reason.split(":")[0] for r in results for reason in r["reasons"])
    usage = dict(editor.budget.usage) if editor else {}
    spent = round(editor.spent, 8) if editor else 0.0
    return {"prompt_version": PROMPT_VERSION, "model": model, "records": len(results),
            "accepted_by_checks": accepted, "acceptance_rate": round(accepted / len(results), 4) if results else 0,
            "rejection_reasons": dict(reasons.most_common()), "usage": usage, "cost_usd_upper": spent,
            "cost_per_accepted_usd": round(spent / accepted, 6) if accepted else None,
            "seconds": round(elapsed, 1), "articles_per_minute": round(len(results) / (elapsed / 60), 1) if elapsed else None}


def _gdelt():
    spec = importlib.util.spec_from_file_location("gdelt_backfill", ROOT / "tools/gdelt-backfill.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    """Actions entry point. The workflow reserves the cap on the ledger first."""
    model = os.environ["HISTORICAL_V3_MODEL"]
    cap = int(os.environ["HISTORICAL_V3_MICROUSD"]) / 1_000_000
    records = read_jsonl(ROOT / os.environ["HISTORICAL_V3_PACKET"])
    output = Path(os.environ["HISTORICAL_V3_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    editor = None
    if model != "deterministic":
        reservation = json.loads(Path(os.environ["HISTORICAL_V3_RESERVATION"]).read_text())
        if reservation.get("reserved_microusd") != int(os.environ["HISTORICAL_V3_MICROUSD"]):
            raise SystemExit("Ledger reservation does not match the batch cap")
        gdelt = _gdelt()
        from historical_draft_validation import MODEL_CONFIG
        os.environ["AZURE_PILOT_EXPECTED_RESPONSE_MODEL"] = MODEL_CONFIG[model][0]
        budget = gdelt.Budget(None, min(400, len(records)))
        editor = gdelt.AzureEditor(os.environ["AZURE_OPENAI_ENDPOINT"], os.environ["AZURE_OPENAI_API_KEY"], model,
                                   budget, cap, model=model, max_output_tokens=900)
        editor.response_format = None  # set per record below
    articles, results = [], []
    try:
        for rec in records:
            if editor:
                editor.response_format = response_format(rec)
            batch_articles, batch_results = run_batch([rec], editor, model)
            articles += batch_articles
            results += batch_results
    except Exception as error:  # BudgetExceeded or unknown usage: stop, keep what we have
        results.append({"stopped": type(error).__name__, "reason": str(error)[:200]})
    finally:
        done = [r for r in results if "event_id" in r]
        report = summarise(done, editor, model, time.monotonic() - started)
        report.update(run="/".join(os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")),
                      usage_confirmed=bool(editor) and editor.budget.calls == editor.budget.usage_known_calls
                      and not any(c.get("usage_unconfirmed") for c in editor.budget.call_log),
                      calls=editor.budget.calls if editor else 0,
                      # Calls with unknown usage (failed or no usage figure), charged at their pre-call worst case.
                      unknown_calls=getattr(editor.budget, "bounded_calls", 0) if editor else 0,
                      unknown_reserved_microusd=math.ceil(getattr(editor.budget, "bounded_usd", 0.0) * 1_000_000)
                      if editor else 0,
                      usage_bounded=bool(editor) and editor.budget.calls == editor.budget.usage_known_calls
                      + getattr(editor.budget, "bounded_calls", 0)
                      and not any(c.get("usage_unconfirmed") for c in editor.budget.call_log),
                      stop=[r for r in results if "stopped" in r])
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        write_jsonl(output / "results.jsonl.gz", done)
        write_jsonl(output / "articles.jsonl.gz", articles)


if __name__ == "__main__":
    main()
