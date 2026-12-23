"""解析 arXiv /list/<category>/new 当日公告，拒绝旧页和不完整的分页。"""

from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag

from astroreport.models import Paper
from astroreport.text_clean import ARXIV_ID_RE, decode_tex_accents, normalize_arxiv_id, normalize_whitespace


_TYPES = {"New": "new", "Cross": "cross", "Replacement": "replace"}
_SECTION = re.compile(r"(New|Cross|Replacement) submissions \(showing (\d+) of (\d+) entr(?:y|ies)\)")


def _text(node: Tag, selector: str) -> str:
    item = node.select_one(selector)
    return normalize_whitespace(item.get_text()) if item else ""


def _parse_paper(term: Tag, details: Tag, category: str, kind: str, published: str) -> Paper:
    link = term.select_one('a[title="Abstract"][href^="/abs/"]')
    pid = normalize_arxiv_id(link["href"]) if link else ""
    title = _text(details, ".list-title").removeprefix("Title:").strip()
    summary = _text(details, "p.mathjax")
    categories = re.findall(r"\(([a-z][a-zA-Z.-]*)\)", _text(details, ".list-subjects"))
    authors = [decode_tex_accents(a.get_text(strip=True)) for a in details.select(".list-authors a")]
    if not ARXIV_ID_RE.fullmatch(pid) or not title or not summary or not authors:
        raise ValueError(f"incomplete article in {category} listing")
    matching = [c for c in categories if c == category or c.startswith(category + ".")]
    if not matching:
        raise ValueError(f"article {pid} does not belong to {category}")
    if kind == "replace" and categories[0] not in matching:
        kind = "replace-cross"
    return Paper(
        id=pid,
        title=decode_tex_accents(title),
        summary=summary,
        authors=authors,
        comments=_text(details, ".list-comments").removeprefix("Comments:").strip(),
        journal_ref=_text(details, ".list-journal-ref").removeprefix("Journal-ref:").strip(),
        primary_category=categories[0],
        categories=categories,
        announce_type=kind,
        published=published,
        updated=published,
    )


def parse_listing(html: str, category: str, expected_date: dt.date) -> list[Paper]:
    """核对页面日期、分类、每节与全页篇数，保留修订条目供调用方统一过滤。"""
    page = BeautifulSoup(html, "html.parser")
    heading = _text(page, "h3")
    if not page.find("a", href=f"/list/{category}/recent"):
        raise ValueError(f"wrong category in arXiv listing for {category}")
    if heading not in {
        f"Showing new listings for {expected_date:%A}, {day} {expected_date:%B %Y}"
        for day in (str(expected_date.day), f"{expected_date.day:02d}")
    }:
        raise ValueError(f"arXiv listing does not cover {expected_date}")
    total = re.fullmatch(r"Total of (\d+) entr(?:y|ies)", _text(page, ".paging"))
    if not total:
        raise ValueError(f"missing listing total for {category}")

    published = dt.datetime.combine(expected_date, dt.time(), ZoneInfo("America/New_York")).isoformat()
    papers: list[Paper] = []
    for section in page.find_all("dl", id="articles"):
        header = _SECTION.fullmatch(_text(section, "h3"))
        entries = section.find_all(["dt", "dd"], recursive=False)
        if not header or int(header[2]) != int(header[3]) or len(entries) != 2 * int(header[3]):
            raise ValueError(f"invalid or paginated section in {category} listing")
        for term, details in zip(entries[::2], entries[1::2]):
            if term.name != "dt" or details.name != "dd":
                raise ValueError(f"invalid entry structure in {category} listing")
            papers.append(_parse_paper(term, details, category, _TYPES[header[1]], published))

    # html.parser 会自动补全截断的最后一篇，需核对原文结束标记。
    if len(papers) != int(total[1]) or html.count("</dd>") != len(papers):
        raise ValueError(f"incomplete articles in {category} listing")
    if len({p.id for p in papers}) != len(papers):
        raise ValueError(f"duplicate articles in {category} listing")
    return papers
