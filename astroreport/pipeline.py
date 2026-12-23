from __future__ import annotations

import datetime as dt
import os

from astroreport.arxiv_client import ARXIV_TZ, fetch_announcement_papers
from astroreport.config import DEFAULT_CONFIG_PATH, load_config, load_focus_area_text
from astroreport.delivery import deliver_daily_email, deliver_fetch_alert
from astroreport.llm_client import summarize_papers
from astroreport.models import (
    FOCUS_AREAS,
    FOCUS_AREA_SET,
    DailyReport,
    HighlightItem,
    Paper,
    PaperSummary,
    RunStats,
    TopicGroup,
)
from astroreport.renderers.email_html import render_digest_html
from astroreport.renderers.markdown import render_digest_markdown, render_full_markdown
from astroreport.storage import (
    DEFAULT_INDEX_PATH,
    DEFAULT_SEEN_PATH,
    DEFAULT_SNAPSHOT_PATH,
    DEFAULT_STATUS_PATH,
    filter_duplicate_papers,
    has_sent_report,
    load_index,
    load_seen_papers,
    save_daily_snapshot,
    save_index,
    save_json,
    save_seen_papers,
    save_text,
    update_seen_papers,
    upsert_index_entry,
)

_RELEVANCE_RANK = {"high": 0, "medium": 1, "low": 2}


def normalize_and_order_groups(
    groups: list[TopicGroup],
    papers: list[Paper],
    summaries: dict[str, PaperSummary],
) -> tuple[list[TopicGroup], list[Paper]]:
    """校验分组覆盖率、去重、按核心优先级排序组与组内论文，并同步重排论文列表。"""
    if not papers:
        return [], []

    paper_order = {p.id: idx for idx, p in enumerate(papers)}
    valid_ids = set(paper_order.keys())
    seen: set[str] = set()
    merged: dict[str, TopicGroup] = {}

    for group in groups:
        label = group.label.strip()
        if not label:
            continue
        unique_ids: list[str] = []
        for pid in group.paper_ids:
            if pid in valid_ids and pid not in seen:
                unique_ids.append(pid)
                seen.add(pid)
        if not unique_ids:
            continue

        is_focus = group.is_focus or label in FOCUS_AREA_SET
        if label in merged:
            merged[label].paper_ids.extend(unique_ids)
            if not merged[label].intro and group.intro:
                merged[label].intro = group.intro
            merged[label].is_focus = merged[label].is_focus or is_focus
        else:
            merged[label] = TopicGroup(
                label=label,
                intro=group.intro,
                is_focus=is_focus,
                paper_ids=unique_ids,
            )

    missing = [p.id for p in papers if p.id not in seen]
    if missing:
        if "其他天文" in merged:
            merged["其他天文"].paper_ids.extend(missing)
        else:
            merged["其他天文"] = TopicGroup(
                label="其他天文",
                intro="",
                is_focus=False,
                paper_ids=missing,
            )

    # 组内按 relevance（high→medium→low）与原公告顺序排序
    for group in merged.values():
        group.paper_ids.sort(
            key=lambda pid: (
                _RELEVANCE_RANK.get(
                    summaries[pid].relevance if pid in summaries else "low", 2
                ),
                paper_order.get(pid, 0),
            )
        )

    # 组间排序：核心方向严格按 focus_area 优先级置顶，再排其他核心组、外围大组，最后“其他天文”
    focus_priority = {name: i for i, name in enumerate(FOCUS_AREAS)}

    def _group_sort_key(group: TopicGroup) -> tuple[int, int, int, str]:
        if group.label in focus_priority:
            return (0, focus_priority[group.label], -len(group.paper_ids), group.label)
        if group.is_focus:
            return (1, 0, -len(group.paper_ids), group.label)
        if group.label == "其他天文":
            return (3, 0, 0, group.label)
        return (2, 0, -len(group.paper_ids), group.label)

    ordered_groups = sorted(merged.values(), key=_group_sort_key)

    paper_map = {p.id: p for p in papers}
    ordered_papers: list[Paper] = []
    added: set[str] = set()
    for group in ordered_groups:
        for pid in group.paper_ids:
            if pid in paper_map and pid not in added:
                ordered_papers.append(paper_map[pid])
                added.add(pid)

    return ordered_groups, ordered_papers


def finalize_highlights(
    highlights: list[HighlightItem],
    papers: list[Paper],
    summaries: dict[str, PaperSummary],
    *,
    phase2_fallback: bool = False,
    limit: int = 3,
) -> list[HighlightItem]:
    """确保精选条目均有效且去重；若 Phase 2 正常但未返回精选，自动挑选最高相关度论文。"""
    valid_ids = {p.id for p in papers}
    clean: list[HighlightItem] = []
    seen: set[str] = set()
    for item in highlights:
        if item.paper_id in valid_ids and item.paper_id not in seen:
            seen.add(item.paper_id)
            clean.append(item)
            if len(clean) >= limit:
                return clean

    if not clean and not phase2_fallback:
        focus_candidates = [
            p for p in papers
            if p.id in summaries and not summaries[p.id].is_fallback and summaries[p.id].is_focus
        ]
        focus_candidates.sort(
            key=lambda p: _RELEVANCE_RANK.get(summaries[p.id].relevance, 2)
        )
        for paper in focus_candidates[:limit]:
            clean.append(HighlightItem(paper_id=paper.id, why_it_matters=""))

    return clean[:limit]


def run_daily_pipeline(
    *,
    fetch_only: bool = False,
    scheduled: str | None = None,
    config_path: str = DEFAULT_CONFIG_PATH,
    index_path: str = DEFAULT_INDEX_PATH,
    seen_path: str = DEFAULT_SEEN_PATH,
    snapshot_path: str = DEFAULT_SNAPSHOT_PATH,
    status_path: str = DEFAULT_STATUS_PATH,
    now_utc: dt.datetime | None = None,
) -> int:
    current_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    # 与公告源使用同一天，避免午夜后延迟执行的任务占用次日投递记录。
    report_date = current_utc.astimezone(ARXIV_TZ).date().isoformat()
    print(f"[1/7] 初始化  报告日期={report_date}")
    if scheduled and not fetch_only and has_sent_report(status_path, report_date):
        print("      本公告日已群发，跳过定时重试")
        return 0

    cfg = load_config(config_path)
    print(
        f"      配置已加载: {config_path}  categories={cfg.arxiv.categories}  "
        f"include_replace={cfg.arxiv.include_replace}"
    )

    def defer_or_alert(reason: str) -> int:
        # 由独立的 cron 触发重试，等待期间不占用 runner，也不发布空报告。
        if scheduled != "final":
            print(f"::warning::{reason}，等待下次定时检查")
            return 0
        outcome = deliver_fetch_alert(
            announcement_date=report_date,
            reason=reason,
            email_cfg=cfg.email,
            resend_api_key=os.getenv("RESEND_API_KEY", "").strip(),
        )
        print(f"::error::{reason}，本日定时检查结束，管理员告警状态={outcome.status}")
        return 1

    print(f"[2/7] 拉取 arXiv 官方公告  categories={cfg.arxiv.categories}")
    try:
        fetch_result = fetch_announcement_papers(
            categories=cfg.arxiv.categories,
            now=current_utc,
            include_replace=cfg.arxiv.include_replace,
            enrich_metadata=cfg.arxiv.enrich_metadata,
        )
    except RuntimeError as err:
        if fetch_only or not scheduled:
            raise
        return defer_or_alert(str(err))
    print(
        f"      来源={fetch_result.source}，原始公告 {fetch_result.raw_count} 篇，过滤 replace {fetch_result.filtered_replace_count} 篇，"
        f"进入去重 {len(fetch_result.papers)} 篇"
    )

    print(f"[3/7] 独立账本去重  lookback_days={cfg.report.dedup_lookback_days}")
    seen_map = load_seen_papers(seen_path, seed_index_path=index_path)
    papers, removed_duplicates = filter_duplicate_papers(
        fetch_result.papers,
        seen_map,
        report_date=report_date,
        lookback_days=cfg.report.dedup_lookback_days,
    )
    print(f"      去除重复 {removed_duplicates} 篇，剩余 {len(papers)} 篇")

    if fetch_only:
        with_comments = sum(1 for p in papers if p.comments)
        with_affil = sum(1 for p in papers if p.first_author_affiliation)
        print(
            f"      抓取检查结束（含 comments={with_comments}/{len(papers)}, "
            f"affiliation={with_affil}/{len(papers)}）：未调用模型、未写日报、未发邮件"
        )
        return 0

    if scheduled and not papers:
        return defer_or_alert(
            f"{report_date} 没有可投递的新论文（来源 {fetch_result.source}，"
            f"原始 {fetch_result.raw_count}，修订 {fetch_result.filtered_replace_count}，"
            f"重复 {removed_duplicates}）"
        )

    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    resend_api_key = os.getenv("RESEND_API_KEY", "").strip()
    print(f"      凭据状态: LLM={'已配置' if openai_key or deepseek_key else '缺失'}, Resend={'已配置' if resend_api_key else '缺失'}")

    repository = os.getenv("GITHUB_REPOSITORY", "").strip()
    base_blob = f"https://github.com/{repository}/blob/main" if repository else "https://github.com"
    report_rel = f"reports/{report_date}.md"
    digest_rel = f"reports/{report_date}.digest.md"
    report_url = f"{base_blob}/{report_rel}"

    focus_text = load_focus_area_text()
    print(
        f"[4/7] 调用 LLM 摘要  model={cfg.openai.model}  papers={len(papers)}  "
        f"batch_size={cfg.openai.batch_size}  workers={cfg.openai.max_workers}"
    )
    summary_result = summarize_papers(
        papers=papers,
        model=cfg.openai.model,
        api_key=openai_key,
        deepseek_key=deepseek_key,
        api_base=cfg.openai.api_base,
        focus_text=focus_text,
        batch_size=cfg.openai.batch_size,
        max_workers=cfg.openai.max_workers,
    )

    groups, ordered_papers = normalize_and_order_groups(
        summary_result.groups,
        papers,
        summary_result.summaries,
    )
    highlights = finalize_highlights(
        summary_result.highlights,
        ordered_papers,
        summary_result.summaries,
        phase2_fallback=summary_result.phase2_fallback,
    )

    focus_count = sum(
        1 for p in ordered_papers
        if p.id in summary_result.summaries and summary_result.summaries[p.id].is_focus
    )
    stats = RunStats(
        report_date=report_date,
        fetched_papers=fetch_result.raw_count,
        filtered_replace=fetch_result.filtered_replace_count,
        removed_duplicates=removed_duplicates,
        dedup_lookback_days=cfg.report.dedup_lookback_days,
        papers=len(ordered_papers),
        focus_papers=focus_count,
        fallback_papers=len(summary_result.fallback_ids),
        phase2_fallback=summary_result.phase2_fallback,
        generated_at=current_utc.isoformat(),
    )

    report = DailyReport(
        report_date=report_date,
        report_url=report_url,
        global_summary=summary_result.global_summary,
        papers=ordered_papers,
        summaries=summary_result.summaries,
        groups=groups,
        highlights=highlights,
        stats=stats,
        generated_at=current_utc.isoformat(),
    )

    print("[5/7] 渲染 Markdown 报告与结构化快照")
    full_md = render_full_markdown(report)
    digest_md = render_digest_markdown(report)
    save_text(report_rel, full_md)
    save_text(digest_rel, digest_md)
    save_daily_snapshot(snapshot_path, report)
    print(f"      已保存  {report_rel}, {digest_rel}, {snapshot_path}")

    expire_at = current_utc + dt.timedelta(days=cfg.report.retention_days)
    index = load_index(index_path)
    report_entry = {
        "date": report_date,
        "title": f"astroReport 日报 {report_date}",
        "guid": f"astroreport-{report_date}",
        "created_at": current_utc.isoformat(),
        "expire_at": expire_at.isoformat(),
        "report_path": report_rel,
        "digest_path": digest_rel,
        "report_url": report_url,
        "digest_summary": report.global_summary,
        "paper_links": [p.link for p in ordered_papers if p.link],
    }
    upsert_index_entry(index, report_entry)
    save_index(index_path, index)

    print(f"[6/7] 渲染邮件并执行投递闸门  收件人数={len(cfg.email.recipients)}")
    email_html = render_digest_html(report, admin_email=cfg.email.admin_email)
    email_size_kb = len(email_html.encode("utf-8")) / 1024
    print(f"      邮件 HTML 体积={email_size_kb:.1f} KB")

    delivery_outcome = deliver_daily_email(
        report=report,
        html_body=email_html,
        email_cfg=cfg.email,
        resend_api_key=resend_api_key,
        scheduled=bool(scheduled),
    )
    report.stats.email_sent = delivery_outcome.sent
    report.stats.email_status = delivery_outcome.status
    if delivery_outcome.status == "sent":
        updated_seen = update_seen_papers(
            seen_map,
            ordered_papers,
            report_date=report_date,
            ledger_retention_days=cfg.report.seen_ledger_days,
        )
        save_seen_papers(seen_path, updated_seen)
    save_daily_snapshot(snapshot_path, report)
    save_json(status_path, report.stats.to_dict())

    print("[7/7] 完成")
    print(f"      report_date={report_date}")
    print(f"      fetched_papers={stats.fetched_papers} (filtered_replace={stats.filtered_replace})")
    print(f"      removed_duplicates={stats.removed_duplicates}")
    print(f"      papers={stats.papers} (focus={stats.focus_papers}, fallback={stats.fallback_papers})")
    print(f"      email_sent={stats.email_sent} ({stats.email_status})")
    if scheduled and stats.email_status != "sent":
        if scheduled == "final":
            print(f"::error::{report_date} 日报最终未群发，投递状态={stats.email_status}")
            return 1
        print(f"::warning::{report_date} 尚未群发，等待下次定时检查")
    return 0
