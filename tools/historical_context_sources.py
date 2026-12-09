"""Read-only adapters for released archive data and Research-approved snapshots."""

from calendar import monthrange
from datetime import date
from hashlib import sha256
import json
import re
from urllib.parse import quote, urlsplit

from historical_draft_validation import amount, format_value


KINDS = ("event", "economic", "company", "market")
# FP.CPI.TOTL.ZG is on the V3 series-level reuse hold.
WDI = {
    "NY.GDP.MKTP.KD.ZG": ("annual GDP growth", "%"),
    "NY.GDP.MKTP.CD": ("annual nominal GDP", "USD"),
    "NY.GDP.PCAP.CD": ("annual nominal GDP per capita", "USD"),
    "SP.POP.TOTL": ("annual population estimate", "people"),
}
CAUSAL = re.compile(
    r"\b(?:caus\w*|because|due to|led to|driv\w*|trigger\w*|prompt\w*|"
    r"result(?:ed|ing) in|in response|as a result|fuel(?:l?ed|l?ing|s)|on the back of)\b", re.I
)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def read(path, content=None):
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError(f"{path}: duplicate JSON key")
        return values

    return json.loads(path.read_bytes() if content is None else content, object_pairs_hook=unique)


def public_url(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return False
    url = urlsplit(value)
    return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None


def period(value):
    """Return the full observation interval, including the end of partial dates."""
    if re.fullmatch(r"\d{4}", value):
        return date(int(value), 1, 1), date(int(value), 12, 31)
    if re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = map(int, value.split("-"))
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"Invalid observation period: {value}")
    day = date.fromisoformat(value)
    return day, day


def article_period(row):
    # Older archive rows encode dates differently by source. A year-end placeholder
    # is safely treated as annual except where the source declares day precision.
    stamp = row["date"]
    period(stamp)
    precision = row.get("date_precision")
    if precision == "year" or (precision is None and stamp.endswith("-12-31")):
        return stamp[:4]
    if precision == "month" or (precision is None and row["event_type"] == "currency-move"):
        return stamp[:7]
    if precision not in (None, "day"):
        raise ValueError(f"Unsupported article precision: {precision}")
    return stamp


def company_ids(row):
    companies = row.get("companies", [])
    return {f"company:{item[key]}" for item in companies if isinstance(item, dict)
            for key in ("entity_id", "registry_id", "id") if item.get(key)} | {
        f"company:cik{int(item['cik'])}" for item in companies
        if isinstance(item, dict) and str(item.get("cik", "")).isdigit()
    } | {f"company:{item}" for item in companies if isinstance(item, str)}


def links(row, field, prefix):
    ids = (item if isinstance(item, str) else item.get("id") for item in row.get(field, []))
    return {f"{prefix}:{item}" for item in ids if item}


def asset_ids(row):
    return links(row, "assets", "asset")


def country_ids(row):
    return {f"country:{code}" for code in row.get("countries", [])}


def entity_ids(row):
    return company_ids(row) | asset_ids(row) | country_ids(row) | links(row, "projects", "project")


def archive_rows(frontend):
    root = frontend / "assets/history"
    index = read(root / "index.json")
    if index["schema"] != "investedia.history-bundle/v1":
        raise ValueError("Unsupported archive bundle")

    def records(key):
        for shard in index[key]:
            path = (root / shard["file"]).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError("Archive shard escapes its snapshot")
            rows = read(path)["rows"]
            if len(rows) != shard["rows"]:
                raise ValueError(f"Unexpected row count in {path.name}")
            yield from rows

    urls = {}
    for entry in records("seo"):
        if entry["id"] in urls or not public_url(entry["canonical"]):
            raise ValueError("Invalid archive canonical URL or duplicate locator")
        urls[entry["id"]] = entry["canonical"]

    seen = set()
    for row in records("articles"):
        article_id = row["id"]
        if article_id in seen:
            raise ValueError(f"Duplicate archived ID: {article_id}")
        seen.add(article_id)
        if row.get("published") is True and row.get("historical") is True and row.get("editorial_status") == "published":
            # Newer batches are reachable through the reader but absent from
            # this snapshot's SEO shards. Use the existing reader route.
            url = urls.get(article_id, f"https://www.investedia.com/history?id={quote(article_id, safe='')}")
            yield {**row, "canonical": url}


def source(name, url, credit, rights, **provenance):
    if not public_url(url) or not name or not credit or not rights:
        raise ValueError("Evidence needs a public source, attribution and rights")
    return {"name": name, "url": url, "attribution": credit, "rights": rights, **provenance}


def fact(kind, keys, metric, stamp, ref, *, label, value=None, unit=None, text=None,
         available_on=None, article_id=None, family=None, retrospective=False):
    first, end = period(stamp)
    if available_on and (len(available_on) != 10 or period(available_on)[0] < end):
        raise ValueError("Invalid availability date")
    if not keys or kind not in KINDS or not metric or not label:
        raise ValueError("Unkeyed evidence")
    if value is not None:
        if not unit:
            raise ValueError("A measurement requires a unit")
        value = format_value(amount(value))
        if stamp == str(first.year):
            text = f"For {stamp}, {label} was {value} {unit}."
        elif len(stamp) == 7:
            text = f"For {stamp}, {label} was {value} {unit}."
        else:
            text = f"On {stamp}, {label} was {value} {unit}."
    if not isinstance(text, str) or not text.strip() or len(text) > 350 or CAUSAL.search(text):
        raise ValueError("Evidence does not support a standalone non-causal claim")
    result = {
        "kind": kind, "subjects": sorted(keys), "metric": metric, "period": stamp,
        "period_end": end.isoformat(), "available_on": available_on, "retrospective": retrospective,
        "value": value, "unit": unit, "statement": text, "source": ref, "article_id": article_id,
        "event_family": family,
    }
    return {"id": digest(result)[:24], **result}


def wdi_snapshot(frontend):
    for path in sorted((frontend / "assets/globe/economy-history").glob("*.json")):
        content = path.read_bytes()
        row = read(path, content)
        if row.get("schema") != "investedia.economy-history/v1" or row["license"] != "CC BY 4.0":
            continue
        file_hash = sha256(content).hexdigest()
        country = row["country"]
        for series in row["series"].values():
            code = series["code"]
            if code not in WDI:
                continue
            label, unit = WDI[code]
            ref = source("World Bank, World Development Indicators",
                         f"https://data.worldbank.org/indicator/{code}?locations={country}",
                         "The World Bank: World Development Indicators", row["license"],
                         snapshot_sha256=file_hash, snapshot_as_of=row["as_of"], series_id=code)
            for year, value in series["values"]:
                if value is not None:
                    yield fact("economic", {f"country:{country}"}, code, str(year), ref,
                               label=f"{label} ({country})", value=value, unit=unit, retrospective=True)


def research_packet(path, content=None):
    """Use reviewed observations from the existing 2016–2020 Research handoff."""
    content = path.read_bytes() if content is None else content
    file_hash = sha256(content).hexdigest()
    for event in read(path, content):
        for row in event.get("data", []):
            rights = row.get("rights", {})
            code = row.get("series_id")
            url = row.get("url", "")
            parsed = urlsplit(url)
            if (row.get("status") != "verified-data" or row.get("source") != "World Bank WDI"
                    or rights.get("reuse") != "allowed-with-credit" or rights.get("licence") != "CC BY 4.0"
                    or parsed.hostname != "api.worldbank.org" or code not in WDI
                    or row.get("country") not in event["countries"]
                    or parsed.path != f"/v2/country/{row['country']}/indicator/{code}"):
                continue
            country = row["country"]
            label, unit = WDI[code]
            ref = source("World Bank, World Development Indicators", url, rights["attribution"],
                         rights["licence"], snapshot_sha256=file_hash, retrieved_at=row["retrieved_at"],
                         series_id=code, research_packet_id=event["event_id"], terms_url=rights["licence_url"])
            for year, value in sorted(row["values"].items()):
                if value is not None:
                    yield fact("economic", {f"country:{country}"}, code, year, ref,
                               label=f"{label} ({country})", value=value, unit=unit, retrospective=True)


def reviewed_facts(path, content=None):
    """Consume explicitly reviewed research facts, with approval bound to the exact file."""
    content = path.read_bytes() if content is None else content
    bundle = read(path, content)
    if bundle["schema"] != "investedia.historical-context-reviewed/v1":
        raise ValueError("Unsupported reviewed evidence")
    file_hash = sha256(content).hexdigest()
    for item in bundle["facts"]:
        if item.get("status") != "verified" or item.get("reuse") != "allowed-with-credit":
            continue
        if not item["verified_by"].strip() or not item["review_reference"].strip():
            raise ValueError("Evidence needs a recorded Research approval")
        if item["metric"] == "FP.CPI.TOTL.ZG":
            continue
        ref = source(**item["source"], snapshot_sha256=file_hash,
                     verified_by=item["verified_by"], review_reference=item["review_reference"])
        yield fact(item["kind"], set(item["subjects"]), item["metric"], item["period"], ref,
                   label=item["label"], value=item.get("value"), unit=item.get("unit"),
                   text=item.get("statement"), available_on=item.get("available_on"),
                   family=item.get("event_family"), retrospective=not item.get("available_on"))


def eligible(row):
    flags = row.get("review_flags") or (row.get("review") or {}).get("flags")
    return (not flags and row.get("rights", {}).get("tier") in {"A", "B"}
            and bool(row.get("attribution")) and bool(row.get("sources"))
            and all(public_url(ref.get("url")) and ref.get("name") for ref in row["sources"]))


def archive_evidence(row):
    if not eligible(row):
        return
    chart = row.get("chart") or {}
    artifact = {"archive_article_id": row["id"], "archive_url": row["canonical"]}
    kind = chart.get("kind")
    if kind in {"policy-rate", "fx", "commodity-monthly"} and public_url(chart.get("url")):
        host = urlsplit(chart["url"]).hostname
        if (kind in {"fx", "policy-rate"} and host != "data.bis.org"
                or kind == "commodity-monthly" and host != "www.worldbank.org"):
            return
        ids = country_ids(row) if kind != "commodity-monthly" else asset_ids(row)
        if kind == "fx":
            ids |= asset_ids(row)
        ref = source(chart["source"], chart["url"], chart["credit"], row["rights"], **artifact)
        # Keep the declared benchmark and quote direction. The asset ID is only a retrieval key.
        for stamp, value in chart["points"]:
            if value is not None and ids:
                yield fact("economic" if kind == "policy-rate" else "market", ids,
                           chart["url"] + "|" + chart["title"], stamp, ref,
                           label=chart["title"], value=value, unit=chart["unit"],
                           article_id=row["id"], family=row["event_type"], retrospective=True)

    # Released official event records supply archive context. Form 25 reports a
    # filing, so it never supplies an effective delisting date.
    event_type = row["event_type"]
    ref = row["sources"][0]
    host = urlsplit(ref["url"]).hostname
    entities = company_ids(row)
    stamp = article_period(row)
    if (host == "www.sec.gov" and "/Archives/edgar/data/" in urlsplit(ref["url"]).path
            and entities and len(stamp) == 10 and len(row["companies"]) == 1
            and isinstance(row["companies"][0], dict) and row["companies"][0].get("name")):
        name = row["companies"][0]["name"]
        filing = None
        if event_type == "delisting" and "Form 25" in ref["name"]:
            filing = "a Form 25 filing"
        if event_type == "earnings" and len(row["sources"]) == 1:
            form = re.search(r"annual report \((10-K|20-F|40-F)\)", row.get("summary", ""))
            if form and ref["name"] == "US SEC EDGAR, XBRL company facts":
                filing = f"an annual report ({form[1]})"
        if filing:
            statement = f"The archive records {filing} for {name} filed on {stamp}."
            if not CAUSAL.search(statement):
                yield fact("company", entities, "sec-filing:" + ref["url"], stamp,
                           source(ref["name"], ref["url"], row["attribution"], row["rights"], **artifact),
                           label=name, text=statement, article_id=row["id"], family=event_type,
                           retrospective=True)
    if (event_type == "central-bank-meeting" and host == "data.bis.org"
            and len(row["sources"]) == 1 and country_ids(row) and not CAUSAL.search(row["headline"])):
        statement = f"The archive records this event for {stamp}: {row['headline'].rstrip('.')}."
        yield fact("event", country_ids(row), row["draft_id"], stamp,
                   source(ref["name"], ref["url"], row["attribution"], row["rights"], **artifact),
                   label=row["headline"], text=statement, article_id=row["id"], family=event_type,
                   retrospective=True)
