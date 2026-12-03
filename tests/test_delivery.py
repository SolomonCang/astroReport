import unittest
from unittest.mock import patch

from astroreport import delivery
from astroreport.config import EmailConfig
from astroreport.models import DailyReport, Paper, RunStats


def _make_report(*, papers: int = 10, focus: int = 3, fallback: int = 0, phase2_fallback: bool = False) -> DailyReport:
    return DailyReport(
        report_date="2026-12-03",
        report_url="https://github.com/example/reports/2026-12-03.md",
        global_summary="概览",
        papers=[Paper(id=f"2612.{i:05d}", title=f"P{i}", summary="s") for i in range(papers)],
        summaries={},
        groups=[],
        highlights=[],
        stats=RunStats(
            report_date="2026-12-03",
            papers=papers,
            focus_papers=focus,
            fallback_papers=fallback,
            phase2_fallback=phase2_fallback,
        ),
    )


class DeliveryGateTests(unittest.TestCase):
    def setUp(self):
        self.cfg = EmailConfig(
            from_email="report@astrocang.com",
            admin_email="admin@example.com",
            recipients=["u1@example.com", "u2@example.com"],
            skip_empty=True,
            max_fallback_ratio=0.30,
        )

    def test_zero_papers_skips_broadcast(self):
        report = _make_report(papers=0, focus=0)
        with patch.object(delivery, "send_resend_email") as send:
            outcome = delivery.deliver_daily_email(
                report=report, html_body="<html/>", email_cfg=self.cfg, resend_api_key="rk"
            )
        self.assertFalse(outcome.sent)
        self.assertEqual(outcome.status, "skipped_empty")
        send.assert_not_called()

    def test_high_fallback_ratio_sends_admin_alert_only(self):
        report = _make_report(papers=10, fallback=5)
        with patch.object(delivery, "send_resend_email", return_value=(True, "HTTP 200")) as send:
            outcome = delivery.deliver_daily_email(
                report=report, html_body="<html/>", email_cfg=self.cfg, resend_api_key="rk"
            )
        self.assertTrue(outcome.sent)
        self.assertEqual(outcome.status, "admin_alert_sent")
        self.assertEqual(send.call_args.kwargs["to_emails"], ["admin@example.com"])
        self.assertIn("告警", send.call_args.kwargs["subject"])

    def test_phase2_fallback_sends_admin_alert_only(self):
        report = _make_report(papers=10, fallback=0, phase2_fallback=True)
        with patch.object(delivery, "send_resend_email", return_value=(True, "HTTP 200")) as send:
            outcome = delivery.deliver_daily_email(
                report=report, html_body="<html/>", email_cfg=self.cfg, resend_api_key="rk"
            )
        self.assertEqual(outcome.status, "admin_alert_sent")
        self.assertEqual(send.call_args.kwargs["to_emails"], ["admin@example.com"])

    def test_normal_delivery_broadcasts_with_informative_subject(self):
        report = _make_report(papers=20, focus=5, fallback=1)
        with patch.object(delivery, "send_resend_email", return_value=(True, "HTTP 200")) as send:
            outcome = delivery.deliver_daily_email(
                report=report, html_body="<html/>", email_cfg=self.cfg, resend_api_key="rk"
            )
        self.assertTrue(outcome.sent)
        self.assertEqual(outcome.status, "sent")
        self.assertEqual(send.call_args.kwargs["to_emails"], ["u1@example.com", "u2@example.com"])
        self.assertIn("核心 5 篇 / 共 20 篇", send.call_args.kwargs["subject"])


if __name__ == "__main__":
    unittest.main()
