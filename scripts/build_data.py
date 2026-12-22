"""Refresh every file in /data. Exit codes: 0 published, 1 error, 2 validation failed (last good data kept)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from l1dash.build import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
