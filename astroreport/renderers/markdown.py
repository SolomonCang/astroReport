from __future__ import annotations

import datetime as dt

from astroreport.models import DailyReport, Paper, PaperSummary
from astroreport.text_clean import format_authors_string

MISSING_COMMENTS_TEXT = "未提供或未获取"


def _format_date_short(iso_text: str) -> str:
    text = (iso_text or "").strip()
    return text[:10] if len(text) >= 10 else text


def _render_paper_full(idx: int, paper: Paper, summary: PaperSummary | None) -> list[str]:
    authors = format_authors_string(paper.authors, max_authors=5)
    meta_parts = []
    if paper.primary_category:
        meta_parts.append(f"`{paper.primary_category}`")
    if paper.announce_type:
        meta_parts.append(f"`{paper.announce_type}`")
    date_short = _format_date_short(paper.published)
    if date_short:
        meta_parts.append(f"Date: {date_short}")
    if paper.link:
        meta_parts.append(f"[arXiv]({paper.link})")
    if paper.pdf_link:
        meta_parts.append(f"[PDF]({paper.pdf_link})")

    author_line = f"- **Authors**: {authors}"
    if paper.first_author_affiliation:
        author_line += f" | **Affiliation**: {paper.first_author_affiliation}"

    comments_text = paper.comments or MISSING_COMMENTS_TEXT
    if paper.journal_ref:
        comments_text = f"{comments_text} | Journal: {paper.journal_ref}"

    lines = [
        f"### {idx}. [{paper.title}]({paper.link})" if paper.link else f"### {idx}. {paper.title}",
        author_line,
        f"- **Meta**: {' · '.join(meta_parts)}" if meta_parts else "- **Meta**: —",
        f"- **Comments**: {comments_text}",
    ]

    if summary:
        tag_parts: list[str] = []
        if summary.facilities:
            tag_parts.append("仪器/方法: " + "、".join(f"`{f}`" for f in summary.facilities))
        if summary.keywords:
            tag_parts.append("关键词: " + "、".join(summary.keywords))
        if tag_parts:
            lines.append("- **Tags**: " + " | ".join(tag_parts))
        lines.append(f"- **Summary**: {summary.summary}")
    else:
        lines.append(f"- **Summary**: {paper.summary[:220]}")

    lines.append("")
    return lines


def render_full_markdown(report: DailyReport) -> str:
    """渲染 GitHub 阅读友好的完整版 Markdown 日报。"""
    paper_map = report.paper_map()
    stats = report.stats
    summary_lines = [line.strip() for line in report.global_summary.splitlines() if line.strip()]
    callout_body = "\n> \n".join(f"> {line}" for line in summary_lines) if summary_lines else "> 今日无更新。"

    lines = [
        f"# astroReport 日报 - {report.report_date}",
        "",
        "> [!IMPORTANT]",
        "> **今日概览**",
        ">",
        callout_body,
        "",
        f"共收录 **{len(report.papers)}** 篇文献"
        f"（核心关注方向命中 **{stats.focus_papers}** 篇"
        + (f"，已过滤旧文修订 **{stats.filtered_replace}** 篇" if stats.filtered_replace else "")
        + "）。",
        "",
    ]

    # 精选亮点
    if report.highlights:
        lines.append("## 今日精选")
        lines.append("")
        for h in report.highlights:
            paper = paper_map.get(h.paper_id)
            if not paper:
                continue
            sitem = report.summaries.get(paper.id)
            authors = format_authors_string(paper.authors, max_authors=3)
            title_md = f"[{paper.title}]({paper.link})" if paper.link else paper.title
            lines.append(f"- **{title_md}** — *{authors}*")
            if h.why_it_matters:
                lines.append(f"  - **推荐理由**: {h.why_it_matters}")
            lines.append(f"  - **Comments**: {paper.comments or MISSING_COMMENTS_TEXT}")
            if sitem and sitem.summary:
                lines.append(f"  - **摘要**: {sitem.summary}")
        lines.append("")

    # 分类统计目录表
    if report.groups:
        lines.extend([
            "## 分类目录",
            "",
            "| 主题分类 | 优先级 | 篇数 | 概述 |",
            "| :--- | :---: | :---: | :--- |",
        ])
        for cat_idx, group in enumerate(report.groups, start=1):
            tier = "核心关注" if group.is_focus else "外围拓展"
            intro = group.intro or "—"
            lines.append(
                f"| [{group.label}](#cat-{cat_idx}) | {tier} | {len(group.paper_ids)} | {intro} |"
            )
        lines.append("")

        running_idx = 0
        for cat_idx, group in enumerate(report.groups, start=1):
            badge = "（核心方向）" if group.is_focus else ""
            lines.append(
                f'## {group.label}{badge} · {len(group.paper_ids)} 篇 <a id="cat-{cat_idx}"></a>'
            )
            if group.intro:
                lines.append(f"_{group.intro}_")
            lines.append("")
            for pid in group.paper_ids:
                paper = paper_map.get(pid)
                if not paper:
                    continue
                running_idx += 1
                lines.extend(_render_paper_full(running_idx, paper, report.summaries.get(pid)))
    else:
        lines.append("## 文献条目")
        lines.append("")
        for idx, paper in enumerate(report.papers, start=1):
            lines.extend(_render_paper_full(idx, paper, report.summaries.get(paper.id)))

    generated = report.generated_at or dt.datetime.now(dt.timezone.utc).isoformat()
    lines.extend([
        "## 元数据",
        f"- Generated At (UTC): {generated}",
        f"- Fetched: {stats.fetched_papers} | Filtered Replace: {stats.filtered_replace} | Dedup Removed: {stats.removed_duplicates}",
        "- Generator: GitHub Actions + astroReport v2",
        "",
    ])
    return "\n".join(lines)


def render_digest_markdown(report: DailyReport) -> str:
    """渲染真正精简的 Markdown 速览版：核心方向详述 + 外围方向单行速览。"""
    paper_map = report.paper_map()
    stats = report.stats
    lines = [
        f"# astroReport 精简版 - {report.report_date}",
        "",
        report.global_summary,
        "",
        f"共收录 **{len(report.papers)}** 篇（核心命中 **{stats.focus_papers}** 篇） · [查看完整版报告]({report.report_url})",
        "",
    ]

    if report.highlights:
        lines.append("## 今日精选")
        lines.append("")
        for h in report.highlights:
            paper = paper_map.get(h.paper_id)
            if not paper:
                continue
            sitem = report.summaries.get(paper.id)
            authors = format_authors_string(paper.authors, max_authors=3)
            title_md = f"[{paper.title}]({paper.link})" if paper.link else paper.title
            lines.append(f"- **{title_md}** ({authors})")
            if h.why_it_matters:
                lines.append(f"  - 推荐理由: {h.why_it_matters}")
            lines.append(f"  - Comments（作者备注）: {paper.comments or MISSING_COMMENTS_TEXT}")
            if sitem and sitem.summary:
                lines.append(f"  - 摘要: {sitem.summary}")
        lines.append("")

    if report.groups:
        pills = [f"[{g.label} {len(g.paper_ids)}](#cat-{i})" for i, g in enumerate(report.groups, start=1)]
        lines.extend(["## 分类速览", "", " · ".join(pills), ""])

        for cat_idx, group in enumerate(report.groups, start=1):
            lines.append(f'## {group.label}（{len(group.paper_ids)} 篇） <a id="cat-{cat_idx}"></a>')
            if group.intro:
                lines.append(f"_{group.intro}_")
            lines.append("")
            for pid in group.paper_ids:
                paper = paper_map.get(pid)
                if not paper:
                    continue
                sitem = report.summaries.get(pid)
                title_md = f"[{paper.title}]({paper.link})" if paper.link else paper.title
                if group.is_focus:
                    authors = format_authors_string(paper.authors, max_authors=4)
                    lines.append(f"- **{title_md}**")
                    meta = f"  - 作者: {authors}"
                    if paper.first_author_affiliation:
                        meta += f" | 单位: {paper.first_author_affiliation}"
                    lines.append(meta)
                    lines.append(f"  - Comments（作者备注）: {paper.comments or MISSING_COMMENTS_TEXT}")
                    if sitem and sitem.facilities:
                        lines.append(f"  - 仪器/方法: {'、'.join(sitem.facilities)}")
                    if sitem and sitem.keywords:
                        lines.append(f"  - 关键词: {'、'.join(sitem.keywords)}")
                    if sitem and sitem.summary:
                        lines.append(f"  - 摘要: {sitem.summary}")
                    if paper.pdf_link:
                        lines.append(f"  - [PDF]({paper.pdf_link})")
                else:
                    summary_txt = sitem.summary if sitem else ""
                    cat_tag = f"`{paper.primary_category}` " if paper.primary_category else ""
                    pdf_part = f" · [PDF]({paper.pdf_link})" if paper.pdf_link else ""
                    comment_part = f" · _{paper.comments}_" if paper.comments else ""
                    lines.append(f"- {cat_tag}**{title_md}** — {summary_txt}{comment_part}{pdf_part}")
            lines.append("")
    else:
        lines.append("## 今日文献")
        lines.append("")
        for paper in report.papers:
            sitem = report.summaries.get(paper.id)
            title_md = f"[{paper.title}]({paper.link})" if paper.link else paper.title
            lines.append(f"- **{title_md}**")
            lines.append(f"  - 作者: {format_authors_string(paper.authors, max_authors=4)}")
            lines.append(f"  - Comments（作者备注）: {paper.comments or MISSING_COMMENTS_TEXT}")
            lines.append(f"  - 摘要: {sitem.summary if sitem else paper.summary[:200]}")
        lines.append("")

    return "\n".join(lines)
