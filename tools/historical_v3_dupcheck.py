"""Duplicate check for historical evidence events against the published news archive (4 Dec 2026).

Replaces the keyword rule of backfill16_reconcile.archive_dup, which matched a country or company token plus a
generic keyword and so dropped unrelated articles (a Fed hike against a gold-price headline, a Korean policy-rate
change against "lowest fertility rate", a Gold.com acquisition against "China central bank buys gold").

Each event gets one verdict per archive headline in its date window, and the strongest verdict wins:
  duplicate  the headline reports the same action by the same entity (same central bank and same direction;
             same company, by full distinctive name or ticker, and the same kind of corporate event).
             Only this verdict may keep an event out of generation, and even then it is listed for review.
  possible   same entity and topic, but the match is weak (short or common-word company name, a market wrap
             naming several companies, a mortgage/lending rate rather than the policy rate, direction unclear).
             Never dropped: goes to editorial review.
  related    the headline is about something else that follows from the event (market reaction "after the Fed
             cut", a preview "expected to hike", a commercial bank repricing). Kept, linked as related coverage.
  distinct   no match.
No network, no models. Deterministic.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

WINDOW = 3                      # days either side of the event date
RESULTS_WINDOW = 7              # annual/quarterly results are often reported a few days apart
RESULTS_TYPES = {"revenue-surge", "revenue-slump", "earnings-loss", "earnings-turnaround"}
RANK = {"distinct": 0, "related": 1, "possible": 2, "duplicate": 3}


def norm(text):
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower().replace("’", "'").replace("'", "")).split()


def phrase_in(phrase, words):
    """Contiguous word-sequence match."""
    n = len(phrase)
    return n > 0 and any(words[i:i + n] == phrase for i in range(len(words) - n + 1))


# ---------------------------------------------------------------- archive
class Archive:
    """Published news archive (frontend library-index all-*.json), indexed by day."""

    def __init__(self, index_dir):
        self.by_day = defaultdict(list)
        for path in sorted(Path(index_dir).glob("all-*.json")):
            for row in json.loads(path.read_text()):
                t = (row.get("t") or "")[:10]
                if len(t) == 10:
                    self.by_day[t].append(row)
        self.rows = sum(len(v) for v in self.by_day.values())

    def window(self, day, days):
        d0 = date.fromisoformat(day)
        for k in range(-days, days + 1):
            yield from self.by_day.get((d0 + timedelta(days=k)).isoformat(), ())


# ---------------------------------------------------------------- policy rates
UP = r"\b(raise[sd]?|raising|hikes?|hiked|hiking|lifts?|lifted|increase[sd]?|ups|tighten(s|ed)?|jumbo|rises?|rose)\b"
DOWN = r"\b(cuts?|cutting|slash(es|ed)?|lowers?|lowered|reduces?|reduced|eases?|eased|trims?|trimmed)\b"
HOLD = r"\b(holds?|held|keeps?|kept|unchanged|pauses?|steady)\b"
RATE = r"\b(policy rate|key rate|key interest rate|benchmark (interest |lending )?rate|interest rates?|rates?|repo rate|base rate|cash rate|lpr|loan prime rate|selic|basis points|bps)\b"
OTHER_RATE = r"\b(fertility|inflation|tax|exchange|unemployment|jobless|mortgage|prime|deposit|lending|loan|savings|birth|growth|tariff|wage|vacancy|participation|interbank)\s+rates?\b"
PREVIEW = r"\b(expect\w*|set for|sees?|outlook|hopes?|flags?|advocat\w*|urges?|calls? for|on tap|on the eve|ponders?|likely|set to|poised|may|might|could|would|will|tipped|bets?|ahead of|awaits?|awaiting|weighs?|signals?|forecast|poll|survey|preview|ready to|looks ready|to (hike|cut|raise|lower))\b|\?"
SUBORDINATE = r"\b(after|as|following|amid|despite|post|before|over|on the back of|on)\b|;|\|| - "
CB_ALIASES = {
    "US": ["fed", "federal reserve", "fomc", "us central bank"], "GB": ["bank of england", "boe"],
    "XM": ["ecb", "european central bank"], "JP": ["bank of japan", "boj"], "AU": ["rba", "reserve bank of australia"],
    "NZ": ["rbnz", "reserve bank of new zealand"], "CA": ["bank of canada", "boc"], "IN": ["rbi", "reserve bank of india"],
    "CN": ["pboc", "peoples bank of china", "lpr", "loan prime rate"], "KR": ["bank of korea", "bok"],
    "ID": ["bank indonesia", "bi rate"], "PH": ["bsp", "bangko sentral"], "MY": ["bank negara", "bnm", "opr"],
    "TH": ["bank of thailand", "bot"], "BR": ["copom", "selic", "banco central do brasil"],
    "MX": ["banxico", "bank of mexico"], "CL": ["central bank of chile"], "PE": ["central reserve bank of peru", "bcrp"],
    "CO": ["banco de la republica"], "ZA": ["sarb", "south african reserve bank"], "NO": ["norges bank"],
    "SE": ["riksbank"], "CH": ["snb", "swiss national bank"], "IL": ["bank of israel"],
    "SA": ["sama", "saudi central bank"], "MA": ["bank al maghrib", "bank of morocco"], "TR": ["cbrt"],
    "PL": ["nbp", "national bank of poland"], "HU": ["mnb", "national bank of hungary"],
    "CZ": ["cnb", "czech national bank"], "RO": ["bnr", "national bank of romania"], "RU": ["bank of russia"],
    "DK": ["danmarks nationalbank"], "IS": ["central bank of iceland"], "HK": ["hkma"],
}
DEMONYM = {"US": ["us", "u s", "american"], "GB": ["uk", "british", "britain"], "XM": ["euro zone", "eurozone", "euro area"],
           "AU": ["australian", "australias"], "NZ": ["nz", "new zealands"], "IN": ["indian", "indias"],
           "CN": ["chinese", "chinas"], "KR": ["south korea", "korean", "south koreas"], "ID": ["indonesian", "indonesias"],
           "PH": ["philippine", "philippines"], "MY": ["malaysian", "malaysias"], "TH": ["thai", "thailands"],
           "BR": ["brazilian", "brazils"], "MX": ["mexican", "mexicos"], "ZA": ["south african", "south africas"],
           "CH": ["swiss"], "NO": ["norwegian", "norways"], "SE": ["swedish", "swedens"], "IL": ["israeli", "israels"],
           "SA": ["saudi"], "TR": ["turkish", "turkeys"], "PL": ["polish", "polands"], "HU": ["hungarian"],
           "CZ": ["czech"], "RO": ["romanian", "romanias"], "RU": ["russian", "russias"], "JP": ["japanese", "japans"],
           "CA": ["canadian", "canadas"], "CL": ["chilean", "chiles"], "PE": ["peruvian", "perus"],
           "CO": ["colombian", "colombias"], "DK": ["danish", "denmarks"], "MA": ["moroccan", "moroccos"]}


def _mentions_bank(words, rec):
    cc = rec["countries"][0]
    bank = norm((rec.get("dedupe_terms") or [""])[0])
    if bank and phrase_in(bank, words):
        return True
    if any(phrase_in(norm(a), words) for a in CB_ALIASES.get(cc, [])):
        return True
    places = [norm(rec["location"]["country"])] + [norm(d) for d in DEMONYM.get(cc, [])]
    named = any(phrase_in(p, words) for p in places if p)
    text = " ".join(words)
    return named and bool(re.search(r"\bcentral banks?\b|\bcbank\b|\bmonetary\b|" + RATE, text))


def policy_verdict(rec, head):
    words = norm(head)
    text = " ".join(words)
    if not _mentions_bank(words, rec):
        return "distinct"
    if not re.search(RATE, text):
        return "distinct"
    rate = rec.get("rate") or {}
    try:
        up = float(rate.get("new")) > float(rate.get("previous", rate.get("prev")))
    except (TypeError, ValueError):
        up = None
    said_up, said_down = bool(re.search(UP, text)), bool(re.search(DOWN, text))
    if re.search(OTHER_RATE, text) and not re.search(r"\b(policy|key|benchmark|repo|cash|base) (interest )?rate", text):
        return "possible" if (said_up or said_down) else "distinct"
    # Main clause only: "Sensex slips after RBI hikes rate" is a market article, not the decision.
    main = " ".join(norm(re.split(SUBORDINATE, head.lower(), maxsplit=1)[0]))
    if not _mentions_bank(main.split(), rec) and not re.search(r"\bcentral banks?\b", main):
        return "related"
    if re.search(PREVIEW, head.lower()):
        return "related"
    if up is None or not (said_up or said_down):
        return "possible"
    if (up and said_up and not said_down) or (not up and said_down and not said_up):
        return "duplicate"
    if (up and said_down and not said_up) or (not up and said_up and not said_down):
        return "distinct"        # opposite move: a different decision
    return "possible"


# ---------------------------------------------------------------- companies (SEC)
LEGAL = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "llc", "lp", "l", "p",
         "sa", "nv", "ag", "se", "the", "com", "holdings", "holding", "group", "class", "de", "n", "v", "s", "a"}
GENERIC = {"international", "global", "financial", "resources", "industries", "partners", "technologies", "technology",
           "energy", "solutions", "pharmaceuticals", "therapeutics", "platforms", "systems", "brands", "services",
           "capital", "trust", "bancorp", "bank", "realty", "properties", "acquisition", "enterprises", "worldwide",
           "communications", "networks", "entertainment", "media", "foods", "motors", "health", "healthcare"}
COMMON = {"gold", "block", "liberty", "national", "american", "general", "news", "first", "united", "standard",
          "central", "digital", "data", "power", "life", "home", "world", "pacific", "atlantic", "western", "eastern",
          "southern", "northern", "summit", "chime", "meta", "target", "square", "arch", "apple", "visa", "match",
          "unity", "snap", "opendoor", "compass", "rocket", "carvana", "lucid", "rivian", "best", "dollar", "progressive",
          "public", "state", "street", "new", "york", "city", "republic", "union", "pioneer", "frontier", "eagle", "sun"}
CORP_KW = {
    "acquisition": r"\b(acquir\w*|buys?|bought|buying|purchas\w*|takeover|merger|merge[sd]?|completes|closes)\b",
    "deal-agreement": r"\b(acquir\w*|buys?|buying|deal|agree\w*|merger|takeover|purchas\w*)\b",
    "divestiture": r"\b(sells?|sold|sale|divest\w*|spin\w*|offload\w*)\b",
    "ipo": r"\b(ipo|debut\w*|listing|lists|goes public|went public|shares (soar|jump|surge|close|rise|open)\w*)\b",
    "bankruptcy": r"\b(bankrupt\w*|chapter 11|insolven\w*|files for)\b",
}
RESULTS_KW = r"\b(results?|earnings|profit\w*|revenue\w*|sales|quarter\w*|q[1-4]|reports?|loss\w*|net income|fiscal)\b"
MARKET_WRAP = r"\b(stock market news|closing bell|movers|markets? wrap|stocks? (rise|fall|slide)|wall street)\b"


def known_names(rec):
    """Name in force at filing and current name (8 Dec 2026). Older EDGAR former names are not used:
    names from decades earlier ("International Recovery Corp" for World Fuel Services) matched unrelated news."""
    ent = rec.get("entity") or {}
    out = []
    for n in [ent.get("name_at_filing"), ent.get("name")]:
        if n and n not in out:
            out.append(n)
    return out or [""]


def company_names(rec, name=None):
    ent = rec.get("entity") or {}
    words = [w for w in norm(ent.get("name", "") if name is None else name)]
    full = [w for w in words if w not in LEGAL]
    core = [w for w in full if w not in GENERIC]
    tickers = {t for t in ent.get("tickers") or [] if t and re.fullmatch(r"[A-Z]{2,5}", t)}
    return full, core, tickers


SEVERITY = {"distinct": 0, "related": 1, "possible": 2, "duplicate": 3}


def corp_verdict(rec, head):
    """Most severe verdict over every known company name."""
    return max((_corp_verdict(rec, head, n) for n in known_names(rec)), key=SEVERITY.__getitem__)


def _corp_verdict(rec, head, name):
    words = norm(head)
    text = " ".join(words)
    full, core, tickers = company_names(rec, name)
    if not full:
        return "distinct"
    single_common = len(full) == 1 and (full[0] in COMMON or full[0] in GENERIC or len(full[0]) < 4)
    strong = (phrase_in(full, words) and not single_common) or any(re.search(rf"(\(|\$|\b(nasdaq|nyse): ?){t}\b|\b{t}\)", head) for t in tickers)
    medium = bool(core) and phrase_in(core, words) and not (len(core) == 1 and (core[0] in COMMON or len(core[0]) < 4))
    weak = single_common and phrase_in(full, words)   # "Block", "Gold", "News": a word, not proof of the company
    if not (strong or medium or weak):
        return "distinct"
    typ = rec["event_type"]
    kw = RESULTS_KW if typ in RESULTS_TYPES else CORP_KW.get(typ)
    if re.search(r"\b(ceo|cfo|director|insider|executive|chairman|founder)s?\b.*\b(sells?|sold|buys?|bought)\b.*\bshares\b|worth of shares", text):
        return "related"            # an insider's share trade, not a corporate transaction
    if not kw or not re.search(kw, text):
        return "distinct" if weak and not (strong or medium) else "related"   # same company, another subject
    if weak and not (strong or medium):
        return "possible"
    if re.search(PREVIEW, head.lower()) or re.search(r"\b(heads into|ahead of|transcript)\b", text):
        return "related" if re.search(r"\b(heads into|ahead of)\b", text) else "possible"
    if re.search(MARKET_WRAP, text) or len(re.findall(r",| and ", head)) >= 2:
        return "possible"           # several companies in one wrap
    main = norm(re.split(SUBORDINATE, head.lower(), maxsplit=1)[0])
    if not (phrase_in(core or full, main) or phrase_in(full, main)):
        return "possible"
    return "duplicate" if strong else "possible"   # a partial name is never enough to keep an event out


# ---------------------------------------------------------------- Federal Register / World Bank / other
STOP = {"the", "of", "and", "for", "in", "on", "to", "a", "an", "s", "with", "by", "at", "from", "its", "as",
        "us", "new", "after", "over", "says", "say"}


def toks(text):
    return {t for t in norm(text) if t not in STOP and len(t) > 2}


def generic_verdict(rec, head):
    low = head.lower()
    if rec.get("source_key") == "wb-projects":
        if "world bank" not in low:
            return "distinct"
        country = norm(rec["location"]["country"])
        if not phrase_in(country, norm(head)):
            return "related"
        return "duplicate" if re.search(r"\bapprov", low) else "possible"
    mine, theirs = toks(rec.get("headline_seed", "")), toks(head)
    shared = mine & theirs
    if len(shared) < 3:
        return "distinct"
    overlap = len(shared) / max(1, min(len(mine), len(theirs)))
    return "duplicate" if overlap >= 0.75 and len(shared) >= 4 else "possible" if overlap >= 0.5 else "distinct"


def verdict(rec, head):
    if rec.get("event_type") == "policy-rate-change":
        return policy_verdict(rec, head)
    if rec.get("source_key") == "sec":
        return corp_verdict(rec, head)
    return generic_verdict(rec, head)


def check(rec, archive):
    """Strongest verdict over the archive window, with the matching rows (id, date, headline) per verdict."""
    days = RESULTS_WINDOW if rec.get("event_type") in RESULTS_TYPES else WINDOW
    best, hits = "distinct", defaultdict(list)
    for row in archive.window(rec["date"], days):
        v = verdict(rec, row.get("h") or "")
        if v != "distinct":
            hits[v].append({"id": row.get("id"), "t": (row.get("t") or "")[:10], "h": row.get("h")})
            if RANK[v] > RANK[best]:
                best = v
    return best, {k: v[:5] for k, v in hits.items()}


# ---------------------------------------------------------------- existing historical articles (published or held)
# The news archive is not the only place an event can already exist: the historical bundle (frontend
# data/historical-articles/batch-*) already covers BIS policy-rate decisions (batch-7), SEC filings (batch-5),
# World Bank projects (batch-6) and US trade remedies (batch-11). Matches use source identifiers, not words.
SEC_FAMILY = {"revenue-surge": "earnings", "revenue-slump": "earnings", "earnings-loss": "earnings",
              "earnings-turnaround": "earnings", "ipo": "ipo", "bankruptcy": "bankruptcy",
              "acquisition": "acquisition", "deal-agreement": "acquisition", "divestiture": "divestiture"}
PUB_FAMILY = {"earnings": "earnings", "ipo": "ipo", "bankruptcy": "bankruptcy", "restructuring": "bankruptcy",
              "acquisition": "acquisition", "investment": "acquisition", "spin_off": "divestiture"}
RE_ACCESSION = re.compile(r"edgar/data/(\d+)/(\d{18})")
RE_FR = re.compile(r"federalregister\.gov/(?:documents|d)/(?:\d{4}/\d\d/\d\d/)?(\d{2,4}-\d{4,6})")
RE_WB = re.compile(r"worldbank\.org/\S*?\b(P\d{6})\b")
# Event-level keys (Final Review, 8 Dec 2026): eight batch-15 drafts repeated published events under other source
# ids (bis-cbpol-XM vs xm-cbpol; a later 8-K on a bankruptcy already published from an earlier one).
BANKRUPTCY_WINDOW = 180          # days: one Chapter 11 case per company is one event, whatever 8-K reports it
POLICY_WINDOW = 31               # days: same area and same policy-rate level
AREA = {"EU": "XM", "EA": "XM", "EZ": "XM"}
RE_LEVEL = re.compile(r"(-?\d{1,2}(?:\.\d{1,3})?)\s?(?:%|per ?cent)")


def area(code):
    return AREA.get((code or "").upper(), (code or "").upper())


def rate_levels(text):
    """Every percentage in the text, as floats rounded to 3 places (the new level is among them)."""
    return {round(float(x), 3) for x in RE_LEVEL.findall(text or "")}


def source_ids(sources):
    ids = set()
    for s in sources or []:
        u = s.get("url", "") + " " + s.get("api", "")
        ids |= {"acc:" + m[1] for m in RE_ACCESSION.findall(u)}
        ids |= {"fr:" + m for m in RE_FR.findall(u)}
        ids |= {"wb:" + m for m in RE_WB.findall(u)}
    return ids


class Historical:
    """Existing historical articles, all batches in the frontend data (published and licence-held alike)."""

    def __init__(self, data_dir):
        self.by_id, self.by_cik, self.by_country_day = defaultdict(list), defaultdict(list), defaultdict(list)
        self.policy = defaultdict(list)
        self.rows = 0
        for path in sorted(Path(data_dir).glob("batch-*/articles.json")):
            rows = json.loads(path.read_text())
            rows = rows["articles"] if isinstance(rows, dict) else rows
            for r in rows:
                ref = {"id": r["id"], "batch": path.parent.name, "date": r["date"][:10], "h": r.get("headline"),
                       "type": r.get("event_type")}
                self.rows += 1
                for k in source_ids(r.get("sources")):
                    self.by_id[k].append(ref)
                for s in r.get("sources") or []:
                    for cik, _acc in RE_ACCESSION.findall(s.get("url", "")):
                        self.by_cik[cik.lstrip("0")].append(ref)
                for c in r.get("countries") or []:
                    self.by_country_day[(c, r["date"][:10])].append(ref)
                if r.get("event_type") in ("central-bank-meeting", "policy-rate-change"):
                    text = " ".join(str(r.get(k) or "") for k in ("headline", "summary", "dek"))
                    for c in r.get("countries") or []:
                        self.policy[area(c)].append(dict(ref, levels=rate_levels(text)))

    def check(self, rec):
        """('duplicate'|'possible'|'related'|'distinct', [refs])."""
        same_doc = [x for k in source_ids(rec.get("sources")) for x in self.by_id.get(k, [])]
        if same_doc and rec.get("source_key") == "sec":
            # One annual report yields several articles (revenue, dividends, buybacks): same filing is a
            # duplicate only for the same kind of event.
            fam = SEC_FAMILY.get(rec["event_type"])
            same = [x for x in same_doc if PUB_FAMILY.get(x["type"]) == fam]
            if same:
                return "duplicate", same[:5]
        elif same_doc:
            return "duplicate", same_doc[:5]
        if rec.get("event_type") == "policy-rate-change":
            same = [x for x in self.by_country_day.get((rec["countries"][0], rec["date"]), [])
                    if x["type"] in ("central-bank-meeting", "policy-rate-change")]
            if same:
                return "duplicate", same[:5]
            # same area (XM/EU normalised) and same level within 31 days, under any source id
            d0 = date.fromisoformat(rec["date"])
            mine = rate_levels(" ".join(f["text"] for f in rec.get("facts", [])[:1]) + " " + rec.get("headline_seed", ""))
            same = [x for c in rec.get("countries") or [] for x in self.policy.get(area(c), [])
                    if abs((date.fromisoformat(x["date"]) - d0).days) <= POLICY_WINDOW and mine & x["levels"]]
            return ("duplicate", same[:5]) if same else ("distinct", [])
        if rec.get("source_key") == "sec":
            cik = str((rec.get("entity") or {}).get("cik") or "").lstrip("0")
            fam = SEC_FAMILY.get(rec["event_type"])
            d0 = date.fromisoformat(rec["date"])
            if fam == "bankruptcy":
                # one case per company: a later 8-K re-reporting the petition is the same event
                case = [x for x in self.by_cik.get(cik, []) if PUB_FAMILY.get(x["type"]) == "bankruptcy"
                        and abs((date.fromisoformat(x["date"]) - d0).days) <= BANKRUPTCY_WINDOW]
                if case:
                    return "duplicate", case[:5]
            near = [x for x in self.by_cik.get(cik, []) if abs((date.fromisoformat(x["date"]) - d0).days) <= 10]
            same = [x for x in near if PUB_FAMILY.get(x["type"]) == fam]
            if same:
                return "possible", same[:5]      # same company and kind of event nearby, but another filing
            return ("related", near[:5]) if near else ("distinct", [])
        if rec.get("source_key") == "wb-projects":
            same = [x for x in self.by_country_day.get((rec["countries"][0], rec["date"]), [])
                    if x["type"] == "project-finance" and "world bank" in (x["h"] or "").lower()]
            return ("possible", same[:5]) if same else ("distinct", [])
        return "distinct", []


# ---------------------------------------------------------------- parent / subsidiary filings (owner, 8 Dec 2026)
# A parent and its subsidiary (or the two parties to one deal) can each file the same event with the SEC under
# different CIKs: Zayo Group LLC and Zayo Group Holdings, EP Energy LLC and EP Energy Corp, Exelon and Pepco
# Holdings LLC ("completed the acquisition of Pepco Holdings"). Two records are the SAME UNDERLYING EVENT only
# when, with each filer's own names removed, their facts read word for word the same (same figures, period,
# filing date and counterparty) within 10 days. Texts with no amount, percentage or counterparty (for example a
# bare Chapter 11 notice) also need related names. Different figures or a different counterparty is a distinct
# event and is never grouped, so distinct subsidiaries' own events are preserved.
SUBSIDIARY = re.compile(r"\b(llc|l ?p|lp|partners|operating|cayman|finance|funding|capital corp|"
                        r"utility holdings|electric co|competitive holdings)\b")
FIGURE = re.compile(r"\$[\d.,]+(?: (?:billion|million|thousand))?|-?[\d.]+%")
COUNTERPARTY = re.compile(r"\b(acquisition of|merger with|sale of|divestiture of|disposition of)\s+(the\s+)?[A-Z]")


def _names(rec):
    ent = rec.get("entity") or {}
    return [n for n in {ent.get("name_at_filing"), ent.get("name")} if n]


def event_text(rec, full=False):
    """The event-defining fact texts with the filer's own names replaced, so two filers of one event compare equal.
    Annual results: the first two facts (this year's figure, and last year's / the change). A parent and a
    consolidated subsidiary report the same revenue but different net profit (minority interests), as with ONEOK
    Inc / ONEOK Partners and NCL Corp / Norwegian Cruise Line Holdings; the profit context does not make it another
    event. Other kinds: every fact."""
    facts = rec.get("facts", [])
    if rec.get("event_type") in RESULTS_TYPES:
        facts = facts[:2]
    elif not full and any(f.get("kind") == "event" for f in facts):
        facts = [f for f in facts if f.get("kind") == "event"]   # the filing itself, not the revenue context
    text = " ".join(f["text"] for f in facts)
    for n in sorted(_names(rec), key=len, reverse=True):
        text = text.replace(n, "<FILER>")
    return re.sub(r"\s+", " ", text).strip()


def related_names(a, b):
    """Shared distinctive name token, the same full name (legal suffixes removed), or a shared leading stem of at
    least 5 letters (iHeartMedia / iHeartCommunications)."""
    fa = [company_names({"entity": {"name": n}})[0] for n in _names(a)]
    fb = [company_names({"entity": {"name": n}})[0] for n in _names(b)]
    for x in fa:
        for y in fb:
            if x and y and (x == y or x[:len(y)] == y or y[:len(x)] == x):
                return True
            if x and y and len(x[0]) >= 5 and len(y[0]) >= 5 and x[0][:6] == y[0][:6] and x[0] not in COMMON:
                return True
    def cores(r):
        out = set()
        for n in _names(r):
            full, core, _ = company_names({"entity": {"name": n}})
            out |= {w for w in (core or full) if len(w) >= 3 and w not in COMMON}
        return out
    return bool(cores(a) & cores(b))


def parent_score(rec):
    """Higher = more likely the parent: listed (tickers) and not a subsidiary-type name."""
    ent = rec.get("entity") or {}
    name = " ".join(norm(ent.get("name_at_filing") or ent.get("name", "")))
    return (2 if ent.get("tickers") else 0) + (0 if SUBSIDIARY.search(name) else 1)


def _specific(text):
    """Two or more distinct figures, or a named counterparty: enough detail that a match is not a coincidence.
    One rounded figure is not (Noble Corp and Denbury both filed Chapter 11 on 31 July 2020 with revenue that
    rounds to $1.3 billion)."""
    return len(set(FIGURE.findall(text))) >= 2 or bool(COUNTERPARTY.search(text))


def same_event_groups(records, days=10):
    """[(strength, [records])] for SEC records from different CIKs describing the same underlying event.
    strength 'same': identical facts (filer names removed) with specific detail or related names, or the same
    company name under two CIKs on the same day and kind of event. 'possible': identical facts carried only by one
    rounded figure, names unrelated - for an editor, never held automatically."""
    sec = [r for r in records if r.get("source_key") == "sec"]
    cik = lambda r: (r.get("entity") or {}).get("cik")
    fam = lambda r: SEC_FAMILY.get(r["event_type"], r["event_type"])
    by = defaultdict(list)
    for r in sec:
        by[(fam(r), event_text(r))].append(r)
    out, seen = [], set()
    for (_f, text), rs in sorted(by.items()):
        rs = sorted(rs, key=lambda r: (r["date"], r["event_id"]))
        clusters, cur = [], []
        for r in rs:
            if cur and (date.fromisoformat(r["date"]) - date.fromisoformat(cur[0]["date"])).days > days:
                clusters.append(cur); cur = []
            cur.append(r)
        clusters.append(cur)
        for g in clusters:
            g = list({cik(r): r for r in g}.values())
            if len(g) < 2:
                continue
            related = all(any(related_names(r, o) for o in g if o is not r) for r in g)
            whole = {event_text(r, full=True) for r in g}
            if _specific(text) or related:
                strength = "same"
            elif len(whole) == 1 and len(set(FIGURE.findall(next(iter(whole))))) == 1:
                strength = "possible"   # generic notice + one identical rounded figure, names unrelated: an editor
            else:
                continue                # generic notice, nothing in common but the day: different events
            out.append((strength, g))
            seen |= {r["event_id"] for r in g}
    # Same company name, different CIK, same day and kind of event (e.g. two Noble Corp registrants).
    by_name = defaultdict(list)
    for r in sec:
        for n in _names(r):
            full, _core, _t = company_names({"entity": {"name": n}})
            if full:
                by_name[(fam(r), r["date"], " ".join(full))].append(r)
    figs = lambda r: set(FIGURE.findall(event_text(r)))
    for _k, rs in sorted(by_name.items()):
        g = list({cik(r): r for r in rs}.values())
        # Same name is not enough on its own: the figures must agree (one record's figures all appear in the
        # other's; a record may carry none). Zayo Group Holdings and Zayo Group LLC with different revenue stay apart.
        g = [r for r in g if any(figs(r) <= figs(o) or figs(o) <= figs(r) for o in g if o is not r)]
        if len(g) >= 2 and not {r["event_id"] for r in g} <= seen:
            out.append(("same", g))
            seen |= {r["event_id"] for r in g}
    return out
