#!/usr/bin/env python3
"""本地预览脚本：优先从 data/latest_report.json 直接渲染，也支持回退解析历史 Markdown 报告。

用法（仓库根目录执行）：
    python scripts/preview_layout.py                      # 优先读取 data/latest_report.json
    python scripts/preview_layout.py --from-report reports/2026-12-03.md
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from astroreport.models import (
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
from astroreport.storage import DEFAULT_SNAPSHOT_PATH, load_daily_snapshot
from astroreport.text_clean import normalize_arxiv_id, parse_rss_authors


def _parse_markdown_report_fallback(path: Path) -> DailyReport:
    """兼容历史旧/新版 Markdown 报告，用于没有 JSON 快照时的本地预览。"""
    text = path.read_text(encoding="utf-8")
    lines = text.replace("\r\n", "\n").split("\n")

    overview_lines: list[str] = []
    in_overview = False
    for line in lines:
        if line.startswith("## 今日概览") or line.startswith("> **今日概览**"):
            in_overview = True
            continue
        if in_overview:
            if line.startswith("##") or line.startswith("共收录"):
                break
            cleaned = line.lstrip("> ").strip()
            if cleaned:
                overview_lines.append(cleaned)
    global_summary = "\n\n".join(overview_lines).strip() or "今日文献概览预览。"

    papers: list[Paper] = []
    summaries: dict[str, PaperSummary] = {}
    groups: list[TopicGroup] = []
    current_group: TopicGroup | None = None

    group_heading_re = re.compile(r"^##\s+(.+?)(?:（(\d+)\s*篇）|·\s*(\d+)\s*篇)")
    paper_heading_re = re.compile(r"^###\s*\d+\.\s+(?:\[(.+?)\]\((https?://[^)]+)\)|(.+))$")

    current_data: dict | None = None

    def _flush_paper() -> None:
        nonlocal current_data
        if not current_data:
            return
        pid = normalize_arxiv_id(current_data.get("link") or current_data.get("id") or "")
        if not pid:
            pid = f"preview-{len(papers) + 1}"
        authors, parsed_affil = parse_rss_authors(current_data.get("authors_raw", ""))
        affil = current_data.get("affiliation") or parsed_affil
        cats = [k for k in current_data.get("keywords", []) if k.startswith(("astro-ph", "gr-qc", "physics"))]
        paper = Paper(
            id=pid,
            title=current_data["title"],
            summary=current_data.get("summary", ""),
            authors=authors,
            first_author_affiliation=affil,
            comments=current_data.get("comments", ""),
            primary_category=cats[0] if cats else "",
            categories=cats,
            published=current_data.get("published", ""),
            link=current_data.get("link") or f"https://arxiv.org/abs/{pid}",
            pdf_link=current_data.get("pdf_link") or f"https://arxiv.org/pdf/{pid}.pdf",
        )
        papers.append(paper)
        is_focus = bool(current_group and current_group.is_focus)
        summaries[pid] = PaperSummary(
            id=pid,
            summary=current_data.get("summary", ""),
            keywords=current_data.get("keywords", [])[:3],
            focus_area=current_group.label if (current_group and current_group.label in FOCUS_AREA_SET) else "none",
            relevance="high" if is_focus else "low",
        )
        if current_group is not None:
            current_group.paper_ids.append(pid)
        current_data = None

    for line in lines:
        gm = group_heading_re.match(line.strip())
        if gm and not line.startswith("## 目录") and not line.startswith("## 分类目录") and not line.startswith("## 元数据"):
            _flush_paper()
            label = re.sub(r"（核心方向）$", "", gm.group(1)).strip()
            is_focus = label in FOCUS_AREA_SET or "磁场" in label or "磁活动" in label or "尘埃" in label or "有机分子" in label
            current_group = TopicGroup(label=label, intro="", is_focus=is_focus, paper_ids=[])
            groups.append(current_group)
            continue

        pm = paper_heading_re.match(line.strip())
        if pm:
            _flush_paper()
            title = (pm.group(1) or pm.group(3) or "Untitled").strip()
            link = (pm.group(2) or "").strip()
            current_data = {
                "title": title,
                "link": link,
                "pdf_link": "",
                "authors_raw": "",
                "affiliation": "",
                "comments": "",
                "published": "",
                "keywords": [],
                "summary": "",
            }
            continue

        if current_data is None:
            if current_group is not None and not current_group.intro and line.strip() and not line.startswith(("#", "-", "|", ">")):
                current_group.intro = line.strip().strip("_")
            continue

        stripped = line.strip()
        if stripped.startswith(("- Authors:", "- **Authors**:")):
            val = stripped.split(":", 1)[1].strip()
            if "| **Affiliation**:" in val:
                auth_part, aff_part = val.split("| **Affiliation**:", 1)
                current_data["authors_raw"] = auth_part.strip()
                current_data["affiliation"] = aff_part.strip()
            else:
                current_data["authors_raw"] = val
        elif stripped.startswith("- Affiliation:"):
            current_data["affiliation"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith(("- Comments:", "- **Comments**:")):
            val = stripped.split(":", 1)[1].strip()
            current_data["comments"] = "" if val == "未提供或未获取" else val
        elif stripped.startswith(("- Published:", "- Date:")):
            current_data["published"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("- arXiv:"):
            current_data["link"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("- PDF:"):
            current_data["pdf_link"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("- Keywords:"):
            kw_text = stripped.split(":", 1)[1].strip()
            current_data["keywords"] = [k.strip() for k in kw_text.split("、") if k.strip() and k.strip() != "无"]
        elif stripped.startswith(("- Summary:", "- **Summary**:")):
            current_data["summary"] = stripped.split(":", 1)[1].strip()

    _flush_paper()

    focus_count = sum(1 for p in papers if summaries[p.id].is_focus)
    highlights = [
        HighlightItem(paper_id=p.id, why_it_matters="本地预览示例推荐理由")
        for p in papers[:3]
    ]
    report_date = path.stem
    return DailyReport(
        report_date=report_date,
        report_url=f"https://github.com/SolomonCang/astroReport/blob/main/reports/{report_date}.md",
        global_summary=global_summary,
        papers=papers,
        summaries=summaries,
        groups=[g for g in groups if g.paper_ids],
        highlights=highlights,
        stats=RunStats(
            report_date=report_date,
            fetched_papers=len(papers),
            papers=len(papers),
            focus_papers=focus_count,
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render local preview of astroReport outputs")
    parser.add_argument("--snapshot", default=DEFAULT_SNAPSHOT_PATH, help="Structured JSON snapshot path")
    parser.add_argument("--from-report", default="", help="Fallback: parse an existing Markdown report")
    parser.add_argument("--out-dir", default="tmp/preview", help="Output directory")
    args = parser.parse_args(argv)

    if args.from_report:
        src = Path(args.from_report)
        if not src.exists():
            print(f"未找到报告文件: {src}")
            return 1
        report = _parse_markdown_report_fallback(src)
    elif Path(args.snapshot).exists():
        report = load_daily_snapshot(args.snapshot)
    else:
        candidates = sorted(
            (p for p in Path("reports").glob("*.md") if not p.name.endswith(".digest.md")),
            reverse=True,
        )
        if not candidates:
            print("未找到 data/latest_report.json 或任何 reports/*.md 文件")
            return 1
        print(f"未找到 {args.snapshot}，回退解析最新报告: {candidates[0]}")
        report = _parse_markdown_report_fallback(candidates[0])

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    full_md = render_full_markdown(report)
    digest_md = render_digest_markdown(report)
    email_html = render_digest_html(report)

    md_path = out_dir / f"{report.report_date}.md"
    digest_path = out_dir / f"{report.report_date}.digest.md"
    html_path = out_dir / f"{report.report_date}.html"
    md_path.write_text(full_md, encoding="utf-8")
    digest_path.write_text(digest_md, encoding="utf-8")
    html_path.write_text(email_html, encoding="utf-8")

    html_kb = len(email_html.encode("utf-8")) / 1024
    print(f"已生成预览文件（papers={len(report.papers)}, email={html_kb:.1f} KB）：")
    print(f"  - {md_path}")
    print(f"  - {digest_path}")
    print(f"  - {html_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
