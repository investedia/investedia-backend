"""Evidence pack per backfilled article (deterministic). Ported from the docs prototype (assemble.py) with fixes:
F1 modal-verb opinion headlines capped at T1 · F2 institution threads same-country only · F3 namesake registry/page
matches in another country dropped · F4 plain "gas" pulls natural-gas prices · F7 weak related rows flagged.

Every row: eid (E1..), kind, date, time (at_time | after | retro), text, record (n…/h…/wd:/hist:), source.
"""
import bisect
import collections
import datetime as dt
import re

from .common import PACK_VERSION, norm_company

STOP = set("""a an the and or of to in on for at by with from as is are was were be been its it this that
after before over under into amid new says said will would could may more most than up down per year years
first second third last next million billion trillion percent pct us u.s s rs mln bln q1 q2 q3 q4 fy
company companies shares share stock stocks market markets price prices report reports reported quarter
january february march april may june july august september october november december
""".split())

NOT_COMPANY = re.compile(r"\b(lira|naira|peso|rupee|rupiah|rand|real|yuan|renminbi|yen|euro|dollar|pound|ruble|rouble|"
                         r"shilling|cedi|kwacha|ringgit|baht|won|dirham|riyal|dinar|lev|zloty|forint|koruna|krona|"
                         r"krone|bitcoin|ethereum|gold|silver|copper|aluminium|aluminum|nickel|zinc|iron ore|steel|wheat|rice|maize|corn|"
                         r"palm oil|cocoa|coffee|sugar|natural gas|lng|crude|oil|brent|wti|sensex|nifty|nasdaq|dow|s&p|ftse|nikkei|dax|"
                         r"government|ministry|parliament|eu|european union|opec\+?)\b", re.I)
INSTITUTION = re.compile(r"\b(bank of|central bank|reserve bank|federal reserve|banco central|bundesbank|"
                         r"imf|international monetary fund|world bank|ecb|sec|securities and exchange|"
                         r"commission|authority|regulator|treasury|cbn|rbi|cbrt|monetary)\b", re.I)


NOT_EVENT = re.compile(r"(forecast|outlook|\bwhy\b|\bhow to\b|stocks? to (buy|watch|secure)|\?|\btop \d|"
                       r"\b\d+ (stocks|ways|reasons|things)\b|\bin focus\b|\bpreview\b|\bopinion\b|\banalysis:|"
                       r"\b(could|might|should|would)\b)", re.I)


def toks(s):
    return {w for w in re.findall(r"[a-z][a-z0-9&'-]{2,}", (s or "").lower()) if w not in STOP}

def D(s):
    return dt.date.fromisoformat(s[:10])

def months(a, b):
    return (b - a).days / 30.44

SUPRANATIONAL = re.compile(r"\b(euro ?zone|euro area|European Union|EU|ECB|European Central Bank|bloc's|single currency)\b", re.I)


class Pack:
    def __init__(self, ix, aid):
        self.ix, self.a = ix, ix["news"][aid]
        self.d = D(self.a["date"])
        self.rows, self.links = [], collections.OrderedDict()

    def add(self, kind, date, text, record, source, time=None, **kw):
        if time is None:
            time = "at_time" if D(date) <= self.d else "after"
        row = {"eid": f"E{len(self.rows) + 1}", "kind": kind, "date": str(date)[:10], "time": time,
               "text": text, "record": record, "source": source, **kw}
        self.rows.append(row)
        return row

    def link(self, kind, key, label, href, why):
        self.links.setdefault(f"{kind}:{key}", {"kind": kind, "id": key, "label": label, "href": href, "why": why})

    # ---- the article itself ----
    def article(self):
        a = self.a
        self.add("article", a["date"], a["headline"], a["id"], a["source"], time="at_time", field="headline")
        self.add("article", a["date"], a["summary"], a["id"], a["source"], time="at_time", field="summary",
                 note="AI summary of publisher page metadata (backfill)" if a["ai_summary"] else None)
        if a.get("why_moved"):
            self.add("article", a["date"], a["why_moved"], a["id"], a["source"], time="at_time",
                     field="why_moved", note="model-written explanation; not evidence of a cause unless the source says so")
        if a["cc"]:
            self.link("country", a["cc"], a["country"], f"country.html?cc={a['cc']}", "article location")

    # ---- company thread: same company in backfill and archive ----
    def companies(self, ix_norm):
        a, ix = self.a, self.ix
        names = [e["name"] for e in a["entities"] if e["kind"] in (None, "company") and e["name"]]
        for name in names:
            k = ix_norm(name)
            if not k or name in ix["iso"] or NOT_COMPANY.search(name):
                continue  # backfill entity tags include countries and currencies; never thread on those
            kind = "institution-thread" if INSTITUTION.search(name) else "company-thread"
            page, reg = ix["pages"].get(k), ix["reg"].get(k)
            raw = name.strip().lower()
            if reg and reg["cc"] and a["cc"] and reg["cc"] != a["cc"] and reg["name"].strip().lower() != raw:
                reg = None  # namesake in another country (e.g. "Apple International", JP, for Apple)
            if page:
                pcc = ix["iso"].get(page.get("country") or "", page.get("country"))
                if pcc and a["cc"] and pcc != a["cc"] and page["name"].strip().lower() != raw:
                    page = None  # e.g. a Nestlé Malaysia page for an article about Nestlé S.A.
            if page:
                self.link("company", page["slug"], page["name"], f"company.html?c={page['slug']}", "company page")
            if reg:
                self.add("registry", self.a["date"], f"{reg['name']}: {reg['desc'] or 'company'}"
                         f"{', ' + reg['sector'] if reg['sector'] else ''} ({reg['cc']})", f"wd:{reg['qid']}",
                         {"name": "Wikidata", "url": f"https://www.wikidata.org/wiki/{reg['qid']}"}, time="at_time")
            hits = []
            for src, rid in ix["mentions"].get(k, []):
                if rid == a["id"]:
                    continue
                r = ix["news"][rid] if src == "n" else ix["arch"][rid]
                hits.append((abs((D(r["date"]) - self.d).days), src, r))
            hits.sort(key=lambda h: h[0])
            if kind == "institution-thread":  # IMF / World Bank / central banks: same country only
                hits = [h for h in hits if (h[1] == "n" and h[2].get("cc") == a["cc"]) or
                        (h[1] == "h" and a["cc"] in (h[2].get("countries") or []))]
            for _, src, r in hits[:10]:
                self.add(kind, r["date"], r["headline"] + (". " + r["summary"] if r.get("summary") else ""),
                         r["id"], (r.get("source") or (r.get("sources") or [{}])[0]), company=name)
                self.link("article", r["id"], r["headline"], f"story.html?id={r['id']}", f"same {'institution' if kind == 'institution-thread' else 'company'}: {name}")

    # ---- same country, overlapping subject, ±window ----
    def related(self, before_days=200, after_days=400, keep=8):
        a, ix = self.a, self.ix
        if not a["cc"]:
            return
        cache = ix.setdefault("_tok", {})
        tk = lambda r: cache.get(r["id"]) or cache.setdefault(r["id"], toks(r["headline"]) | toks(r["summary"]))
        t0 = tk(a)
        ids = ix["by_cc"].get(a["cc"], [])
        dates = ix.setdefault("_dates", {}).get(a["cc"]) or ix["_dates"].setdefault(a["cc"], [ix["news"][i]["date"] for i in ids])
        lo = bisect.bisect_left(dates, str(self.d - dt.timedelta(days=before_days)))
        hi = bisect.bisect_right(dates, str(self.d + dt.timedelta(days=after_days)))
        scored = []
        for i in ids[lo:hi]:
            if i == a["id"]:
                continue
            r = ix["news"][i]
            t1 = tk(r)
            shared = t0 & t1
            if len(shared) >= 3 or (len(shared) >= 2 and r["event_type"] == a["event_type"]):
                scored.append((len(shared) / (len(t0 | t1) or 1), r, sorted(shared)))
        scored.sort(key=lambda s: -s[0])
        for s, r, shared in scored[:keep]:
            self.add("related", r["date"], r["headline"] + ". " + (r["summary"] or ""), r["id"], r["source"],
                     shared=shared[:6], score=round(s, 3), weak=s < 0.12)
            self.link("article", r["id"], r["headline"], f"story.html?id={r['id']}", "shares: " + ", ".join(shared[:4]))

    # ---- economic indicators (World Bank WDI via archive records) ----
    def macro(self):
        cc, y = self.a["cc"], self.d.year
        # an article about the euro area / EU as a whole is often filed under one member state (Luxembourg,
        # Belgium...). That member's national figures would read as euro-area figures, so leave them out unless
        # the article itself names the country.
        about = f"{self.a.get('headline') or ''} {self.a.get('summary') or ''}"
        if SUPRANATIONAL.search(about) and (self.a.get("country") or "").lower() not in about.lower():
            return
        for name, series, label in (("growth", self.ix["growth"], "Real GDP growth"),
                                    ("inflation", self.ix["inflation"], "Consumer-price inflation")):
            s = series.get(cc) or {}
            for yr in range(y - 3, y + 3):
                if yr not in s:
                    continue
                v, rid = s[yr]
                # annual WDI values for year Y are released during Y+1: known at the time only if
                # Y < article year - 1, or Y = article year - 1 and the article is from July onwards
                known = yr < y - 1 or (yr == y - 1 and self.d.month >= 7)
                self.add("indicator", f"{yr}-12-31", f"{label} in {self.a['country']}: {v:.1f}% in {yr}", rid,
                         {"name": "World Bank, World Development Indicators", "url":
                          f"https://data.worldbank.org/indicator/{'NY.GDP.MKTP.KD.ZG' if name == 'growth' else 'FP.CPI.TOTL.ZG'}?locations={cc}"},
                         time="at_time" if known else ("retro" if yr <= y else "after"),
                         indicator=name, year=yr, value=v,
                         note="current WDI vintage; the figure available at the time may have differed")
            if s:
                self.link("indicator", f"{cc}:{name}", f"{label}, {self.a['country']}",
                          f"country.html?cc={cc}#{name}", "country indicator")

    def series_events(self, key, kind, before_m, after_m, keep_before, keep_after):
        cc, ix = self.a["cc"], self.ix
        ids = ix[key].get(cc, [])
        bef = [i for i in ids if 0 <= months(D(ix["arch"][i]["date"]), self.d) <= before_m]
        aft = [i for i in ids if 0 < months(self.d, D(ix["arch"][i]["date"])) <= after_m]
        for i in bef[-keep_before:] + aft[:keep_after]:
            self.series_row(kind, i)

    def series_row(self, kind, i):
        """One archive series record. A "Twelve months later ..." clause is split into its own row dated
        12 months on, so the writer cannot present it as known at the time."""
        r = self.ix["arch"][i]
        ctx = r.get("context") or ""
        later = ""
        m = re.search(r"(Twelve months later[^.]*\.|A year later[^.]*\.)", ctx)
        if m:
            later, ctx = m.group(1), ctx.replace(m.group(1), "").strip()
        avail = D(r["date"])
        if kind == "commodity" and r["date"].endswith("-01"):  # a monthly average is known once the month ends
            nxt = dt.date(avail.year + (avail.month == 12), avail.month % 12 + 1, 1)
            avail = nxt - dt.timedelta(days=1)
        self.add(kind, r["date"], r["summary"] + (" " + ctx if ctx else ""), i, r["sources"][0],
                 time="at_time" if avail <= self.d else "after")
        if later:
            d = D(r["date"]); d12 = dt.date(d.year + 1, d.month, min(d.day, 28))
            self.add(kind, str(d12), later + f" (12 months after {r['date']})", i, r["sources"][0],
                     time="after" if d12 > self.d else "at_time", derived="12-month follow-up")
        self.link("article", i, r["headline"], f"story.html?id={i}", kind)

    def commodities(self):
        text = (self.a["headline"] + " " + (self.a["summary"] or "")).lower()
        for w, ids in self.ix["commod"].items():
            if re.search(r"\b" + re.escape(w) + r"\b", text) or (w == "crude oil" and re.search(r"\boil\b", text)) or \
                    (w == "natural gas" and re.search(r"\bgas\b", text)):
                near = [i for i in ids if -14 <= months(self.d, D(self.ix["arch"][i]["date"])) <= 14
                        and not re.search(r"\((wti|dubai)\)|average crude oil price", self.ix["arch"][i]["summary"] or "", re.I)]
                near.sort(key=lambda i: abs((D(self.ix["arch"][i]["date"]) - self.d).days))
                for i in sorted(near[:5], key=lambda i: self.ix["arch"][i]["date"]):
                    self.series_row("commodity", i)

    def prices(self):
        for e in self.a["entities"]:
            t = e.get("ticker")
            p = self.ix["prices"].get(t) if t else None
            if not p:
                continue
            wk = [(dt.date.fromtimestamp(ts), c) for ts, o, h, l, c, *_ in p["weekly"]]
            if wk[0][0] > self.d:
                self.add("price", str(wk[0][0]), f"No {t} prices on file before {wk[0][0]}", f"hist:{t}",
                         {"name": p["src"]}, time="at_time", gap=True)
                continue
            base = max((w for w in wk if w[0] <= self.d), key=lambda w: w[0])
            self.add("price", str(base[0]), f"{t} weekly close {base[1]} (week of {base[0]})", f"hist:{t}",
                     {"name": p["src"]}, time="at_time", value=base[1])
            for weeks in (4, 13, 52):
                tgt = base[0] + dt.timedelta(weeks=weeks)
                later = [w for w in wk if w[0] >= tgt]
                if later:
                    w = later[0]
                    self.add("price", str(w[0]), f"{t} weekly close {w[1]} ({weeks} weeks later, "
                             f"{(w[1] / base[1] - 1) * 100:+.1f}% vs week of article)", f"hist:{t}", {"name": p["src"]},
                             value=w[1])

    def build(self, norm=norm_company):
        self.article(); self.companies(norm); self.related(); self.macro()
        self.series_events("rates", "policy-rate", 18, 18, 3, 3)
        self.series_events("fx", "currency", 12, 12, 2, 2)
        self.commodities(); self.prices()
        return self

    def tier(self):
        """Evidence tier → target length. Only identifier-linked rows count as strong context."""
        c = collections.Counter(r["kind"] for r in self.rows)
        strong = (c["company-thread"] + min(c["institution-thread"], 3) + c["policy-rate"] + c["currency"]
                  + c["commodity"] + sum(1 for r in self.rows if r["kind"] == "price" and not r.get("gap")))
        rel = sum(1 for r in self.rows if r["kind"] == "related" and r.get("score", 0) >= 0.12)
        ind = c["indicator"]
        after = sum(1 for r in self.rows if r["time"] == "after" and r["kind"] not in ("indicator", "registry"))
        if strong >= 3 and strong + rel >= 5 and ind >= 2 and after >= 2:
            t = "T3-full"        # 300-500 words: lead-up, event, macro setting, what followed
        elif strong + rel >= 3 and ind >= 1:
            t = "T2-context"     # 180-300 words
        elif ind >= 1 or strong + rel >= 1:
            t = "T1-brief+"      # 90-180 words: event + one verified context paragraph
        else:
            t = "T0-keep"        # keep the brief; nothing verified to add
        if NOT_EVENT.search(self.a["headline"] or "") and t in ("T3-full", "T2-context"):
            t = "T1-brief+"      # forecasts, opinion and listicles: context paragraph only
        return t

    def json(self):
        return {"id": self.a["id"], "date": self.a["date"], "headline": self.a["headline"], "country": self.a["country"],
                "cc": self.a["cc"], "event_type": self.a["event_type"], "category": self.a["category"],
                "source": self.a["source"], "tier": self.tier(), "evidence": self.rows, "links": list(self.links.values()),
                "pack_version": PACK_VERSION}

