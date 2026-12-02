from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo
from email.utils import parsedate_to_datetime
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_NEWS = "https://rss.arxiv.org/{format}/{categories}"
ARXIV_TZ = ZoneInfo("America/New_York")
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]*/\d{7})", re.I)
USER_AGENT = "astroReportBot/1.0 (contact: report@astrocang.com)"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
ARXIV_NS = {"arxiv": "http://arxiv.org/schemas/atom"}
DC_NS = {"dc": "http://purl.org/dc/elements/1.1/"}

_SUMMARY_PREFIX_RE = re.compile(
    r"^(?:arXiv:\S+\s+Announce Type:\s*[\w-]+\s+)?Abstract:\s*", re.I)


def _normalize_paper_key(value: str) -> str:
    text = value.strip().rstrip("/")
    if not text:
        return ""
    if text.startswith("oai:arXiv.org:"):
        text = text.split(":", 2)[2]
    if "/abs/" in text:
        text = text.split("/abs/", 1)[1]
    elif "/pdf/" in text:
        text = text.split("/pdf/", 1)[1]
    text = text.split("?", 1)[0].split("#", 1)[0]
    if text.endswith(".pdf"):
        text = text[:-4]
    text = re.sub(r"v\d+$", "", text)
    return text


def _paper_key(paper: dict[str, Any]) -> str:
    for field in ("id", "link", "pdf_link"):
        key = _normalize_paper_key(str(paper.get(field, "")))
        if key:
            return key
    return ""


def _parse_published(value: str) -> dt.datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _clean_summary(text: str) -> str:
    summary = _SUMMARY_PREFIX_RE.sub("", text or "")
    summary = summary.replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s+", " ", summary).strip()


def _request_xml(url: str) -> ET.Element:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    content = b""
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                content = resp.read()
                print(f"      arXiv HTTP {resp.status}: {url} ({len(content)} bytes)")
            last_error = None
            break
        except Exception as err:
            last_error = err
            reason = (f"HTTP {err.code}" if isinstance(err, urllib.error.HTTPError)
                      else type(err).__name__)
            print(f"      arXiv {reason}, attempt {attempt + 1}/3: {url}")
            if attempt < 2:
                time.sleep(2 * (attempt + 1))

    if last_error is not None:
        raise RuntimeError(f"请求失败: {url}") from last_error

    return ET.fromstring(content)


def _parse_entry(entry: ET.Element) -> dict[str, Any]:
    title = (entry.findtext("atom:title", default="", namespaces=ATOM_NS)
             or "").strip()
    summary = (entry.findtext("atom:summary", default="", namespaces=ATOM_NS)
               or "").strip()
    entry_id = entry.findtext("atom:id", default="", namespaces=ATOM_NS) or ""
    published = entry.findtext(
        "atom:published", default="", namespaces=ATOM_NS) or ""
    updated = entry.findtext("atom:updated", default="",
                             namespaces=ATOM_NS) or ""

    authors: list[str] = []
    first_author_affiliation: str = ""
    for i, author in enumerate(entry.findall("atom:author", ATOM_NS)):
        name = author.findtext("atom:name", default="", namespaces=ATOM_NS)
        if name:
            authors.append(name)
        if i == 0:
            affil = author.findtext("arxiv:affiliation",
                                    default="",
                                    namespaces=ARXIV_NS)
            if affil:
                first_author_affiliation = affil.strip()

    links = entry.findall("atom:link", ATOM_NS)
    html_link = ""
    pdf_link = ""
    for link in links:
        href = link.attrib.get("href", "")
        rel = link.attrib.get("rel", "")
        link_type = link.attrib.get("type", "")
        title_attr = link.attrib.get("title", "")
        if rel == "alternate" and link_type == "text/html":
            html_link = href
        if title_attr == "pdf" or "pdf" in href:
            pdf_link = href

    categories = [
        cat.attrib.get("term", "")
        for cat in entry.findall("atom:category", ATOM_NS)
    ]

    return {
        "id": entry_id,
        "title": title,
        "summary": summary,
        "authors": authors,
        "first_author_affiliation": first_author_affiliation,
        "published": published,
        "updated": updated,
        "link": html_link or entry_id,
        "pdf_link": pdf_link,
        "categories": [c for c in categories if c],
    }


def _parse_rss_item(item: ET.Element) -> dict[str, Any]:
    title = (item.findtext("title", default="") or "").strip()
    description = item.findtext("description", default="") or ""
    link = item.findtext("link", default="") or ""
    guid = item.findtext("guid", default="") or ""
    published = item.findtext("pubDate", default="") or ""

    authors_text = item.findtext("dc:creator", default="", namespaces=DC_NS)
    authors = [
        author.strip() for author in authors_text.split(",") if author.strip()
    ]

    categories = [(category.text or "").strip()
                  for category in item.findall("category")
                  if (category.text or "").strip()]

    paper_id = _normalize_paper_key(guid or link)
    published_at = _parse_published(published)
    published_iso = published_at.isoformat() if published_at else ""

    return {
        "id": paper_id,
        "title": title,
        "summary": _clean_summary(description),
        "authors": authors,
        "first_author_affiliation": "",
        "published": published_iso,
        "updated": published_iso,
        "link": link or f"https://arxiv.org/abs/{paper_id}",
        "pdf_link":
        f"https://arxiv.org/pdf/{paper_id}.pdf" if paper_id else "",
        "categories": categories,
    }


def _parse_news(root: ET.Element, source: str,
                expected_date: dt.date) -> list[dict[str, Any]]:
    if source == "rss":
        if root.tag != "rss" or (channel := root.find("channel")) is None:
            raise ValueError("invalid RSS channel")
        stamp = channel.findtext("pubDate", default="")
        built = channel.findtext("lastBuildDate", default="")
        entries = channel.findall("item")
        parse = _parse_rss_item
    else:
        if root.tag != "{http://www.w3.org/2005/Atom}feed":
            raise ValueError("invalid Atom news feed")
        built = root.findtext("atom:updated", default="", namespaces=ATOM_NS)
        entries = root.findall("atom:entry", ATOM_NS)
        # Atom uses entry published for the announcement, feed updated for
        # generation. This is the news feed, not the Atom search API.
        stamp = (entries[0].findtext("atom:published", default="", namespaces=ATOM_NS)
                 if entries else built)
        parse = _parse_entry

    print(f"      arXiv {source}: announcement={stamp!r}, generated={built!r}, "
          f"raw={len(entries)}, expected={expected_date}")
    published_at = _parse_published(stamp)
    if not published_at or published_at.astimezone(ARXIV_TZ).date() != expected_date:
        raise ValueError(f"{source} feed does not cover announcement {expected_date}")

    dedup: dict[str, dict[str, Any]] = {}
    for entry in entries:
        paper = parse(entry)
        key = _paper_key(paper)
        announced = _parse_published(paper["published"])
        if (not ARXIV_ID.fullmatch(key) or not paper["title"] or not announced
                or announced.astimezone(ARXIV_TZ).date() != expected_date
                or not paper["summary"].strip()):
            raise ValueError(f"invalid or out-of-batch article in {source} feed")
        paper.update(id=key, summary=_clean_summary(paper["summary"]),
                     link=f"https://arxiv.org/abs/{key}",
                     pdf_link=f"https://arxiv.org/pdf/{key}.pdf",
                     published=announced.isoformat())
        dedup.setdefault(key, paper)
    print(f"      arXiv {source}: unique={len(dedup)}")
    return list(dedup.values())


def fetch_papers(categories: list[str], *,
                 now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Fetch today's official announcement, with Atom verification on empty RSS."""
    if not categories or not all(re.fullmatch(r"[a-z]+(?:-[a-z]+)*(?:\.[A-Z]{2})?", c)
                                 for c in categories):
        raise ValueError("configure at least one valid arXiv category")
    expected_date = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ARXIV_TZ).date()
    category_query = "+".join(urllib.parse.quote(c, safe="") for c in dict.fromkeys(categories))

    results: dict[str, list[dict[str, Any]]] = {}
    for source in ("rss", "atom"):
        url = ARXIV_NEWS.format(format=source, categories=category_query)
        try:
            results[source] = _parse_news(_request_xml(url), source, expected_date)
        except (RuntimeError, ValueError, ET.ParseError) as err:
            print(f"      arXiv {source} unavailable: {err}")
            continue
        if results[source]:
            return results[source]

    if len(results) == 2:
        return []  # Both formats verified the current announcement is empty.
    raise RuntimeError("arXiv announcement unavailable or empty without verification; no report sent")
