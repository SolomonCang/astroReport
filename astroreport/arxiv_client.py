from __future__ import annotations

import datetime as dt
from email.utils import parsedate_to_datetime
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from astroreport.listing import parse_listing
from astroreport.models import FetchResult, Paper
from astroreport.text_clean import (
    ARXIV_ID_RE,
    clean_abstract_and_type,
    decode_tex_accents,
    normalize_arxiv_id,
    normalize_whitespace,
    paper_key,
    parse_rss_authors,
)

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_NEWS = "https://rss.arxiv.org/{format}/{categories}"
ARXIV_LIST = "https://arxiv.org/list/{category}/new?show=2000"
ARXIV_TZ = ZoneInfo("America/New_York")
USER_AGENT = "astroReportBot/2.0 (contact: report@astrocang.com)"

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
ARXIV_NS = {"arxiv": "http://arxiv.org/schemas/atom"}
DC_NS = {"dc": "http://purl.org/dc/elements/1.1/"}

ENRICH_BATCH_SIZE = 80
CATEGORY_RE = re.compile(r"[a-z]+(?:-[a-z]+)*(?:\.[A-Z]{2})?")
REPLACE_TYPES = frozenset({"replace", "replace-cross"})


def _parse_published(value: str) -> dt.datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed_iso = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed_iso.tzinfo is None:
            parsed_iso = parsed_iso.replace(tzinfo=dt.timezone.utc)
        return parsed_iso.astimezone(dt.timezone.utc)
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _find_local_text(elem: ET.Element, local_name: str) -> str:
    """按 XML 本地名查找子节点文本，兼容不同 namespace 声明。"""
    for child in elem:
        tag = child.tag
        if tag == local_name or tag.endswith("}" + local_name):
            if child.text:
                return child.text
    return ""


def _request_bytes(url: str, *, timeout: int = 45, attempts: int = 3) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    display_url = url if len(url) <= 120 else url[:117] + "..."
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                content = resp.read()
                print(f"      arXiv HTTP {resp.status}: {display_url} ({len(content)} bytes)")
            return content
        except Exception as err:
            last_error = err
            reason = (
                f"HTTP {err.code}"
                if isinstance(err, urllib.error.HTTPError)
                else type(err).__name__
            )
            print(f"      arXiv {reason}, attempt {attempt + 1}/{attempts}: {display_url}")
            if attempt + 1 == attempts:
                break
            delay = 3 * (2 ** attempt)
            if isinstance(err, urllib.error.HTTPError) and err.code in (429, 503):
                retry_after = (err.headers or {}).get("Retry-After", "").strip()
                if retry_after.isdecimal():
                    delay = max(delay, int(retry_after))
                elif retry_after:
                    # 日期格式或无法解析的等待提示交给下一轮定时任务处理。
                    break
                else:
                    delay = max(delay, 15)
                if delay > 60:
                    break
            time.sleep(delay)

    raise RuntimeError(f"请求失败: {display_url}") from last_error


def _request_xml(url: str, *, timeout: int = 45, attempts: int = 3) -> ET.Element:
    return ET.fromstring(_request_bytes(url, timeout=timeout, attempts=attempts))


def _fetch_listings(categories: list[str], expected_date: dt.date) -> list[Paper]:
    """逐个核对官网公告页。任何分类缺失都不能把其余分类当作完整日报。"""
    by_id: dict[str, Paper] = {}
    for index, category in enumerate(dict.fromkeys(categories)):
        if index:
            time.sleep(15)  # arxiv.org 的抓取间隔，独立于 RSS 和 export API
        url = ARXIV_LIST.format(category=category)
        content = _request_bytes(url, attempts=1).decode("utf-8")
        papers = parse_listing(content, category, expected_date)
        print(f"      arXiv list: category={category}, date={expected_date}, raw={len(papers)}")
        for paper in papers:
            previous = by_id.get(paper.id)
            if previous is None or paper.announce_type == "new" or (
                previous.announce_type in REPLACE_TYPES and paper.announce_type == "cross"
            ):
                by_id[paper.id] = paper
    return list(by_id.values())


def parse_atom_entry(entry: ET.Element) -> Paper:
    """解析 Atom entry（兼容官方 Atom 公告流与 export.arxiv.org API 响应）。"""
    title = normalize_whitespace(
        decode_tex_accents(entry.findtext("atom:title", default="", namespaces=ATOM_NS) or "")
    )
    raw_summary = entry.findtext("atom:summary", default="", namespaces=ATOM_NS) or ""
    summary, prefix_announce_type = clean_abstract_and_type(raw_summary)

    entry_id = entry.findtext("atom:id", default="", namespaces=ATOM_NS) or ""
    published = entry.findtext("atom:published", default="", namespaces=ATOM_NS) or ""
    updated = entry.findtext("atom:updated", default="", namespaces=ATOM_NS) or ""

    comments = normalize_whitespace(
        entry.findtext("arxiv:comment", default="", namespaces=ARXIV_NS)
        or _find_local_text(entry, "comment")
    )
    journal_ref = normalize_whitespace(
        entry.findtext("arxiv:journal_ref", default="", namespaces=ARXIV_NS)
        or _find_local_text(entry, "journal_ref")
    )
    tag_announce_type = normalize_whitespace(
        entry.findtext("arxiv:announce_type", default="", namespaces=ARXIV_NS)
        or _find_local_text(entry, "announce_type")
    ).lower()
    announce_type = tag_announce_type or prefix_announce_type or "new"

    authors: list[str] = []
    first_author_affiliation = ""
    for idx, author in enumerate(entry.findall("atom:author", ATOM_NS)):
        raw_name = author.findtext("atom:name", default="", namespaces=ATOM_NS) or ""
        name = normalize_whitespace(decode_tex_accents(raw_name))
        if name:
            authors.append(name)
        if idx == 0:
            affil = author.findtext("arxiv:affiliation", default="", namespaces=ARXIV_NS) or ""
            if affil.strip():
                first_author_affiliation = normalize_whitespace(decode_tex_accents(affil))

    html_link = ""
    pdf_link = ""
    for link in entry.findall("atom:link", ATOM_NS):
        href = link.attrib.get("href", "")
        rel = link.attrib.get("rel", "")
        link_type = link.attrib.get("type", "")
        title_attr = link.attrib.get("title", "")
        if rel == "alternate" and link_type == "text/html":
            html_link = href
        if title_attr == "pdf" or "/pdf/" in href:
            pdf_link = href

    primary_cat_el = entry.find("arxiv:primary_category", ARXIV_NS)
    primary_category = primary_cat_el.attrib.get("term", "").strip() if primary_cat_el is not None else ""

    categories = [
        cat.attrib.get("term", "").strip()
        for cat in entry.findall("atom:category", ATOM_NS)
        if cat.attrib.get("term", "").strip()
    ]
    if not primary_category and categories:
        primary_category = categories[0]

    pid = normalize_arxiv_id(entry_id or html_link)
    return Paper(
        id=pid or entry_id,
        title=title,
        summary=summary,
        authors=authors,
        first_author_affiliation=first_author_affiliation,
        comments=comments,
        journal_ref=journal_ref,
        announce_type=announce_type,
        primary_category=primary_category,
        categories=categories,
        published=published,
        updated=updated,
        link=html_link or (f"https://arxiv.org/abs/{pid}" if pid else entry_id),
        pdf_link=pdf_link or (f"https://arxiv.org/pdf/{pid}.pdf" if pid else ""),
    )


def parse_rss_item(item: ET.Element) -> Paper:
    """解析 arXiv 官方 RSS 2.0 item。"""
    title = normalize_whitespace(decode_tex_accents(item.findtext("title", default="") or ""))
    description = item.findtext("description", default="") or ""
    summary, prefix_announce_type = clean_abstract_and_type(description)

    link = (item.findtext("link", default="") or "").strip()
    guid = (item.findtext("guid", default="") or "").strip()
    published = (item.findtext("pubDate", default="") or "").strip()

    authors_text = item.findtext("dc:creator", default="", namespaces=DC_NS) or ""
    authors, first_author_affiliation = parse_rss_authors(authors_text)

    categories = [
        (cat.text or "").strip()
        for cat in item.findall("category")
        if (cat.text or "").strip()
    ]
    primary_category = categories[0] if categories else ""

    comments = normalize_whitespace(
        item.findtext("arxiv:comment", default="", namespaces=ARXIV_NS)
        or _find_local_text(item, "comment")
    )
    journal_ref = normalize_whitespace(
        item.findtext("arxiv:journal_ref", default="", namespaces=ARXIV_NS)
        or _find_local_text(item, "journal_ref")
    )
    tag_announce_type = normalize_whitespace(
        item.findtext("arxiv:announce_type", default="", namespaces=ARXIV_NS)
        or _find_local_text(item, "announce_type")
    ).lower()
    announce_type = tag_announce_type or prefix_announce_type or "new"

    pid = normalize_arxiv_id(guid or link)
    published_at = _parse_published(published)
    published_iso = published_at.isoformat() if published_at else ""

    return Paper(
        id=pid,
        title=title,
        summary=summary,
        authors=authors,
        first_author_affiliation=first_author_affiliation,
        comments=comments,
        journal_ref=journal_ref,
        announce_type=announce_type,
        primary_category=primary_category,
        categories=categories,
        published=published_iso,
        updated=published_iso,
        link=link or (f"https://arxiv.org/abs/{pid}" if pid else ""),
        pdf_link=f"https://arxiv.org/pdf/{pid}.pdf" if pid else "",
    )


def parse_news_feed(root: ET.Element, source: str, expected_date: dt.date) -> list[Paper]:
    """校验公告日期并解析官方 RSS 或 Atom 公告流。"""
    if source == "rss":
        if root.tag != "rss" or (channel := root.find("channel")) is None:
            raise ValueError("invalid RSS channel")
        stamp = channel.findtext("pubDate", default="") or ""
        built = channel.findtext("lastBuildDate", default="") or ""
        entries = channel.findall("item")
        parser = parse_rss_item
    else:
        if root.tag != "{http://www.w3.org/2005/Atom}feed":
            raise ValueError("invalid Atom news feed")
        built = root.findtext("atom:updated", default="", namespaces=ATOM_NS) or ""
        entries = root.findall("atom:entry", ATOM_NS)
        stamp = (
            entries[0].findtext("atom:published", default="", namespaces=ATOM_NS) or ""
            if entries
            else built
        )
        parser = parse_atom_entry

    print(
        f"      arXiv {source}: announcement={stamp!r}, generated={built!r}, "
        f"raw={len(entries)}, expected={expected_date}"
    )
    published_at = _parse_published(stamp)
    if not published_at or published_at.astimezone(ARXIV_TZ).date() != expected_date:
        raise ValueError(f"{source} feed does not cover announcement {expected_date}")

    dedup: dict[str, Paper] = {}
    for entry in entries:
        paper = parser(entry)
        key = paper_key(paper)
        announced = _parse_published(paper.published)
        if (
            not ARXIV_ID_RE.fullmatch(key)
            or not paper.title
            or not announced
            or announced.astimezone(ARXIV_TZ).date() != expected_date
            or not paper.summary.strip()
        ):
            raise ValueError(f"invalid or out-of-batch article in {source} feed")
        paper.id = key
        paper.link = f"https://arxiv.org/abs/{key}"
        paper.pdf_link = f"https://arxiv.org/pdf/{key}.pdf"
        paper.published = announced.isoformat()
        dedup.setdefault(key, paper)

    print(f"      arXiv {source}: unique={len(dedup)}")
    return list(dedup.values())


def enrich_papers_metadata(papers: list[Paper], *, batch_size: int = ENRICH_BATCH_SIZE) -> int:
    """批量调用 export.arxiv.org/api/query 补全 comments、affiliation、journal_ref 及干净作者列表。"""
    if not papers:
        return 0

    by_id = {p.id: p for p in papers if p.id}
    all_ids = list(by_id.keys())
    enriched = 0

    chunks = [all_ids[i:i + batch_size] for i in range(0, len(all_ids), batch_size)]
    for idx, chunk in enumerate(chunks):
        if idx:
            time.sleep(3.0)
        params = urllib.parse.urlencode({"id_list": ",".join(chunk), "max_results": len(chunk)})
        url = f"{ARXIV_API}?{params}"
        try:
            root = _request_xml(url, timeout=30, attempts=2)
        except (RuntimeError, ET.ParseError) as err:
            print(f"      arXiv 元数据补全批次 {idx + 1}/{len(chunks)} 失败（已优雅降级）: {err}")
            continue

        for entry in root.findall("atom:entry", ATOM_NS):
            meta = parse_atom_entry(entry)
            key = paper_key(meta)
            target = by_id.get(key)
            if target is None:
                continue
            updated_any = False
            if meta.comments and not target.comments:
                target.comments = meta.comments
                updated_any = True
            if meta.journal_ref and not target.journal_ref:
                target.journal_ref = meta.journal_ref
                updated_any = True
            if meta.first_author_affiliation and not target.first_author_affiliation:
                target.first_author_affiliation = meta.first_author_affiliation
                updated_any = True
            if meta.authors:
                target.authors = meta.authors
                updated_any = True
            if meta.primary_category:
                target.primary_category = meta.primary_category
            if meta.categories and not target.categories:
                target.categories = meta.categories
            if updated_any:
                enriched += 1

    print(f"      arXiv 元数据补全完成: {enriched}/{len(papers)} 篇更新了 comments/单位/作者信息")
    return enriched


def fetch_announcement_papers(
    categories: list[str],
    *,
    now: dt.datetime | None = None,
    include_replace: bool = False,
    enrich_metadata: bool = True,
) -> FetchResult:
    """依次检查 RSS、Atom 和独立的分类公告页，避免空源和纯修订批次造成漏报。"""
    if not categories or not all(CATEGORY_RE.fullmatch(c) for c in categories):
        raise ValueError("configure at least one valid arXiv category")

    expected_date = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ARXIV_TZ).date()
    category_query = "+".join(urllib.parse.quote(c, safe="") for c in dict.fromkeys(categories))

    for source in ("rss", "atom"):
        url = ARXIV_NEWS.format(format=source, categories=category_query)
        try:
            raw_papers = parse_news_feed(_request_xml(url), source, expected_date)
        except (RuntimeError, ValueError, ET.ParseError) as err:
            print(f"      arXiv {source} unavailable: {err}")
            continue
        if any(include_replace or p.announce_type not in REPLACE_TYPES for p in raw_papers):
            break
        print(f"      arXiv {source} 没有可收录论文，继续核验")
    else:
        # 两种订阅格式共享后台，HTTP 200 和当天时间戳均不能证明公告已发布。
        source = "list"
        try:
            raw_papers = _fetch_listings(categories, expected_date)
        except (RuntimeError, ValueError) as err:
            raise RuntimeError(f"arXiv {expected_date} 公告核验失败，未发送日报: {err}") from err

    raw_count = len(raw_papers)
    filtered_replace = 0
    if include_replace:
        selected = raw_papers
    else:
        selected = []
        for paper in raw_papers:
            if paper.announce_type in REPLACE_TYPES:
                filtered_replace += 1
                continue
            selected.append(paper)
        if filtered_replace:
            print(
                f"      已过滤旧文修订 (replace/replace-cross) {filtered_replace} 篇，"
                f"保留新发/交叉 {len(selected)} 篇"
            )

    enriched_count = 0
    if enrich_metadata and selected:
        enriched_count = enrich_papers_metadata(selected)

    return FetchResult(
        papers=selected,
        raw_count=raw_count,
        filtered_replace_count=filtered_replace,
        source=source,
        enriched_count=enriched_count,
    )


def fetch_papers_by_ids(paper_ids: list[str]) -> list[Paper]:
    """按指定 arXiv ID 列表抓取论文完整元数据（用于独立摘要检查）。"""
    clean_ids = [normalize_arxiv_id(pid) for pid in paper_ids if normalize_arxiv_id(pid)]
    if not clean_ids:
        return []
    params = urllib.parse.urlencode({"id_list": ",".join(clean_ids), "max_results": len(clean_ids)})
    root = _request_xml(f"{ARXIV_API}?{params}")
    return [parse_atom_entry(entry) for entry in root.findall("atom:entry", ATOM_NS)]
