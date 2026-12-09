"""Shared helpers for backfill context enrichment (no network, no third-party packages)."""
import hashlib
import json
import re

SCHEMA = "investedia.backfill-context/v1"
PACK_VERSION = "pack-3"          # bump when pack semantics change (invalidates pack cache)
PROMPT_VERSION = "ctx-1"         # bump when the writer prompt changes (invalidates results)
RULES_VERSION = "check-4"        # bump when the deterministic checker changes
COMPOSER_VERSION = "compose-2"
SHARDS = 256

MONTHS = "January February March April May June July August September October November December".split()

SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|sa|s\.a|ag|nv|n\.v|se|spa|s\.p\.a|"
                    r"ab|asa|oyj|bhd|berhad|tbk|pt|llc|lp|group|holdings?|international|the)\b\.?", re.I)


def norm_company(name):
    s = SUFFIX.sub(" ", (name or "").lower())
    s = re.sub(r"[^a-z0-9&]+", " ", s)
    return " ".join(s.split())


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(obj_or_bytes):
    b = obj_or_bytes if isinstance(obj_or_bytes, (bytes, bytearray)) else canonical(obj_or_bytes).encode()
    return hashlib.sha256(b).hexdigest()


def shard_of(article_id, shards=SHARDS):
    """Stable shard for an article id: first byte of sha1(id) -> '00'..'ff'."""
    return hashlib.sha1(article_id.encode()).hexdigest()[:2] if shards == 256 else \
        "%02x" % (int(hashlib.sha1(article_id.encode()).hexdigest(), 16) % shards)


def nice_date(d):
    y, m, dd = map(int, d[:10].split("-"))
    return f"{dd} {MONTHS[m - 1]} {y}"


def month_year(d):
    y, m = int(d[:4]), int(d[5:7])
    return f"{MONTHS[m - 1]} {y}"
