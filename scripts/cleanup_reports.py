#!/usr/bin/env python3
"""清理超过保留期的报告文件与 index.json 条目（不影响独立去重账本 data/seen_papers.json）。"""
from __future__ import annotations

from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from astroreport.storage import DEFAULT_INDEX_PATH, cleanup_expired_reports


def main() -> int:
    deleted = cleanup_expired_reports(index_path=DEFAULT_INDEX_PATH)
    print(f"cleanup_deleted={deleted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
