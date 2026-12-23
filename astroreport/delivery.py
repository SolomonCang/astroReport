from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as dt
import html
import json
import os
import sys
import time
import urllib.error
import urllib.request

from astroreport.config import EmailConfig, load_config
from astroreport.models import DailyReport

RESEND_URL = "https://api.resend.com/emails"


@dataclass
class DeliveryOutcome:
    sent: bool
    status: str
    detail: str = ""


def send_resend_email(
    *,
    api_key: str,
    from_email: str,
    to_emails: list[str],
    subject: str,
    html_body: str,
    retries: int = 1,
    idempotency_key: str = "",
) -> tuple[bool, str]:
    """统一 Resend 发信客户端：支持轻量重试与密钥/收件人日志脱敏。"""
    if not api_key or not from_email or not to_emails:
        return False, "missing api_key, from_email, or recipients"

    payload = {
        "from": from_email,
        "to": to_emails,
        "subject": subject,
        "html": html_body,
    }
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "astroReport-mailer/2.0 (+github-actions)",
        "Authorization": f"Bearer {api_key}",
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    last_detail = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(RESEND_URL, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if 200 <= resp.status < 300:
                    return True, f"HTTP {resp.status}"
                last_detail = f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                message = str(json.loads(body).get("message", "Resend request failed"))
            except (ValueError, AttributeError):
                message = "Resend request failed"
            message = " ".join(message.replace(api_key, "[redacted]").splitlines())
            last_detail = f"HTTP {exc.code}: {message}"
            if 400 <= exc.code < 500 and exc.code != 429:
                print(f"::warning::Resend {last_detail}")
                return False, last_detail
        except Exception as exc:
            last_detail = f"{type(exc).__name__}"

        if attempt < retries:
            time.sleep(2.0 * (attempt + 1))

    print(f"::warning::Resend delivery failed ({last_detail})")
    return False, last_detail


def _build_admin_alert_html(report: DailyReport, reason: str) -> str:
    stats = report.stats
    return (
        "<div style='font-family:sans-serif;max-width:640px;margin:0 auto;color:#182332;'>"
        f"<h2 style='color:#9A3412;'>astroReport 运行降级告警（{html.escape(report.report_date)}）</h2>"
        f"<p>已拦截向全体订阅者群发半成品日报，原因：<strong>{html.escape(reason)}</strong></p>"
        "<ul>"
        f"<li>收录文献数：{stats.papers}（核心命中：{stats.focus_papers}）</li>"
        f"<li>Phase 1 降级篇数：{stats.fallback_papers}（降级比例：{stats.fallback_ratio:.0%}）</li>"
        f"<li>Phase 2 全局分组降级：{stats.phase2_fallback}</li>"
        f"<li>完整版 Markdown 报告：<a href='{html.escape(report.report_url, quote=True)}'>{html.escape(report.report_url)}</a></li>"
        "</ul>"
        "<p style='color:#526277;font-size:13px;'>请检查 GitHub Actions 日志与 LLM API 额度/连通性。</p>"
        "</div>"
    )


def deliver_fetch_alert(
    *,
    announcement_date: str,
    reason: str,
    email_cfg: EmailConfig,
    resend_api_key: str,
) -> DeliveryOutcome:
    """抓取重试耗尽后，仅向管理员报告公告异常。"""
    if not resend_api_key:
        return DeliveryOutcome(False, "missing_api_key", "RESEND_API_KEY missing")
    if not email_cfg.from_email or not email_cfg.admin_email:
        return DeliveryOutcome(False, "admin_alert_failed", "missing from_email or admin_email")

    repo = os.getenv("GITHUB_REPOSITORY", "")
    run_id = os.getenv("GITHUB_RUN_ID", "")
    logs = "GitHub Actions 日志"
    if repo and run_id:
        url = f"https://github.com/{repo}/actions/runs/{run_id}"
        logs = f'<a href="{html.escape(url, quote=True)}">{logs}</a>'

    ok, detail = send_resend_email(
        api_key=resend_api_key,
        from_email=email_cfg.from_email,
        to_emails=[email_cfg.admin_email],
        idempotency_key=f"astroreport/fetch-alert/{announcement_date}",
        subject=f"[astroReport 告警] {announcement_date} arXiv 日报未群发",
        html_body=(
            f"<h2>{html.escape(announcement_date)} 的 arXiv 日报未群发</h2>"
            "<p>截至最后一次定时检查，仍未取得可投递的新论文。可能是公告更新延迟，也可能是当日没有新论文。</p>"
            f"<p>{html.escape(reason)}</p>"
            f"<p>请查看{logs}，核对 arXiv 公告日期和论文数量。"
            "确认公告更新后，可先用 fetch_only 模式复查。</p>"
        ),
    )
    return DeliveryOutcome(
        sent=ok,
        status="admin_alert_sent" if ok else "admin_alert_failed",
        detail=detail,
    )


def deliver_daily_email(
    *,
    report: DailyReport,
    html_body: str,
    email_cfg: EmailConfig,
    resend_api_key: str,
    scheduled: bool = False,
) -> DeliveryOutcome:
    """执行投递安全闸门：0 篇静默、大面积降级仅告警管理员、正常时群发订阅者。"""
    if report.stats.papers == 0 and email_cfg.skip_empty:
        print("      发信闸门: 当日 0 篇新文献，已跳过群发邮件")
        return DeliveryOutcome(sent=False, status="skipped_empty", detail="0 papers")

    if not resend_api_key:
        print("      发信闸门: RESEND_API_KEY 未设置，跳过发信")
        return DeliveryOutcome(sent=False, status="missing_api_key", detail="RESEND_API_KEY missing")

    # 判断是否触发大面积降级闸门
    degraded_reasons: list[str] = []
    if report.stats.fallback_ratio > email_cfg.max_fallback_ratio:
        degraded_reasons.append(
            f"逐篇摘要降级比例过高 ({report.stats.fallback_papers}/{report.stats.papers})"
        )
    if report.stats.phase2_fallback and report.stats.papers > 0:
        degraded_reasons.append("Phase 2 全局总结与主题分组生成失败")

    if degraded_reasons:
        reason_text = "；".join(degraded_reasons)
        print(f"::warning::astroReport 触发降级闸门，停止群发并通知管理员：{reason_text}")
        if not email_cfg.admin_email:
            return DeliveryOutcome(sent=False, status="blocked_degraded", detail=reason_text)
        ok, detail = send_resend_email(
            api_key=resend_api_key,
            from_email=email_cfg.from_email,
            to_emails=[email_cfg.admin_email],
            idempotency_key=f"astroreport/summary-alert/{report.report_date}" if scheduled else "",
            subject=f"[astroReport 告警] {report.report_date} 摘要降级未群发",
            html_body=_build_admin_alert_html(report, reason_text),
        )
        return DeliveryOutcome(
            sent=ok,
            status="admin_alert_sent" if ok else "admin_alert_failed",
            detail=detail,
        )

    if not email_cfg.recipients:
        print("      发信闸门: 收件人列表为空，跳过发信")
        return DeliveryOutcome(sent=False, status="no_recipients", detail="empty recipients")

    subject = (
        f"[astroReport] {report.report_date} · "
        f"核心 {report.stats.focus_papers} 篇 / 共 {report.stats.papers} 篇"
    )
    ok, detail = send_resend_email(
        api_key=resend_api_key,
        from_email=email_cfg.from_email,
        to_emails=email_cfg.recipients,
        idempotency_key=f"astroreport/daily/{report.report_date}" if scheduled else "",
        subject=subject,
        html_body=html_body,
    )
    print(f"      邮件发送{'成功' if ok else '失败'} (收件人数={len(email_cfg.recipients)}, {detail})")
    return DeliveryOutcome(sent=ok, status="sent" if ok else "failed", detail=detail)


def _run_manual_test(recipient_override: str) -> int:
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    cfg = load_config()
    to_emails = [recipient_override.strip()] if recipient_override.strip() else list(cfg.email.recipients)

    if not api_key:
        raise SystemExit("missing required configuration: RESEND_API_KEY")
    if not cfg.email.from_email:
        raise SystemExit("missing required configuration: email.from_email")
    if not to_emails:
        raise SystemExit("recipient list is empty (configure REPORT_RECIPIENTS or mail_list)")

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    test_html = (
        "<div style='font-family:sans-serif;max-width:560px;margin:0 auto;color:#182332;'>"
        "<h2 style='color:#0B1F3A;'>astroReport 邮件连通性测试</h2>"
        f"<p>触发时间：{now}</p>"
        "<p>如果你收到这封邮件，说明 Resend 凭据、发件域名和收件配置可用。</p>"
        "</div>"
    )
    ok, detail = send_resend_email(
        api_key=api_key,
        from_email=cfg.email.from_email,
        to_emails=to_emails,
        subject=f"[astroReport] Manual Email Test - {now}",
        html_body=test_html,
    )
    print(f"resend_result={detail} recipients_count={len(to_emails)}")
    if not ok:
        raise SystemExit("manual email test failed")
    print("manual email test sent")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="astroReport Resend delivery CLI")
    parser.add_argument("--test", action="store_true", help="Send a manual connectivity test email")
    parser.add_argument("--recipient", default="", help="Override recipient email for --test")
    args = parser.parse_args(argv)
    if args.test:
        return _run_manual_test(args.recipient or os.getenv("TEST_RECIPIENT_EMAIL", ""))
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
