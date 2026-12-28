"""Run from backend or pipe into the offline image. Use only the staged saved catalog."""
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0, "workers/news-trial")
import index_job as index
import runner


def inputs(copies):
    rows = json.loads((index.BASELINE / "all.json").read_bytes())
    ids = [row["id"] for row in rows]
    if copies == 1:
        return ids, None
    # Model growth from the private row cache without fetching or fabricating articles.
    extras = {}
    for row in rows:
        sid = "synthetic-capacity-test-1-" + row["id"]
        extras[sid] = {"row": {**row, "id": sid}, "tickers": []}
    info = json.loads((index.BASELINE / "baseline.json").read_bytes())
    state = gzip.compress(index.dump({"baseline_sha256": info["catalog_sha256"], "extras": extras}), mtime=0)
    return ids + list(extras), state


def run(copies, destination=None):
    assert copies in (1, 2)
    ids, state = inputs(copies)
    def fetch(name, limit):
        assert name == "index-state.json.gz" and limit == index.MAX_FILE
        return state
    seed = runner.decode_bundle(index.dump({"ids": ids}), lambda value: value)
    files, summary = index.build_index(seed, fetch=fetch)
    assert summary["articles"] == len(ids) and summary["gemini_calls"] == 0
    manifest = json.loads(files["manifest.json"])
    result = {"rows": len(ids), "pages": len(manifest["pages"]), "bytes": len(files["all.json"]),
              "state_bytes": len(files["state.json.gz"]), "manifest_bytes": len(files["manifest.json"])}
    if sys.platform == "linux":
        import resource
        result["peak_rss_KiB"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if destination:
        for name, body in files.items():
            (destination / name).write_bytes(body)
    print(json.dumps(result))


if __name__ == "__main__":
    run(int(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
