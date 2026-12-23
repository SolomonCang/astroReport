from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from astroreport.config import DEFAULT_CONFIG_PATH, load_config
from astroreport.models import DailyReport, Paper
from astroreport.text_clean import normalize_arxiv_id, paper_key

UTC = dt.timezone.utc
DEFAULT_INDEX_PATH = "reports/index.json"
DEFAULT_SEEN_PATH = "data/seen_papers.json"
DEFAULT_SNAPSHOT_PATH = "data/latest_report.json"
DEFAULT_STATUS_PATH = "data/last_run.json"


def save_text(path: str | Path, text: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def save_json(path: str | Path, payload: Any) -> None:
    save_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def has_sent_report(path: str | Path, report_date: str) -> bool:
    """管理员收到告警也可能有 email_sent=true，只有 sent 表示已群发。"""
    status = Path(path)
    if not status.exists():
        return False
    record = json.loads(status.read_text(encoding="utf-8"))
    return record.get("report_date") == report_date and record.get("email_status") == "sent"


def load_index(path: str | Path = DEFAULT_INDEX_PATH) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {"reports": []}
    return json.loads(p.read_text(encoding="utf-8"))


def save_index(path: str | Path, index: dict[str, Any]) -> None:
    save_json(path, index)


def upsert_index_entry(index: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    reports = list(index.get("reports", []))
    target_date = entry.get("date")
    replaced = False
    for idx, item in enumerate(reports):
        if item.get("date") == target_date:
            reports[idx] = entry
            replaced = True
            break
    if not replaced:
        reports.append(entry)
    index["reports"] = sorted(
        reports,
        key=lambda x: str(x.get("created_at", "")),
        reverse=True,
    )
    return index


def load_seen_papers(
    path: str | Path = DEFAULT_SEEN_PATH,
    *,
    seed_index_path: str | Path = DEFAULT_INDEX_PATH,
) -> dict[str, str]:
    """加载独立去重账本；若首次运行尚未创建，自动从 reports/index.json 迁移历史 ID。"""
    seen_path = Path(path)
    if seen_path.exists():
        raw = json.loads(seen_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            # 兼容 {"papers": {...}} 或直接扁平 {"id": "YYYY-MM-DD"} 两种形态
            mapping = raw.get("papers", raw) if isinstance(raw.get("papers"), dict) else raw
            return {
                normalize_arxiv_id(k): str(v).strip()
                for k, v in mapping.items()
                if normalize_arxiv_id(k) and isinstance(v, str)
            }

    # 首次冷启动迁移：从 reports/index.json 提取历史 paper_links
    seeded: dict[str, str] = {}
    index = load_index(seed_index_path)
    for item in index.get("reports", []):
        date_text = str(item.get("date", "")).strip()
        try:
            dt.date.fromisoformat(date_text)
        except ValueError:
            continue
        links = item.get("paper_links", [])
        if not isinstance(links, list):
            continue
        for link in links:
            key = normalize_arxiv_id(str(link))
            if key and (key not in seeded or date_text > seeded[key]):
                seeded[key] = date_text
    return seeded


def filter_duplicate_papers(
    papers: list[Paper],
    seen_map: dict[str, str],
    *,
    report_date: str,
    lookback_days: int,
) -> tuple[list[Paper], int]:
    """根据独立账本在 lookback_days 窗口内过滤已推送文献（同时做当日去重）。"""
    today = dt.date.fromisoformat(report_date)
    cutoff = today - dt.timedelta(days=lookback_days)

    recent_keys: set[str] = set()
    for pid, seen_date_str in seen_map.items():
        try:
            seen_date = dt.date.fromisoformat(seen_date_str)
        except ValueError:
            continue
        if cutoff <= seen_date < today:
            recent_keys.add(pid)

    deduped: list[Paper] = []
    removed = 0
    for paper in papers:
        key = paper_key(paper)
        if key and key in recent_keys:
            removed += 1
            continue
        deduped.append(paper)
        if key:
            recent_keys.add(key)
    return deduped, removed


def update_seen_papers(
    seen_map: dict[str, str],
    papers: list[Paper],
    *,
    report_date: str,
    ledger_retention_days: int,
) -> dict[str, str]:
    """写入当日推送 ID 并清理超过 ledger_retention_days 的陈旧记录。"""
    today = dt.date.fromisoformat(report_date)
    cutoff = today - dt.timedelta(days=ledger_retention_days)

    updated: dict[str, str] = {}
    for pid, date_str in seen_map.items():
        try:
            seen_date = dt.date.fromisoformat(date_str)
        except ValueError:
            continue
        if seen_date >= cutoff:
            updated[pid] = date_str

    for paper in papers:
        key = paper_key(paper)
        if key:
            updated[key] = report_date

    return dict(sorted(updated.items(), key=lambda kv: (kv[1], kv[0]), reverse=True))


def save_seen_papers(path: str | Path, seen_map: dict[str, str]) -> None:
    save_json(path, {"papers": seen_map})


def save_daily_snapshot(path: str | Path, report: DailyReport) -> None:
    save_json(path, report.to_dict())


def load_daily_snapshot(path: str | Path = DEFAULT_SNAPSHOT_PATH) -> DailyReport:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return DailyReport.from_dict(data)


def _parse_datetime(value: str) -> dt.datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _resolve_expire_time(report: dict[str, Any], ttl_days: int) -> dt.datetime | None:
    expire_at = report.get("expire_at", "")
    if isinstance(expire_at, str):
        expire_dt = _parse_datetime(expire_at)
        if expire_dt is not None:
            return expire_dt

    created_at = report.get("created_at", "")
    if isinstance(created_at, str):
        created_dt = _parse_datetime(created_at)
        if created_dt is not None:
            return created_dt + dt.timedelta(days=ttl_days)

    report_date = report.get("date", "")
    if isinstance(report_date, str):
        try:
            day = dt.date.fromisoformat(report_date.strip())
            created_dt = dt.datetime.combine(day, dt.time(0, tzinfo=UTC))
            return created_dt + dt.timedelta(days=ttl_days)
        except ValueError:
            return None
    return None


def _is_safe_report_path(path: str) -> bool:
    normalized = os.path.normpath(path).replace("\\", "/")
    parts = normalized.split("/")
    return normalized.startswith("reports/") and ".." not in parts


def cleanup_expired_reports(
    index_path: str | Path = DEFAULT_INDEX_PATH,
    *,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    now: dt.datetime | None = None,
) -> int:
    """清理过期报告文件与 index.json 条目，不触碰 data/seen_papers.json 去重账本。"""
    cfg = load_config(config_path)
    ttl_days = cfg.report.retention_days
    current = now or dt.datetime.now(UTC)

    index = load_index(index_path)
    reports = index.get("reports", [])
    kept: list[dict[str, Any]] = []
    removed_count = 0

    for report in reports:
        expire_dt = _resolve_expire_time(report, ttl_days)
        if expire_dt is None or expire_dt > current:
            kept.append(report)
            continue

        for key in ("report_path", "digest_path"):
            rel_path = report.get(key, "")
            if isinstance(rel_path, str) and rel_path and _is_safe_report_path(rel_path):
                if os.path.exists(rel_path):
                    os.remove(rel_path)
        removed_count += 1

    index["reports"] = kept
    save_index(index_path, index)
    return removed_count
