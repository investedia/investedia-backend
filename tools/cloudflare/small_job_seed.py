"""Pack only reviewed public snapshot inputs. No network, mutable worktree files or uploads."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "workers/news-trial"))
from runner import encode_bundle, validate_data


def pack(checkout, job):
    def git(*args):
        return subprocess.check_output(["git", "--no-lazy-fetch", "-c", "safe.directory=" + str(checkout.resolve()), "-C", str(checkout), *args])
    commit = git("rev-parse", "HEAD").decode().strip()
    if job == "hist-data":
        files = {}
        for name in git("ls-tree", "--name-only", commit + ":assets/hist").decode().splitlines():
            if name.endswith(".json") and name != "TASI.json":
                chart = json.loads(git("show", commit + ":assets/hist/" + name))
                if chart.get("src") == "Yahoo Finance":
                    files[name] = chart
    elif job == "news-prices":
        # Read-only projection. No call records, predictions or results in the image or seed.
        pending = {}
        for call in json.loads(git("show", commit + ":assets/globe/news-ledger.json"))["calls"]:
            symbol = call.get("sym")
            if call.get("res") == "pending" and not call.get("legacy") and symbol and not symbol.startswith("FRED:"):
                pending.setdefault(symbol, call.get("name") or symbol)
        files = {"pending-symbols.json": pending}
    return encode_bundle(validate_data({"files": files}, job))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frontend", type=Path)
    parser.add_argument("job", choices=["hist-data", "news-prices"])
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[2] / ".local" / (args.job + "-seed.json.gz")
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(pack(args.frontend, args.job))
    print("Local seed only", output.name, output.stat().st_size)
