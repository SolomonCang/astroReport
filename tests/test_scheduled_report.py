"""覆盖相互独立的定时运行，无需实际请求 arXiv、模型或邮件服务。"""

from contextlib import chdir, redirect_stdout
import datetime as dt
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from astroreport import pipeline
from astroreport.delivery import DeliveryOutcome
from astroreport.llm_client import SummarizationResult
from astroreport.models import FetchResult, Paper, PaperSummary


DAY = "2026-12-22"
PAPER = Paper("2612.31483", "New planets", "An observational study.")
EMPTY = FetchResult([], raw_count=0, source="list")
REVISIONS = FetchResult([], raw_count=27, filtered_replace_count=27, source="list")
READY = FetchResult([PAPER], raw_count=1, source="list")


class ScheduledReportTests(unittest.TestCase):
    def setUp(self):
        # 拦截模拟场景中的 ::error:: 和 ::warning::，避免被 Actions 当成真实告警。
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"RESEND_API_KEY": "test", "ADMIN_EMAIL": "a@example.org"}))
        self.fetch = self.enterContext(patch.object(pipeline, "fetch_announcement_papers"))
        self.alert = self.enterContext(patch.object(
            pipeline, "deliver_fetch_alert", return_value=DeliveryOutcome(True, "admin_alert_sent")
        ))
        self.mail = self.enterContext(patch.object(
            pipeline, "deliver_daily_email", return_value=DeliveryOutcome(True, "sent")
        ))
        self.summarize = self.enterContext(patch.object(
            pipeline, "summarize_papers",
            return_value=SummarizationResult("概览", {PAPER.id: PaperSummary(PAPER.id, "发现新行星")}, [], []),
        ))

    def check_at(self, hour, **kwargs):
        return pipeline.run_daily_pipeline(
            now_utc=dt.datetime(2026, 12, 22, hour, tzinfo=dt.timezone.utc),
            scheduled="final" if hour == 13 else "regular",
            **kwargs,
        )

    def test_retry_after_empty_sends_once_and_preserves_completed_report(self):
        self.fetch.side_effect = [EMPTY, READY]
        self.assertEqual(self.check_at(8), 0)
        self.assertEqual(list(Path.cwd().iterdir()), [])
        self.assertEqual(self.check_at(10), 0)
        status = json.loads(Path("data/last_run.json").read_text())
        self.assertEqual(status["report_date"], DAY)
        self.assertEqual(status["email_status"], "sent")
        self.assertEqual(status["papers"], 1)
        self.assertEqual(self.check_at(13), 0)
        self.assertEqual(self.fetch.call_count, 2)
        self.summarize.assert_called_once()
        self.mail.assert_called_once()
        self.assertTrue(self.mail.call_args.kwargs["scheduled"])
        self.alert.assert_not_called()

    def test_final_attempt_can_recover_from_network_and_revisions(self):
        self.fetch.side_effect = [RuntimeError("stale"), REVISIONS, READY]
        for hour in (8, 10, 13):
            self.assertEqual(self.check_at(hour), 0)
        self.mail.assert_called_once()
        self.alert.assert_not_called()

    def test_admin_alert_and_failed_mail_do_not_count_as_broadcasts(self):
        self.fetch.return_value = READY
        self.mail.side_effect = [
            DeliveryOutcome(True, "admin_alert_sent"),
            DeliveryOutcome(False, "failed"),
            DeliveryOutcome(True, "sent"),
        ]
        for hour in (8, 10):
            self.assertEqual(self.check_at(hour), 0)
            self.assertFalse(Path("data/seen_papers.json").exists())
        self.assertEqual(self.check_at(13), 0)
        self.assertEqual(self.mail.call_count, 3)
        self.assertEqual(json.loads(Path("data/seen_papers.json").read_text())["papers"], {PAPER.id: DAY})

    def test_final_delivery_failure_is_visible(self):
        self.fetch.return_value = READY
        self.mail.return_value = DeliveryOutcome(False, "failed")
        self.assertNotEqual(self.check_at(13), 0)
        self.alert.assert_not_called()
        self.assertIn("::error::", self.log.getvalue())
        self.assertFalse(Path("data/seen_papers.json").exists())

    def test_final_failure_alerts_without_writing_or_summarizing(self):
        for result in (EMPTY, REVISIONS, RuntimeError("stale listing")):
            with self.subTest(result=result):
                self.alert.reset_mock()
                self.log.seek(0)
                self.log.truncate()
                self.fetch.side_effect = [result] * 3
                for hour in (8, 10):
                    self.assertEqual(self.check_at(hour), 0)
                    self.alert.assert_not_called()
                self.assertNotEqual(self.check_at(13), 0)
                self.assertEqual(self.log.getvalue().count("::warning::"), 2)
                self.assertEqual(self.log.getvalue().count("::error::"), 1)
                self.alert.assert_called_once()
                self.assertEqual(self.alert.call_args.kwargs["announcement_date"], DAY)
                self.assertEqual(list(Path.cwd().iterdir()), [])
                self.summarize.assert_not_called()
                self.mail.assert_not_called()

    def test_fetch_only_never_alerts_or_writes(self):
        self.fetch.side_effect = [REVISIONS, RuntimeError("stale")]
        self.assertEqual(self.check_at(13, fetch_only=True), 0)
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.check_at(13, fetch_only=True)
        self.alert.assert_not_called()
        self.mail.assert_not_called()
        self.summarize.assert_not_called()
        self.assertEqual(list(Path.cwd().iterdir()), [])

    def test_older_report_and_previous_empty_do_not_block_retry(self):
        Path("data").mkdir()
        status = Path("data/last_run.json")
        status.write_text(json.dumps({"report_date": "2026-12-21", "papers": 7}))
        self.fetch.side_effect = [REVISIONS, READY]
        self.assertEqual(self.check_at(8), 0)
        self.assertEqual(json.loads(status.read_text())["papers"], 7)
        status.write_text(json.dumps({"report_date": DAY, "papers": 0, "email_status": "skipped_empty"}))
        self.assertEqual(self.check_at(10), 0)
        self.mail.assert_called_once()

    def test_late_runner_uses_the_announcement_day_after_beijing_midnight(self):
        self.fetch.return_value = READY
        self.assertEqual(self.check_at(17), 0)
        self.assertEqual(self.mail.call_args.kwargs["report"].report_date, DAY)
