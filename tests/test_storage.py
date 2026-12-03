import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from astroreport.config import load_config
from astroreport.models import DailyReport, HighlightItem, Paper, PaperSummary, RunStats, TopicGroup
from astroreport.storage import (
    cleanup_expired_reports,
    filter_duplicate_papers,
    load_daily_snapshot,
    load_seen_papers,
    save_daily_snapshot,
    save_seen_papers,
    update_seen_papers,
)


class StorageAndConfigTests(unittest.TestCase):
    def test_seen_ledger_survives_5_day_report_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(
                json.dumps({"report": {"retention_days": 5, "dedup_lookback_days": 30}}),
                encoding="utf-8",
            )
            index_path = root / "index.json"
            seen_path = root / "seen_papers.json"

            # 10 天前的旧报告在 index.json 中已过期
            index_path.write_text(
                json.dumps({
                    "reports": [{
                        "date": "2026-11-20",
                        "created_at": "2026-11-20T05:00:00+00:00",
                        "expire_at": "2026-11-25T05:00:00+00:00",
                        "report_path": "reports/nonexistent.md",
                        "digest_path": "reports/nonexistent.digest.md",
                        "paper_links": ["https://arxiv.org/abs/2611.11111"],
                    }]
                }),
                encoding="utf-8",
            )

            # 首次加载自动从 index.json 冷启动迁移，然后落盘到 seen_papers.json
            seen = load_seen_papers(seen_path, seed_index_path=index_path)
            self.assertEqual(seen.get("2611.11111"), "2026-11-20")
            save_seen_papers(seen_path, seen)

            # 执行 5 天报告清理：index.json 旧记录被删除
            deleted = cleanup_expired_reports(
                index_path=index_path,
                config_path=cfg_path,
                now=dt.datetime(2026, 12, 3, 5, 0, tzinfo=dt.timezone.utc),
            )
            self.assertEqual(deleted, 1)

            # 即使 index.json 已清空，独立账本 seen_papers.json 仍能准确拦截第 13 天重复论文！
            reloaded_seen = load_seen_papers(seen_path, seed_index_path=index_path)
            papers = [
                Paper(id="2611.11111", title="Old", summary="s"),
                Paper(id="2612.22222", title="New", summary="s"),
            ]
            deduped, removed = filter_duplicate_papers(
                papers, reloaded_seen, report_date="2026-12-03", lookback_days=30
            )
            self.assertEqual(removed, 1)
            self.assertEqual([p.id for p in deduped], ["2612.22222"])

            # 更新账本并裁剪超期记录
            updated = update_seen_papers(
                {"2609.00001": "2026-09-01", **reloaded_seen},
                deduped,
                report_date="2026-12-03",
                ledger_retention_days=45,
            )
            self.assertNotIn("2609.00001", updated)
            self.assertIn("2611.11111", updated)
            self.assertEqual(updated["2612.22222"], "2026-12-03")

    def test_daily_snapshot_round_trip(self):
        report = DailyReport(
            report_date="2026-12-03",
            report_url="https://github.com/example/reports/2026-12-03.md",
            global_summary="今日概览。",
            papers=[Paper(id="2612.00001", title="Star B-field", summary="abs", authors=["A. B"], comments="12 pages")],
            summaries={
                "2612.00001": PaperSummary(
                    id="2612.00001",
                    summary="测得恒星偶极磁场。",
                    keywords=["ZDI", "恒星磁场"],
                    focus_area="恒星磁场",
                    relevance="high",
                    facilities=["SPIRou"],
                )
            },
            groups=[TopicGroup(label="恒星磁场", intro="磁场拓扑", is_focus=True, paper_ids=["2612.00001"])],
            highlights=[HighlightItem(paper_id="2612.00001", why_it_matters="首次给出高信噪比 ZDI 重构")],
            stats=RunStats(report_date="2026-12-03", fetched_papers=5, filtered_replace=1, papers=1, focus_papers=1),
            generated_at="2026-12-03T05:30:00+00:00",
        )
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "latest.json"
            save_daily_snapshot(snap, report)
            loaded = load_daily_snapshot(snap)
        self.assertEqual(loaded.to_dict(), report.to_dict())

    def test_config_env_overrides_recipients_and_admin(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(
                json.dumps({
                    "arxiv": {"categories": ["astro-ph.SR"]},
                    "email": {"from_email": "r@example.com", "admin_email": "old@example.com"},
                    "mail_list": ["file@example.com"],
                }),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"REPORT_RECIPIENTS": "a@test.com, b@test.com; a@test.com", "ADMIN_EMAIL": "admin@test.com"},
                clear=False,
            ):
                cfg = load_config(cfg_path)
        self.assertEqual(cfg.email.recipients, ["a@test.com", "b@test.com"])
        self.assertEqual(cfg.email.admin_email, "admin@test.com")


if __name__ == "__main__":
    unittest.main()
