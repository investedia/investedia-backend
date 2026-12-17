"""Discover and stage unpublished historical briefs in a resumable SQLite queue."""

import argparse
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from historical_draft_validation import prepare_evidence, render_drafts
from historical_wdi_intake import archive_rows, load_series, search

CPI_HASH = "03de32db521103f1af35ae0e8767e9a8733942200d4231df0a7f685004e4cd7c"
GDP_HASH = "163b0b60d993566b2ab6266e527c0f66d9215660de457d1794c06d0e9fae1c61"
CPI_MIRROR = "https://github.com/datasets/inflation/blob/1d905ca1edc7bead9cac45483eea3cdc6451e3a6/data/inflation-consumer.csv"
GDP_MIRROR = "https://github.com/datasets/gdp/blob/6bf66ac75462918c55c895cc1968b17d8b541e1d/data/gdp.csv"


def verified_series(path, column, expected_hash):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError(f"Unverified source snapshot: {path}")
    return load_series(path, column)


def source(code, indicator, mirror, checksum):
    return {
        "publisher": "World Bank, World Development Indicators",
        "url": f"https://api.worldbank.org/v2/country/{code}/indicator/{indicator}?format=json&date=2016:2020",
        "mirror": mirror,
        "sha256": checksum,
    }


def draft(row):
    """Draft the largest material annual inflation change in the screened window."""
    code, name = row["country_code"], row["country"]
    cpi = {int(y): Decimal(v).quantize(Decimal(".01")) for y, v in row["inflation_annual_percent"].items()}
    output = {int(y): (Decimal(v) / 10**9).quantize(Decimal(".001"))
              for y, v in row["nominal_gdp_current_usd"].items()}
    end = max(sorted(cpi)[1:], key=lambda year: abs(cpi[year] - cpi[year - 1]))
    start = end - 1
    change = cpi[end] - cpi[start]
    if abs(change) < 2:
        return None
    verb = "rose" if change > 0 else "fell"
    if cpi[start] < 0 < cpi[end]:
        interpretation = "The change took the annual consumer-price measure from falling prices to rising prices."
    elif cpi[end] < 0 < cpi[start]:
        interpretation = "The annual measure crossed below zero, marking a fall in the price level on this measure."
    elif min(cpi[start], cpi[end]) > 0:
        pace = "faster" if change > 0 else "slower"
        interpretation = f"Consumer prices rose in both years, at a {pace} rate in {end}."
    else:
        interpretation = "The figures measure annual changes in consumer prices."
    return {
        "event_id": f"{code.lower()}-wdi-cpi-turn-{start}-{end}",
        "kind": "annual_data_brief",
        "country_code": code,
        "period": [start, end],
        "headline": f"{name}’s annual inflation {verb} {abs(change):.2f} percentage points in {end}",
        "paragraphs": [
            f"Annual consumer-price inflation in {name} {verb} from {cpi[start]:.2f}% in {start} to "
            f"{cpi[end]:.2f}% in {end}. {interpretation}",
            f"GDP in current U.S. dollars moved from ${output[start]:.3f} billion to "
            f"${output[end]:.3f} billion over the same period. That series measures the dollar value of "
            "economic activity and can reflect changes in domestic prices, exchange rates and real output.",
        ],
        "source_refs": [source(code, "FP.CPI.TOTL.ZG", CPI_MIRROR, CPI_HASH),
                        source(code, "NY.GDP.MKTP.CD", GDP_MIRROR, GDP_HASH)],
        "archive_matches": row["related_archive_ids"],
    }


AIDDATA_HASH = "9f06aee768e6926f41aa9b202f2ebffbdf48b1d9347737f7f2b1475a6011bf82"
AIDDATA_PUBLICATION = "https://www.aiddata.org/data/aiddatas-global-chinese-development-finance-dataset-version-3-0"
AIDDATA_LICENSE = "https://opendatacommons.org/licenses/by/1-0/"
WORDS = re.compile(r"[a-z0-9]{4,}")
GENERIC = set("project projects china government chinese eximbank bank loan million billion finance financing "
              "construction provides signs phase linked development preferential credit agreement under with "
              "which plant power economic technical company cooperation agreement".split())


def keywords(title):
    return set(WORDS.findall(title.casefold())) - GENERIC


def discover_projects(db, args):
    import openpyxl

    if hashlib.sha256(args.workbook.read_bytes()).hexdigest() != AIDDATA_HASH:
        raise ValueError("Unverified AidData workbook")
    processed = {row[0] for row in db.execute("SELECT id FROM queue WHERE id LIKE 'aiddata-%'")}
    archive = defaultdict(list)
    for row in archive_rows(args.archive):
        archive[row.get("t", "")[:4]].append((row["id"], keywords(row.get("h", ""))))
    workbook = openpyxl.load_workbook(args.workbook, read_only=True, data_only=True)
    stats = defaultdict(int)
    try:
        table = iter(workbook["GCDF_3.0"].values)
        headers = next(table)
        for values in table:
            row = dict(zip(headers, values))
            date = row["Commitment Date (MM/DD/YYYY)"]
            title = row["Title"]
            country = row["Recipient ISO-3"]
            if (not isinstance(date, datetime) or not 2016 <= date.year <= 2020 or not title or not country
                    or row["Commitment Date Estimated"] != "No" or row["Infrastructure"] != "Yes"
                    or row["Recommended For Aggregates"] != "Yes" or not row["Official Source Count"]):
                continue
            record = row["AidData Record ID"]
            group = row["AidData Parent ID"] or record
            key = f"aiddata-{country.lower()}-{group}-{date.date().isoformat()}"
            if key in processed:
                continue
            urls = []
            for value in (row["Source URLs"] or "").split("|"):
                url = value.strip()
                try:
                    parsed = urlsplit(url)
                except ValueError:
                    continue
                if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
                    urls.append(url)
            if not urls:
                continue
            terms = keywords(title.split("(Linked to")[0])
            matches = [uid for year in range(date.year - 1, date.year + 2)
                       for uid, words in archive[str(year)] if len(terms & words) >= 3]
            candidate = {
                "event_id": key,
                "kind": "infrastructure_financing_lead",
                "country_code": country,
                "date": date.date().isoformat(),
                "date_basis": "commitment date recorded by AidData",
                "aiddata_record_id": record,
                "aiddata_parent_id": row["AidData Parent ID"],
                "sector": row["Sector Name"],
                "title_as_indexed": title,
                "source_refs": [{"publisher": "AidData", "url": AIDDATA_PUBLICATION,
                                 "license": AIDDATA_LICENSE, "sha256": AIDDATA_HASH}],
                "candidate_source_urls": sorted(set(urls)),
                "archive_matches": sorted(set(matches)),
            }
            db.execute("INSERT OR IGNORE INTO queue VALUES (?, ?, ?, NULL)",
                       (key, json.dumps(candidate, ensure_ascii=False), "primary_check"))
            db.commit()
            processed.add(key)
            stats["added"] += 1
    finally:
        workbook.close()
    print(f"Added {stats['added']} dated leads requiring primary-source checks")


def intake_packet(db, args):
    packet = json.loads(args.packet.read_bytes())
    prepared = prepare_evidence(packet)
    archive = list(archive_rows(args.archive))
    drafts, issues = render_drafts({}, prepared, [row.get("h", "") for row in archive])
    for issue in issues:
        if not issue.endswith("used the verified fallback headline."):
            print(issue)
    fingerprint = hashlib.sha256(args.packet.read_bytes()).hexdigest()
    db.execute("BEGIN IMMEDIATE")
    for article in drafts:
        key = article["event_id"]
        old = db.execute("SELECT payload, state FROM queue WHERE id = ?", (key,)).fetchone()
        if old is not None and old[1] != "primary_check":
            continue
        article["kind"] = "dated_evidence_packet"
        if old:
            lead = json.loads(old[0])
            article["archive_matches"] = lead["archive_matches"]
            article["country_code"] = lead["country_code"]
            article["discovery_source_refs"] = lead["source_refs"]
        else:
            article["archive_matches"] = []
        article["packet_sha256"] = fingerprint
        state = "archive_review" if article["archive_matches"] else "editorial_review"
        db.execute("""INSERT INTO queue VALUES (?, ?, ?, NULL)
                      ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, state=excluded.state""",
                   (key, json.dumps(article, ensure_ascii=False), state))


class SourceRedirects(HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        address = urlsplit(newurl)
        if address.scheme != "https" or address.hostname not in self.hosts or address.username:
            raise HTTPError(req.full_url, code, "Redirect outside allowed source hosts", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_sources(db, args):
    hosts = set(args.host)
    opener = build_opener(SourceRedirects(hosts))
    args.cache.mkdir(parents=True, exist_ok=True)
    previous = db.execute("SELECT url, result FROM source_fetches").fetchall()
    blocked = {"connection_denied", "connection_error", "http_401", "http_403", "http_429"}
    done = {url for url, result in previous if not args.retry_blocked or result not in blocked}
    paused = {urlsplit(url).hostname for url, result in previous
              if not args.retry_blocked and result in blocked}
    attempted = 0
    size_limit = 5 * 1024 * 1024
    leads = db.execute("SELECT payload FROM queue WHERE state='primary_check' ORDER BY id").fetchall()
    for (payload,) in leads:
        for url in json.loads(payload)["candidate_source_urls"]:
            address = urlsplit(url)
            host = address.hostname
            if (address.scheme != "https" or host not in hosts or host in paused or url in done):
                continue
            if attempted >= args.limit:
                return
            attempted += 1
            checksum = None
            try:
                request = Request(url, headers={"User-Agent": "Investedia Historical Source Review"})
                with opener.open(request, timeout=8) as response:
                    content = response.read(size_limit + 1)
                if len(content) > size_limit:
                    result = "size_limit"
                else:
                    checksum = hashlib.sha256(content).hexdigest()
                    (args.cache / checksum).write_bytes(content)
                    result = "captured"
            except HTTPError as exc:
                result = f"http_{exc.code}"
                if exc.code in {401, 403, 429}:
                    paused.add(host)
            except (URLError, TimeoutError) as exc:
                result = "connection_denied" if "403" in str(exc) else "connection_error"
                paused.add(host)
            db.execute("""INSERT INTO source_fetches VALUES (?, ?, ?)
                          ON CONFLICT(url) DO UPDATE SET result=excluded.result, sha256=excluded.sha256""",
                       (url, result, checksum))
            db.commit()
            done.add(url)
            print(f"{host}: {result}")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS queue (
        id TEXT PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL,
        review_reason TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS source_fetches (
        url TEXT PRIMARY KEY, result TEXT NOT NULL, sha256 TEXT
    )""")


def intake(db, args):
    archive = list(archive_rows(args.archive))
    countries = json.loads(args.countries.read_bytes())
    excluded = set(json.loads(args.covered.read_bytes()))
    excluded.update(row[0] for row in db.execute(
        "SELECT json_extract(payload, '$.country_code') FROM queue WHERE id LIKE '%-wdi-%'"))
    pending = {code: name for code, name in countries.items() if code not in excluded}
    cpi = verified_series(args.inflation, "Inflation", CPI_HASH)
    gdp = verified_series(args.gdp, "Value", GDP_HASH)
    for row in search(archive, pending, cpi, gdp):
        code = row["country_code"]
        article = draft(row) if row["status"] == "editorial_screen_required" else None
        state = "insufficient_evidence"
        if article:
            state = "archive_review" if article["archive_matches"] else "editorial_review"
        db.execute(
            "INSERT INTO queue VALUES (?, ?, ?, NULL) ON CONFLICT(id) DO NOTHING",
            (article["event_id"] if article else f"{code.lower()}-wdi-screen-2016-2020",
             json.dumps(article or row, ensure_ascii=False), state),
        )
        db.commit()
    print(f"Screened {len(archive)} unique archive records")


def review(db, path):
    with db:
        db.execute("BEGIN IMMEDIATE")
        for record in json.loads(path.read_bytes()):
            state = record["state"]
            if state not in {"accepted", "held", "duplicate"} or not record["reason"].strip():
                raise ValueError("An explicit editorial disposition and reason are required")
            old = db.execute("SELECT payload, state, review_reason FROM queue WHERE id = ?", (record["id"],)).fetchone()
            if old is None:
                raise ValueError(f"Unknown record: {record['id']}")
            payload, old_state, old_reason = old
            if (old_state, old_reason) == (state, record["reason"]):
                continue
            if old_state not in {"editorial_review", "archive_review"}:
                raise ValueError(f"Record has already been resolved: {record['id']}")
            article = json.loads(payload)
            if state == "accepted":
                if article["archive_matches"] and not record.get("archive_checked"):
                    raise ValueError(f"Review related archive records for {record['id']}")
                if "headline" in record:
                    if not record["headline"].strip():
                        raise ValueError("Empty headline")
                    article["headline"] = record["headline"]
                if "analysis" in record:
                    if not record["analysis"].strip():
                        raise ValueError("Empty editorial analysis")
                    article["paragraphs"].append(record["analysis"])
            db.execute("UPDATE queue SET state = ?, review_reason = ?, payload = ? WHERE id = ?",
                       (state, record["reason"], json.dumps(article, ensure_ascii=False), record["id"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    discover = commands.add_parser("discover-wdi")
    for flag in ("inflation", "gdp", "archive", "countries", "covered"):
        discover.add_argument(f"--{flag}", type=Path, required=True)
    projects = commands.add_parser("discover-projects")
    projects.add_argument("--archive", required=True, type=Path)
    projects.add_argument("--workbook", required=True, type=Path)
    packet = commands.add_parser("intake-verified")
    packet.add_argument("--archive", required=True, type=Path)
    packet.add_argument("--packet", required=True, type=Path)
    fetch = commands.add_parser("fetch-sources")
    fetch.add_argument("--host", action="append", required=True)
    fetch.add_argument("--cache", type=Path, required=True)
    fetch.add_argument("--limit", type=int, default=20)
    fetch.add_argument("--retry-blocked", action="store_true")
    commands.add_parser("review").add_argument("decisions", type=Path)
    export = commands.add_parser("export")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--state", default="accepted")
    commands.add_parser("status")
    args = parser.parse_args()
    with sqlite3.connect(args.db) as db:
        initialize(db)
        if args.command == "discover-wdi":
            intake(db, args)
        elif args.command == "discover-projects":
            discover_projects(db, args)
        elif args.command == "intake-verified":
            intake_packet(db, args)
        elif args.command == "fetch-sources":
            fetch_sources(db, args)
        elif args.command == "review":
            review(db, args.decisions)
        elif args.command == "export":
            result = [dict(json.loads(payload), review_reason=reason) for payload, reason in db.execute(
                "SELECT payload, review_reason FROM queue WHERE state = ? ORDER BY id", (args.state,))]
            with args.output.open("x", encoding="utf-8") as file:
                json.dump(result, file, ensure_ascii=False, indent=2)
                file.write("\n")
        else:
            for state, count in db.execute("SELECT state, COUNT(*) FROM queue GROUP BY state ORDER BY state"):
                print(f"{state}: {count}")
            for result, count in db.execute("SELECT result, COUNT(*) FROM source_fetches GROUP BY result"):
                print(f"source_fetch {result}: {count}")


if __name__ == "__main__":
    main()
