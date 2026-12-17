"""Persistent claims for company enrichment inputs on a shared SQLite host."""
import hashlib
import json
from pathlib import Path
import sqlite3


def source_hash(source_url, extract):
    normalized = " ".join(extract.split())
    evidence = json.dumps([source_url, normalized], ensure_ascii=False)
    return hashlib.sha256(evidence.encode("utf-8")).hexdigest()


class GenerationState:
    def __init__(self, path):
        path = Path(path)
        if not path.parent.is_dir():
            raise ValueError("Generation state requires an existing persistent directory")
        self.path = path
        with sqlite3.connect(self.path) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS company_generation (
                    company_id TEXT NOT NULL,
                    source_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('claimed', 'completed')),
                    PRIMARY KEY (company_id, source_hash)
                )
            """)

    def claim(self, evidence):
        """Claim each pair once, including across simultaneous local workers."""
        with sqlite3.connect(self.path) as db:
            claimed = []
            for company_id, digest in evidence:
                result = db.execute(
                    "INSERT INTO company_generation VALUES (?, ?, 'claimed') "
                    "ON CONFLICT(company_id, source_hash) DO NOTHING",
                    (company_id, digest),
                )
                if result.rowcount:
                    claimed.append(company_id)
        return claimed

    def complete(self, evidence):
        with sqlite3.connect(self.path) as db:
            db.executemany(
                "UPDATE company_generation SET status = 'completed' "
                "WHERE company_id = ? AND source_hash = ?",
                evidence,
            )
