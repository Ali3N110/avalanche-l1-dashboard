"""Fill the block-count cache. Safe to stop and restart.

python scripts/backfill.py [chain_id ...]     (default: every chain with a public RPC)
"""
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from l1dash import series as S  # noqa: E402
from l1dash.sources import blockscan  # noqa: E402


def main():
    with open(os.path.join(ROOT, "config", "chains.json"), encoding="utf8") as f:
        chains = json.load(f)["chains"]
    want = set(sys.argv[1:])
    end = S.last_complete_day(datetime.now(timezone.utc))
    bad = 0
    for c in chains:
        if not c.get("rpc") or (want and str(c["chain_id"]) not in want):
            continue
        try:
            blockscan.update(c, os.path.join(ROOT, "data", "cache", "rpc"), c["scan_from"], end,
                             log=lambda *a: print(*a, flush=True))
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"FAILED {c['name']}: {type(e).__name__}: {str(e)[:300]}", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
