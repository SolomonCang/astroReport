#!/usr/bin/env python3
"""astroReport 每日主流程入口（兼容 python -m scripts.run_daily 与 python scripts/run_daily.py）。"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from astroreport.pipeline import run_daily_pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the astroReport daily digest")
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="Check arXiv announcement and dedup; do not call the model, write reports or send mail",
    )
    parser.add_argument(
        "--scheduled",
        choices=("regular", "final"),
        help="Skip completed dates, and notify the admin only on the last scheduled check",
    )
    args = parser.parse_args(argv if argv is not None else [])
    return run_daily_pipeline(fetch_only=args.fetch_only, scheduled=args.scheduled)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
