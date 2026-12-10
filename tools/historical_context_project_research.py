"""Build a research-only project evidence queue from pinned World Bank document receipts."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from historical_context import atomic_lines
from historical_context_sources import read


DOCUMENT_TYPES = {
    "Project Appraisal Document": "financing plan and terms",
    "Financing Agreement": "executed financing terms",
    "Loan Agreement": "executed loan terms",
    "Credit Agreement": "executed credit terms",
    "Grant Agreement": "executed grant terms",
    "Project Paper": "financing change or project terms",
    "Program Document": "programme financing and commitments",
    "Restructuring Paper": "financing or covenant changes",
    "Implementation Completion and Results Report": "reported project results",
    "Implementation Completion Report Review": "independent project results review",
}
HOSTS = {"documents.worldbank.org", "documents1.worldbank.org"}


def documented_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T00:00:00Z)?", value):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def official_document(value):
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    if (parsed.netloc not in HOSTS or parsed.scheme not in {"https", "http"}
            or not parsed.path.startswith("/curated/en/")):
        return None
    return urlunsplit(parsed._replace(scheme="https"))


def evidence_queue(roster, receipts, response_dir):
    articles = {}
    for item in roster:
        project = item["project_ids"]
        if len(project) != 1 or not re.fullmatch(r"project:wb:P[0-9]{6}", project[0]):
            raise ValueError(f"{item['id']}: exactly one immutable World Bank project ID required")
        project_id = project[0].removeprefix("project:wb:")
        if project_id in articles:
            raise ValueError(f"Duplicate project in research roster: {project_id}")
        articles[project_id] = item

    queue = defaultdict(dict)
    counts = Counter()
    page_sets = defaultdict(dict)
    for filename, receipt in sorted(receipts.items()):
        endpoint = urlsplit(receipt["url"])
        if (Path(filename).name != filename or (endpoint.scheme, endpoint.netloc, endpoint.path)
                != ("https", "search.worldbank.org", "/api/v2/wds")):
            raise ValueError("Invalid World Bank receipt")
        path = response_dir / filename
        content = path.read_bytes()
        if sha256(content).hexdigest() != receipt["sha256"]:
            raise ValueError(f"Response hash mismatch: {filename}")
        payload = read(path, content)
        documents = payload["documents"]
        targets = set(receipt["target_project_ids"])
        if not targets <= articles.keys():
            raise ValueError("Receipt refers to a project outside the frozen roster")
        page_key = tuple(sorted(targets))
        offset, size, total = (int(payload[key]) for key in ("os", "rows", "total"))
        page_sets[page_key][offset] = (size, total)
        for document in documents.values():
            if not isinstance(document, dict):
                continue
            project_id = document.get("projectid")
            if not isinstance(project_id, str) or project_id not in targets:
                counts["unmatched_documents"] += 1
                continue
            doc_id = document.get("id")
            kind = document.get("docty")
            when = documented_date(document.get("docdt"))
            available = documented_date(document.get("disclosure_date"))
            url = official_document(document.get("pdfurl")) or official_document(document.get("url"))
            if not doc_id or kind not in DOCUMENT_TYPES or not when or not url:
                continue
            embedded_ids = set(re.findall(r"P[0-9]{6}(?![0-9])", urlsplit(url).path))
            if embedded_ids and project_id not in embedded_ids:
                counts["conflicting_filename_project_id"] += 1
                continue
            item = articles[project_id]
            article_date = date.fromisoformat(item["date"])
            if not available or available < when:
                timing = "public_date_unverified"
            elif available < article_date:
                timing = "prior_public_document"
            elif when >= article_date:
                timing = "later_dated_document"
            else:
                timing = "earlier_document_later_disclosure"
            candidate = {"article_id": item["id"], "article_url": item["url"], "article_date": item["date"],
                         "project_id": project_id, "countries": item["countries"], "document_id": doc_id,
                         "document_type": kind, "document_date": when.isoformat(),
                         "disclosure_date": available.isoformat() if available else None,
                         "timing": timing, "document_url": url, "research_focus": DOCUMENT_TYPES[kind],
                         "metadata_sha256": receipt["sha256"], "metadata_url": receipt["url"],
                         "retrieved_at": receipt["fetched_at"], "status": "needs_source_and_rights_review"}
            previous = queue[project_id].setdefault(doc_id, candidate)
            if previous != candidate:
                raise ValueError(f"Conflicting receipts for {project_id}/{doc_id}")
    for pages in page_sets.values():
        end = 0
        totals = {total for _, total in pages.values()}
        for offset, (size, _) in sorted(pages.items()):
            if offset > end:
                break
            end = max(end, offset + size)
        if len(totals) != 1 or end < max(totals):
            counts["incomplete_queries"] += 1
    rows = [candidate for responses in queue.values() for candidate in responses.values()]
    counts.update(row["timing"] for row in rows)
    return rows, {
        "target_projects": len(articles), "projects_with_document_leads": len(queue),
        "projects_with_prior_public_document": len({row["project_id"] for row in rows
                                                   if row["timing"] == "prior_public_document"}),
        "document_leads": len(rows), **counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("roster", "receipts", "response-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    queue, summary = evidence_queue(read(args.roster), read(args.receipts), args.response_dir)
    atomic_lines(args.output / "project-evidence-leads.jsonl", queue)
    atomic_lines(args.output / "project-evidence-summary.json", [summary])
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
