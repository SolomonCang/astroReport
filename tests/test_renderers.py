import unittest

from astroreport.models import DailyReport, HighlightItem, Paper, PaperSummary, RunStats, TopicGroup
from astroreport.renderers.email_html import MAX_EMAIL_BYTES, render_digest_html
from astroreport.renderers.markdown import render_digest_markdown, render_full_markdown


def _sample_report(num_focus: int = 1, num_peripheral: int = 1) -> DailyReport:
    papers: list[Paper] = []
    summaries: dict[str, PaperSummary] = {}
    focus_ids: list[str] = []
    periph_ids: list[str] = []

    for i in range(1, num_focus + 1):
        pid = f"2612.{10000 + i}"
        papers.append(
            Paper(
                id=pid,
                title=rf"Magnetic Field of $\alpha$-Enhanced Star #{i}",
                summary="Abstract text.",
                authors=["E. Distefano", "A. C. Lanzafame", "C. Third", "D. Fourth", "E. Fifth"],
                first_author_affiliation="INAF Catania",
                comments="12 pages, 4 figures; accepted by A&A <updated>" if i == 1 else "",
                announce_type="new",
                primary_category="astro-ph.SR",
                categories=["astro-ph.SR"],
                published="2026-12-03T05:00:00+00:00",
                link=f"https://arxiv.org/abs/{pid}",
                pdf_link=f"https://arxiv.org/pdf/{pid}.pdf",
            )
        )
        summaries[pid] = PaperSummary(
            id=pid,
            summary=f"利用 SPIRou 偏振光谱测得样本 #{i} 表面偶极磁场强度约 320 G，并量化与自转周期关联。",
            keywords=["恒星磁场", "ZDI"],
            focus_area="恒星磁场",
            relevance="high",
            facilities=["SPIRou"],
        )
        focus_ids.append(pid)

    for j in range(1, num_peripheral + 1):
        pid = f"2612.{20000 + j}"
        papers.append(
            Paper(
                id=pid,
                title=f"High-Redshift Galaxy Evolution at $1 < z < 5$ Study #{j}",
                summary="Galaxy abstract.",
                authors=["K. Ito", "F. Valentino"],
                comments="10 pages, ApJ" if j % 3 == 0 else "",
                announce_type="new",
                primary_category="astro-ph.GA",
                categories=["astro-ph.GA"],
                published="2026-12-03T05:00:00+00:00",
                link=f"https://arxiv.org/abs/{pid}",
                pdf_link=f"https://arxiv.org/pdf/{pid}.pdf",
            )
        )
        summaries[pid] = PaperSummary(
            id=pid,
            summary=f"基于 JWST 数据分析样本 #{j} 的高红移星系尺寸-质量演化关系。",
            keywords=["高红移星系"],
            focus_area="none",
            relevance="low",
            facilities=["JWST"],
        )
        periph_ids.append(pid)

    groups = []
    if focus_ids:
        groups.append(TopicGroup(label="恒星磁场", intro="磁场测量与拓扑结构", is_focus=True, paper_ids=focus_ids))
    if periph_ids:
        groups.append(TopicGroup(label="星系演化", intro="高红移星系性质", is_focus=False, paper_ids=periph_ids))

    highlights = (
        [HighlightItem(paper_id=focus_ids[0], why_it_matters="首次给出高信噪比偶极磁场重构")]
        if focus_ids
        else []
    )

    return DailyReport(
        report_date="2026-12-03",
        report_url="https://github.com/SolomonCang/astroReport/blob/main/reports/2026-12-03.md",
        global_summary="第一段概览：今日恒星磁场方向表现突出。\n\n第二段：详见 [arXiv](https://arxiv.org) 与 <script>alert(1)</script>。",
        papers=papers,
        summaries=summaries,
        groups=groups,
        highlights=highlights,
        stats=RunStats(
            report_date="2026-12-03",
            fetched_papers=len(papers) + 5,
            filtered_replace=5,
            papers=len(papers),
            focus_papers=len(focus_ids),
        ),
    )


class RendererTests(unittest.TestCase):
    def test_html_no_double_escaping_and_xss_safe(self):
        report = _sample_report(num_focus=2, num_peripheral=1)
        html = render_digest_html(report)

        # 全局总结绝不出现被二次转义的 &lt;br/&gt; 或 &lt;p&gt;
        self.assertNotIn("&lt;br", html)
        self.assertNotIn("&lt;p", html)
        self.assertIn("https://arxiv.org", html)
        # XSS 必须被转义
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<updated>", html)
        self.assertIn("accepted by A&amp;A &lt;updated&gt;", html)
        # 缺失 comments 回退文本
        self.assertIn("Comments（作者备注）: 未提供或未获取", html)
        # 标题 LaTeX 转为可读 Unicode
        self.assertIn("α-Enhanced Star #1", html)
        self.assertIn("1 &lt; z &lt; 5", html)
        # 精选卡片带推荐理由且标题可点击
        self.assertIn("首次给出高信噪比偶极磁场重构", html)
        self.assertIn('<a href="https://arxiv.org/abs/2612.10001"', html)
        # 含暗黑模式与 preheader
        self.assertIn("prefers-color-scheme:dark", html)
        self.assertIn("display:none;max-height:0", html)

    def test_degraded_empty_groups_still_renders_papers_in_email(self):
        report = _sample_report(num_focus=1, num_peripheral=2)
        report.groups = []
        report.highlights = []
        report.stats.phase2_fallback = True
        html = render_digest_html(report)
        self.assertIn("降级紧凑展示", html)
        self.assertIn("2612.10001", html)
        self.assertIn("2612.20001", html)
        self.assertIn("2612.20002", html)

    def test_large_121_paper_email_stays_under_gmail_clipping_budget(self):
        report = _sample_report(num_focus=18, num_peripheral=103)
        self.assertEqual(len(report.papers), 121)
        html = render_digest_html(report)
        size_bytes = len(html.encode("utf-8"))
        self.assertLessEqual(size_bytes, MAX_EMAIL_BYTES)
        # 核心 18 篇必须全量保留，不被截断
        self.assertIn("2612.10001", html)
        self.assertIn("2612.10018", html)

    def test_markdown_full_and_digest_include_comments_and_differentiate(self):
        report = _sample_report(num_focus=2, num_peripheral=2)
        full_md = render_full_markdown(report)
        digest_md = render_digest_markdown(report)

        self.assertIn("> [!IMPORTANT]", full_md)
        self.assertIn("| 主题分类 | 优先级 | 篇数 | 概述 |", full_md)
        self.assertIn("12 pages, 4 figures; accepted by A&A <updated>", full_md)
        self.assertIn("- **Comments**: 未提供或未获取", full_md)
        self.assertIn("Comments（作者备注）: 12 pages, 4 figures; accepted by A&A <updated>", digest_md)
        self.assertIn("Comments（作者备注）: 未提供或未获取", digest_md)
        # 精简版外围条目为单行速览，整体显著短于完整版
        self.assertLess(len(digest_md), len(full_md))


if __name__ == "__main__":
    unittest.main()
