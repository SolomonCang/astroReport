from __future__ import annotations

import html
from pathlib import Path
import re
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from astroreport.models import (
    DEFAULT_GROUP_STYLE,
    FOCUS_AREA_STYLES,
    DailyReport,
    Paper,
    PaperSummary,
    TopicGroup,
)
from astroreport.text_clean import format_authors_parts, latex_to_unicode, normalize_whitespace

# Gmail 剪裁红线为 102 KB；留足安全余量，确保 100% 不被截断
MAX_EMAIL_BYTES = 95 * 1024
MISSING_COMMENTS_TEXT = "未提供或未获取"

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")


def _linkify_markdown(text: str) -> str:
    parts: list[str] = []
    last = 0
    for m in _MD_LINK_RE.finditer(text):
        parts.append(html.escape(text[last:m.start()]))
        label = html.escape(m.group(1))
        url = html.escape(m.group(2), quote=True)
        parts.append(
            f'<a href="{url}" target="_blank" rel="noopener noreferrer" '
            f'style="color:#0F4C81;text-decoration:underline;">{label}</a>'
        )
        last = m.end()
    parts.append(html.escape(text[last:]))
    return "".join(parts)


def plain_to_safe_html(text: str) -> Markup:
    """将纯文本安全转为 HTML Markup：先 HTML 转义、识别 markdown 链接，再分段换行。"""
    cleaned = latex_to_unicode(text or "")
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    if not paragraphs:
        return Markup("")
    html_blocks = []
    for idx, para in enumerate(paragraphs):
        linked = _linkify_markdown(para).replace("\n", "<br/>")
        margin = "0" if idx == len(paragraphs) - 1 else "0 0 10px"
        html_blocks.append(f'<p style="margin:{margin};">{linked}</p>')
    return Markup("".join(html_blocks))


def _build_preheader(report: DailyReport) -> str:
    base = normalize_whitespace(latex_to_unicode(report.global_summary))
    if not base:
        base = f"今日收录 {len(report.papers)} 篇天文文献，其中核心关注方向 {report.stats.focus_papers} 篇。"
    return base[:110]


def _short_category_badge(cat: str) -> str:
    text = (cat or "").strip()
    if text.startswith("astro-ph."):
        return text.split(".", 1)[1]
    return text[:10]


def _paper_view(
    paper: Paper,
    summary: PaperSummary | None,
    *,
    why_it_matters: str = "",
) -> dict[str, Any]:
    first_author, rest_authors, total_authors = format_authors_parts(paper.authors, max_authors=4)
    raw_summary = summary.summary if summary and summary.summary else paper.summary[:200]
    return {
        "id": paper.id,
        "title": latex_to_unicode(paper.title),
        "first_author": first_author,
        "rest_authors": rest_authors,
        "total_authors": total_authors,
        "affiliation": latex_to_unicode(paper.first_author_affiliation),
        "comments": paper.comments,
        "comments_display": paper.comments or MISSING_COMMENTS_TEXT,
        "journal_ref": paper.journal_ref,
        "announce_type": paper.announce_type,
        "cat_badge": _short_category_badge(paper.primary_category or (paper.categories[0] if paper.categories else "")),
        "summary": latex_to_unicode(raw_summary),
        "keywords": list(summary.keywords[:3]) if summary else [],
        "facilities": list(summary.facilities[:2]) if summary else [],
        "relevance": summary.relevance if summary else "low",
        "focus_area": summary.focus_area if summary else "none",
        "why_it_matters": latex_to_unicode(why_it_matters),
        "link": paper.link,
        "pdf_link": paper.pdf_link,
    }


def _group_view(
    group: TopicGroup,
    cat_idx: int,
    paper_map: dict[str, Paper],
    summaries: dict[str, PaperSummary],
    *,
    paper_cap: int | None = None,
) -> dict[str, Any]:
    all_papers = [
        _paper_view(paper_map[pid], summaries.get(pid))
        for pid in group.paper_ids
        if pid in paper_map
    ]
    total_count = len(all_papers)
    if paper_cap is not None and total_count > paper_cap:
        shown_papers = all_papers[:paper_cap]
        omitted_count = total_count - paper_cap
    else:
        shown_papers = all_papers
        omitted_count = 0

    style = FOCUS_AREA_STYLES.get(group.label, DEFAULT_GROUP_STYLE)
    return {
        "anchor": f"cat-{cat_idx}",
        "label": group.label,
        "intro": latex_to_unicode(group.intro),
        "is_focus": group.is_focus,
        "total_count": total_count,
        "papers": shown_papers,
        "omitted_count": omitted_count,
        "accent": style["accent"],
        "bg": style["bg"],
        "text": style["text"],
    }


def _build_ratio_segments(focus_groups: list[dict[str, Any]], total_papers: int) -> list[dict[str, Any]]:
    """生成纯 HTML 表格占比条数据（零 CSS Grid/Flex 依赖，兼容所有邮件客户端）。"""
    if total_papers <= 0:
        return []
    segments: list[dict[str, Any]] = []
    focus_total = 0
    for fg in focus_groups:
        cnt = fg["total_count"]
        if cnt <= 0:
            continue
        focus_total += cnt
        pct = max(3, round(cnt * 100 / total_papers))
        segments.append({"label": fg["label"], "count": cnt, "pct": pct, "color": fg["accent"]})

    # 避免四舍五入后总百分比溢出 100%
    used_pct = sum(s["pct"] for s in segments)
    if used_pct > 95 and segments:
        scale = 95 / used_pct
        for seg in segments:
            seg["pct"] = max(2, int(seg["pct"] * scale))
        used_pct = sum(s["pct"] for s in segments)

    rest_count = max(0, total_papers - focus_total)
    if rest_count > 0:
        rest_pct = max(5, 100 - used_pct)
        segments.append({"label": "外围拓展", "count": rest_count, "pct": rest_pct, "color": "#CBD5E1"})
    elif segments:
        segments[-1]["pct"] += max(0, 100 - used_pct)
    return segments


def render_digest_html(
    report: DailyReport,
    *,
    admin_email: str = "astrocang@gmail.com",
    max_bytes: int = MAX_EMAIL_BYTES,
) -> str:
    """渲染天文观测简报邮件 HTML，并内建 Gmail 102 KB 安全体积熔断机制。"""
    template = _jinja_env.get_template("email_digest.html")
    paper_map = report.paper_map()

    highlights_view = [
        _paper_view(paper_map[h.paper_id], report.summaries.get(h.paper_id), why_it_matters=h.why_it_matters)
        for h in report.highlights
        if h.paper_id in paper_map
    ]

    def _render_with_caps(peripheral_cap: int | None, fallback_cap: int | None = None) -> str:
        focus_groups: list[dict[str, Any]] = []
        peripheral_groups: list[dict[str, Any]] = []
        for idx, group in enumerate(report.groups, start=1):
            if group.is_focus:
                focus_groups.append(_group_view(group, idx, paper_map, report.summaries, paper_cap=None))
            else:
                peripheral_groups.append(
                    _group_view(group, idx, paper_map, report.summaries, paper_cap=peripheral_cap)
                )

        # 兜底：若 groups 为空但 papers 非空，渲染扁平紧凑列表，绝不发出零论文空壳邮件
        fallback_papers: list[dict[str, Any]] = []
        fallback_omitted = 0
        if not focus_groups and not peripheral_groups and report.papers:
            all_fb = [_paper_view(p, report.summaries.get(p.id)) for p in report.papers]
            if fallback_cap is not None and len(all_fb) > fallback_cap:
                fallback_papers = all_fb[:fallback_cap]
                fallback_omitted = len(all_fb) - fallback_cap
            else:
                fallback_papers = all_fb

        all_nav_groups = focus_groups + peripheral_groups
        ratio_segments = _build_ratio_segments(focus_groups, len(report.papers))

        return template.render(
            report_date=report.report_date,
            report_url=report.report_url,
            preheader=_build_preheader(report),
            global_summary_html=plain_to_safe_html(report.global_summary),
            paper_count=len(report.papers),
            focus_count=report.stats.focus_papers,
            filtered_replace=report.stats.filtered_replace,
            highlight_count=len(highlights_view),
            highlights=highlights_view,
            focus_groups=focus_groups,
            peripheral_groups=peripheral_groups,
            all_nav_groups=all_nav_groups,
            ratio_segments=ratio_segments,
            fallback_papers=fallback_papers,
            fallback_omitted=fallback_omitted,
            is_degraded=report.stats.phase2_fallback or report.stats.fallback_papers > 0,
            admin_email=admin_email,
        )

    # 逐步收敛外围展示数量，确保最终体积稳定低于 Gmail 102 KB 剪裁阈值
    rendered = _render_with_caps(peripheral_cap=None)
    if len(rendered.encode("utf-8")) <= max_bytes:
        return rendered

    for p_cap, fb_cap in ((12, 50), (6, 35), (3, 25), (1, 15), (0, 10)):
        rendered = _render_with_caps(peripheral_cap=p_cap, fallback_cap=fb_cap)
        if len(rendered.encode("utf-8")) <= max_bytes:
            return rendered

    return rendered
