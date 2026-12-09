"""Checkpoint state in one SQLite file (WAL). Every completed article is committed as soon as it finishes, so an
interrupted run resumes where it stopped: packs are reused by digest and finished (id, pack digest, prompt, model)
keys are skipped."""
import json
import sqlite3
import time
import zlib

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS packs (
  id TEXT PRIMARY KEY, digest TEXT NOT NULL, index_digest TEXT NOT NULL, tier TEXT NOT NULL,
  year TEXT, cc TEXT, rows INTEGER, pack BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS packs_tier ON packs(tier);
CREATE TABLE IF NOT EXISTS results (
  id TEXT NOT NULL, digest TEXT NOT NULL, prompt TEXT NOT NULL, model TEXT NOT NULL,
  status TEXT NOT NULL,            -- pass | review | held | error
  attempts INTEGER, words INTEGER, issues TEXT, article BLOB,
  tin INTEGER, tout INTEGER, cached INTEGER, cost REAL, latency REAL, run TEXT, ts REAL,
  PRIMARY KEY (id, digest, prompt, model));
CREATE INDEX IF NOT EXISTS results_status ON results(status);
CREATE TABLE IF NOT EXISTS ledger (
  run TEXT PRIMARY KEY, model TEXT, reserved_microusd INTEGER, calls INTEGER, tin INTEGER, tout INTEGER,
  state TEXT, ts REAL);
"""


def z(obj):
    return zlib.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), 6)


def unz(b):
    return json.loads(zlib.decompress(b))


class State:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=60)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def get_meta(self, k):
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def set_meta(self, k, v):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))

    # ---- packs ----
    def pack_digests(self):
        return dict(self.db.execute("SELECT id, index_digest FROM packs"))

    def put_packs(self, rows):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO packs VALUES (?,?,?,?,?,?,?,?)", rows)

    def pack(self, aid):
        r = self.db.execute("SELECT digest, pack FROM packs WHERE id=?", (aid,)).fetchone()
        return (r[0], unz(r[1])) if r else (None, None)

    def select(self, tiers=None, years=None, ids=None, limit=None):
        q, a = "SELECT id, digest, tier FROM packs WHERE 1=1", []
        if tiers:
            q += f" AND tier IN ({','.join('?' * len(tiers))})"; a += list(tiers)
        if years:
            q += f" AND year IN ({','.join('?' * len(years))})"; a += list(years)
        if ids:
            q += f" AND id IN ({','.join('?' * len(ids))})"; a += list(ids)
        q += " ORDER BY id"
        rows = self.db.execute(q, a).fetchall()
        return rows[:limit] if limit else rows

    # ---- results ----
    def done_keys(self, prompt, model):
        return {(i, d) for i, d in self.db.execute(
            "SELECT id, digest FROM results WHERE prompt=? AND model=? AND status IN ('pass','review')", (prompt, model))}

    def put_result(self, r):
        self.db.execute("INSERT OR REPLACE INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (r["id"], r["digest"], r["prompt"], r["model"], r["status"], r["attempts"], r["words"],
                         json.dumps(r["issues"]), z(r["article"]) if r.get("article") else None, r["tin"], r["tout"],
                         r.get("cached", 0), r["cost"], r["latency"], r.get("run"), time.time()))

    def prune(self, prompt):
        """Delete results from free runs that are superseded (older prompt/rules or a pack that has since changed).
        Paid results are never deleted: they are the audit trail for money spent."""
        free = "EXISTS (SELECT 1 FROM ledger l WHERE l.run LIKE results.run || '/%' AND l.state IN ('dry','dry-open'))"
        stale = "(prompt != ? OR digest != (SELECT digest FROM packs p WHERE p.id = results.id))"
        with self.db:
            n = self.db.execute(f"DELETE FROM results WHERE {stale} AND {free}", (prompt,)).rowcount
        self.db.execute("VACUUM")
        return n

    def commit(self):
        self.db.commit()

    def ledger_open(self, run, model, microusd, paid=True):
        # free (dry/replay) batches are recorded as 'dry-open' so a crash in a free run never blocks a paid one
        state = "reserved" if paid else "dry-open"
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO ledger VALUES (?,?,?,?,?,?,?,?)", (run, model, microusd, 0, 0, 0, state, time.time()))

    def ledger_close(self, run, calls, tin, tout, state):
        with self.db:
            self.db.execute("UPDATE ledger SET calls=?, tin=?, tout=?, state=?, ts=? WHERE run=?", (calls, tin, tout, state, time.time(), run))

    def open_ledger_runs(self):
        return self.db.execute("SELECT run, model, reserved_microusd FROM ledger WHERE state NOT IN ('completed','dry','dry-open')").fetchall()
