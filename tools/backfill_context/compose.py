"""Deterministic composer: a free draft built only from pack rows (no model).

Every sentence is copied or minimally framed from one evidence row, so numbers, dates and time layers are correct by
construction. The draft is (1) the zero-cost dry-run output, (2) the baseline the model must beat, and (3) the scaffold
the model rewrites into newsroom prose. Sentences with causal wording or stock AI phrasing are reworded with a fixed
map or dropped; nothing is added.
"""
import re

from .check import AI_STOCK, CAUSAL
from .common import COMPOSER_VERSION, month_year, nice_date

PLAIN = [  # deterministic rewording of the most common stock phrases in backfill summaries
    (r"\bplummet(ed|s|ing)?\b", "fell sharply"), (r"\bplung(ed|es|ing|e)\b", "fell sharply"),
    (r"\bsoar(ed|s|ing)?\b", "rose sharply"), (r"\bskyrocket(ed|s|ing)?\b", "rose sharply"),
    (r"\bamid\b", "during"), (r"\brattl(ed|es|ing|e)\b", "unsettled"), (r"\bunderscor(ed|es|ing|e)\b", "showed"),
    (r"\bhighlight(s|ed|ing)? the\b", "showed the"), (r"\bbolster(ed|s|ing)?\b", "supported"),
    (r"\b([Aa]) (pivotal|crucial)\b", r"\1n important"),
    (r"\brobust\b", "strong"), (r"\bpivotal\b", "important"), (r"\bcrucial\b", "important"), (r"\bnotably,? ", ""),
    (r"\bin the wake of\b", "after"),
]
OFFICIAL = ("policy-rate", "currency", "commodity")
THREAD = ("company-thread", "institution-thread", "related")


def plain(s):
    for pat, rep in PLAIN:
        s = re.sub(pat, rep, s, flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip()


def first_sentence(text):
    m = re.match(r"(.+?[.!?])(\s+[A-Z]|$)", (text or "").strip())
    return (m.group(1) if m else (text or "").strip()).strip()


def clean(s):
    s = plain(s)
    if CAUSAL.search(s) or AI_STOCK.search(s):
        return None
    return s


def lede_text(text, headline):
    """The source's own summary, minus sentences that use stock phrasing (S1); falls back to the headline."""
    keep = [x for x in re.split(r"(?<=[.!?])\s+", plain(text)) if x and not AI_STOCK.search(x)]
    out = " ".join(keep).strip()
    if not out:
        out = plain(headline or "").strip()
        out = out if out and not AI_STOCK.search(out) else ""
    return out  # empty -> X0 -> review queue


def lower_article(s):
    return re.sub(r"^(The|A|An) ", lambda m: m.group(1).lower() + " ", s)


def thread_sentence(r):
    """'In August 2018, <summary sentence>' from a related / company row ('Headline. Summary')."""
    parts = r["text"].split(". ", 1)
    body = first_sentence(parts[1] if len(parts) > 1 and parts[1] else parts[0])
    body = clean(body)
    if not body or len(body.split()) < 6:
        return None
    src = (r.get("source") or {}).get("name")
    tail = f" ({src})" if src else ""
    return f"In {month_year(r['date'])}, {lower_article(body).rstrip('.')}{tail}."


ARCHIVE_DEFECTS = re.compile(r"\bfor the remaining 0 months\b")  # h-archive wording bug, reported to its owner


def official_sentence(r):
    text = " ".join(x for x in re.split(r"(?<=[.!?])\s+", r["text"]) if not ARCHIVE_DEFECTS.search(x))
    s = clean(text)
    return s if s and not r.get("derived") else None


THE = {"United States", "United Kingdom", "Netherlands", "Philippines", "Czech Republic", "United Arab Emirates",
       "Democratic Republic of the Congo", "Republic of the Congo", "Bahamas", "Gambia", "Maldives", "Dominican Republic",
       "Central African Republic", "Solomon Islands", "Marshall Islands", "Comoros", "Seychelles"}


def possessive(name):
    name = ("the " + name) if name in THE else name
    return name + ("'" if name.endswith("s") else "'s")


def indicator_sentence(rows, later=False, country=None):
    by = {}
    for r in rows:
        by.setdefault(r["indicator"], []).append(r)
    out = []
    for name, label in (("growth", "growth"), ("inflation", "consumer-price inflation")):
        rs = sorted(by.get(name, []), key=lambda r: r["year"])[-2:] if not later else sorted(by.get(name, []), key=lambda r: r["year"])[:2]
        if not rs:
            continue
        vals = " and ".join(f"{r['value']:.1f}% in {r['year']}" for r in rs)
        where = country or (re.search(r" in (.+?): ", rs[0]["text"]) or [None, "the country"])[1]
        # always name the country: the filed country is not always the article's subject (e.g. euro-area items)
        out.append((f"World Bank data {'later put' if later else 'show'} {possessive(where)} {label} at {vals}.", [r["record"] for r in rs]))
    return out


LIMITS = {"T3-full": (3, 2, 4, 3), "T2-context": (2, 1, 3, 2), "T1-brief+": (1, 1, 2, 1), "T0-keep": (0, 0, 0, 0)}


def compose(pack):
    max_before, max_off_before, max_after, max_off_after = LIMITS.get(pack["tier"], LIMITS["T2-context"])
    ev = pack["evidence"]
    art = [r for r in ev if r["kind"] == "article"]
    summary = next((r for r in art if r.get("field") == "summary"), None) or art[0]
    src = (pack.get("source") or {}).get("name") or "the source"
    paras = []
    lede = lede_text(summary["text"] or pack["headline"], pack["headline"])
    # no usable summary -> empty event paragraph -> X0 -> review queue (never a placeholder sentence)
    paras.append({"l": "event", "c": [pack["id"]], "t": f"{src} reported on {nice_date(pack['date'])}: {lede}" if lede else ""})

    def pick(time, kinds, n, strong_only=True):
        rows = [r for r in ev if r["time"] == time and r["kind"] in kinds and not r.get("weak") and r["record"] != pack["id"]]
        seen, out = set(), []
        for r in sorted(rows, key=lambda r: r["date"], reverse=(time == "at_time")):
            if r["record"] in seen:
                continue
            seen.add(r["record"])
            out.append(r)
            if len(out) >= n:
                break
        return sorted(out, key=lambda r: r["date"])

    def para(layer, rows, fn):
        sents, cites = [], []
        for r in rows:
            s = fn(r)
            if s:
                sents.append(s); cites.append(r["record"])
        if sents:
            paras.append({"l": layer, "c": cites, "t": " ".join(sents)})

    para("before", pick("at_time", THREAD, max_before), thread_sentence)
    para("before", pick("at_time", OFFICIAL, max_off_before), official_sentence)
    ind_now = [r for r in ev if r["kind"] == "indicator" and r["time"] == "at_time"]
    price_now = [r for r in ev if r["kind"] == "price" and r["time"] == "at_time" and not r.get("gap")]
    ctx, cc = [], []
    for s, c in indicator_sentence(ind_now, country=pack.get('country')):
        ctx.append(s); cc += c
    for r in price_now[:2 if pack["tier"] != "T1-brief+" else 0]:
        t = r["record"].split(":", 1)[1]
        ctx.append(f"In Investedia's weekly price data, {t} closed at {r['value']:g} in the week of {nice_date(r['date'])}.")
        cc.append(r["record"])
    if ctx:
        paras.append({"l": "context", "c": cc, "t": " ".join(ctx)})
    para("later", pick("after", THREAD, max_after), thread_sentence)
    para("later", pick("after", OFFICIAL, max_off_after), official_sentence)
    later_prices = [r for r in ev if r["kind"] == "price" and r["time"] == "after"]
    if later_prices and pack["tier"] in ("T3-full", "T2-context"):
        para("later", later_prices[-2:], lambda r: f"{r['record'].split(':', 1)[1]} weekly close: {r['value']:g} in the week of {nice_date(r['date'])}.")
    retro = [r for r in ev if r["kind"] == "indicator" and r["time"] in ("retro", "after")]
    for s, c in indicator_sentence(retro, later=True, country=pack.get('country'))[: 1 if pack["tier"] == "T1-brief+" else 2]:
        paras.append({"l": "retro", "c": c, "t": s})
    # merge consecutive paragraphs of the same layer
    merged = []
    for p in paras:
        if merged and merged[-1]["l"] == p["l"] and len(merged[-1]["t"].split()) < 90:
            merged[-1] = {"l": p["l"], "c": merged[-1]["c"] + p["c"], "t": merged[-1]["t"] + " " + p["t"]}
        else:
            merged.append(p)
    links = [f"{l['kind']}:{l['id']}" for l in pack["links"] if l["kind"] in ("country", "company", "indicator")]
    cited = {c for p in merged for c in p["c"]}
    links += [f"article:{c}" for c in sorted(cited) if c[:1] in "nh" and c != pack["id"]][:6]
    return {"id": pack["id"], "paragraphs": merged, "computed": [], "links": links, "writer": COMPOSER_VERSION,
            "limits": "Deterministic draft from Investedia records; no model wording.", "removed": []}
