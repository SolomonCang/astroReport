import os
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch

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

    def test_resend_reuses_idempotency_header_on_retry_and_omits_it_by_default(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        args = dict(
            api_key="rk", from_email=self.cfg.from_email, to_emails=self.cfg.recipients,
            subject="Report", html_body="<html/>",
        )
        with patch.object(delivery.time, "sleep"), patch.object(
            delivery.urllib.request, "urlopen", side_effect=[TimeoutError(), response, response]
        ) as request:
            self.assertTrue(delivery.send_resend_email(**args, idempotency_key="repeat-me")[0])
            self.assertTrue(delivery.send_resend_email(**args)[0])
        keys = [call.args[0].get_header("Idempotency-key") for call in request.call_args_list]
        self.assertEqual(keys, ["repeat-me", "repeat-me", None])

    def test_scheduled_broadcast_and_summary_alert_have_distinct_stable_keys(self):
        with patch.object(delivery, "send_resend_email", return_value=(True, "HTTP 200")) as send:
            for fallback in (0, 5, 0, 5):
                delivery.deliver_daily_email(
                    report=_make_report(fallback=fallback), html_body="<html/>",
                    email_cfg=self.cfg, resend_api_key="rk", scheduled=True,
                )
        keys = [call.kwargs["idempotency_key"] for call in send.call_args_list]
        self.assertEqual(keys, ["astroreport/daily/2026-12-03", "astroreport/summary-alert/2026-12-03"] * 2)

    def test_fetch_alert_only_notifies_admin_with_escaped_reason_and_run_link(self):
        env = {"GITHUB_REPOSITORY": "example/astroReport", "GITHUB_RUN_ID": "123"}
        with patch.dict(os.environ, env), patch.object(
            delivery, "send_resend_email", return_value=(True, "HTTP 200")
        ) as send:
            outcome = delivery.deliver_fetch_alert(
                announcement_date="2026-12-22",
                reason="RSS & Atom <empty>",
                email_cfg=self.cfg,
                resend_api_key="rk",
            )
        self.assertTrue(outcome.sent)
        self.assertEqual(outcome.status, "admin_alert_sent")
        send.assert_called_once()
        args = send.call_args.kwargs
        self.assertEqual(args["to_emails"], ["admin@example.com"])
        self.assertEqual(args["idempotency_key"], "astroreport/fetch-alert/2026-12-22")
        self.assertIn("2026-12-22", args["subject"])
        self.assertIn("截至最后一次定时检查，仍未取得可投递的新论文", args["html_body"])
        self.assertIn("RSS &amp; Atom &lt;empty&gt;", args["html_body"])
        self.assertIn("https://github.com/example/astroReport/actions/runs/123", args["html_body"])

    def test_fetch_alert_missing_config_never_uses_subscribers(self):
        with patch.object(delivery, "send_resend_email") as send:
            for cfg, key in (
                (self.cfg, ""),
                (replace(self.cfg, admin_email=""), "rk"),
                (replace(self.cfg, from_email=""), "rk"),
            ):
                outcome = delivery.deliver_fetch_alert(
                    announcement_date="2026-12-22", reason="empty", email_cfg=cfg, resend_api_key=key
                )
                self.assertFalse(outcome.sent)
            send.assert_not_called()

    def test_fetch_alert_delivery_failure_does_not_fall_back_to_broadcast(self):
        with patch.object(delivery, "send_resend_email", return_value=(False, "HTTP 503")) as send:
            outcome = delivery.deliver_fetch_alert(
                announcement_date="2026-12-22", reason="empty", email_cfg=self.cfg, resend_api_key="rk"
            )
        self.assertEqual(outcome, delivery.DeliveryOutcome(False, "admin_alert_failed", "HTTP 503"))
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["to_emails"], [self.cfg.admin_email])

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
        self.assertFalse(send.call_args.kwargs["idempotency_key"])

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
        self.assertFalse(send.call_args.kwargs["idempotency_key"])


if __name__ == "__main__":
    unittest.main()
