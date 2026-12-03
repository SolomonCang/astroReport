from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 与 config/focus_area.md 一一对应的 8 大核心关注方向标准枚举
FOCUS_AREAS: tuple[str, ...] = (
    "恒星磁场",
    "磁活动",
    "系外行星与恒星活动",
    "DIB（弥漫星际带）",
    "尘埃与消光",
    "复杂有机分子",
    "脉动变星",
    "双星变星",
)

FOCUS_AREA_SET: frozenset[str] = frozenset(FOCUS_AREAS)

# 方向视觉语义色标（邮件卡片与徽标使用，浅底+深文字确保高对比度）
FOCUS_AREA_STYLES: dict[str, dict[str, str]] = {
    "恒星磁场": {"accent": "#5B3FD9", "bg": "#F1EEFD", "text": "#3D25A3"},
    "磁活动": {"accent": "#D95D24", "bg": "#FEF1EA", "text": "#A13D11"},
    "系外行星与恒星活动": {"accent": "#0B7A8F", "bg": "#E9F6F9", "text": "#075666"},
    "DIB（弥漫星际带）": {"accent": "#B47409", "bg": "#FCF5E6", "text": "#7D4E04"},
    "尘埃与消光": {"accent": "#9A6700", "bg": "#FBF4E4", "text": "#6B4700"},
    "复杂有机分子": {"accent": "#157F56", "bg": "#E8F6F0", "text": "#0E5A3D"},
    "脉动变星": {"accent": "#C0266A", "bg": "#FCECF3", "text": "#8F184D"},
    "双星变星": {"accent": "#2563EB", "bg": "#EBF2FE", "text": "#1E40AF"},
}

DEFAULT_GROUP_STYLE: dict[str, str] = {
    "accent": "#2E547A",
    "bg": "#EDF3F9",
    "text": "#1D3B59",
}


@dataclass
class Paper:
    id: str
    title: str
    summary: str
    authors: list[str] = field(default_factory=list)
    first_author_affiliation: str = ""
    comments: str = ""
    journal_ref: str = ""
    announce_type: str = "new"
    primary_category: str = ""
    categories: list[str] = field(default_factory=list)
    published: str = ""
    updated: str = ""
    link: str = ""
    pdf_link: str = ""

    def __post_init__(self) -> None:
        if self.id:
            if not self.link:
                self.link = f"https://arxiv.org/abs/{self.id}"
            if not self.pdf_link:
                self.pdf_link = f"https://arxiv.org/pdf/{self.id}.pdf"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "authors": list(self.authors),
            "first_author_affiliation": self.first_author_affiliation,
            "comments": self.comments,
            "journal_ref": self.journal_ref,
            "announce_type": self.announce_type,
            "primary_category": self.primary_category,
            "categories": list(self.categories),
            "published": self.published,
            "updated": self.updated,
            "link": self.link,
            "pdf_link": self.pdf_link,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Paper:
        categories = [str(c).strip() for c in data.get("categories", []) if str(c).strip()]
        primary = str(data.get("primary_category", "")).strip() or (categories[0] if categories else "")
        authors_raw = data.get("authors", [])
        if isinstance(authors_raw, str):
            authors = [a.strip() for a in authors_raw.split(",") if a.strip()]
        else:
            authors = [str(a).strip() for a in authors_raw if str(a).strip()]
        pid = str(data.get("id", "")).strip()
        return cls(
            id=pid,
            title=str(data.get("title", "Untitled")).strip() or "Untitled",
            summary=str(data.get("summary", "")).strip(),
            authors=authors,
            first_author_affiliation=str(data.get("first_author_affiliation", "")).strip(),
            comments=str(data.get("comments", "")).strip(),
            journal_ref=str(data.get("journal_ref", "")).strip(),
            announce_type=str(data.get("announce_type", "new")).strip().lower() or "new",
            primary_category=primary,
            categories=categories,
            published=str(data.get("published", "")).strip(),
            updated=str(data.get("updated", "")).strip(),
            link=str(data.get("link", "")).strip() or (f"https://arxiv.org/abs/{pid}" if pid else ""),
            pdf_link=str(data.get("pdf_link", "")).strip() or (f"https://arxiv.org/pdf/{pid}.pdf" if pid else ""),
        )


@dataclass
class PaperSummary:
    id: str
    summary: str
    keywords: list[str] = field(default_factory=list)
    focus_area: str = "none"
    relevance: str = "low"
    facilities: list[str] = field(default_factory=list)
    is_fallback: bool = False

    @property
    def is_focus(self) -> bool:
        return self.relevance in {"high", "medium"} or self.focus_area in FOCUS_AREA_SET

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "summary": self.summary,
            "keywords": list(self.keywords),
            "focus_area": self.focus_area,
            "relevance": self.relevance,
            "facilities": list(self.facilities),
            "is_fallback": self.is_fallback,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PaperSummary:
        focus_area = str(data.get("focus_area", "none")).strip() or "none"
        relevance = str(data.get("relevance", "low")).strip().lower()
        if relevance not in {"high", "medium", "low"}:
            relevance = "medium" if focus_area in FOCUS_AREA_SET else "low"
        return cls(
            id=str(data.get("id", "")).strip(),
            summary=str(data.get("summary", "")).strip(),
            keywords=[str(k).strip() for k in data.get("keywords", []) if str(k).strip()][:3],
            focus_area=focus_area,
            relevance=relevance,
            facilities=[str(f).strip() for f in data.get("facilities", []) if str(f).strip()][:2],
            is_fallback=bool(data.get("is_fallback", False)),
        )


@dataclass
class HighlightItem:
    paper_id: str
    why_it_matters: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "why_it_matters": self.why_it_matters,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HighlightItem:
        return cls(
            paper_id=str(data.get("paper_id") or data.get("id") or "").strip(),
            why_it_matters=str(data.get("why_it_matters", "")).strip(),
        )


@dataclass
class TopicGroup:
    label: str
    intro: str = ""
    is_focus: bool = False
    paper_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "intro": self.intro,
            "is_focus": self.is_focus,
            "paper_ids": list(self.paper_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TopicGroup:
        label = str(data.get("label", "未分类")).strip() or "未分类"
        return cls(
            label=label,
            intro=str(data.get("intro", "")).strip(),
            is_focus=bool(data.get("is_focus", label in FOCUS_AREA_SET)),
            paper_ids=[str(pid).strip() for pid in data.get("paper_ids", []) if str(pid).strip()],
        )


@dataclass
class FetchResult:
    papers: list[Paper]
    raw_count: int
    filtered_replace_count: int = 0
    source: str = ""
    enriched_count: int = 0


@dataclass
class RunStats:
    report_date: str
    fetched_papers: int = 0
    filtered_replace: int = 0
    removed_duplicates: int = 0
    dedup_lookback_days: int = 30
    papers: int = 0
    focus_papers: int = 0
    fallback_papers: int = 0
    phase2_fallback: bool = False
    email_sent: bool = False
    email_status: str = "not_sent"
    generated_at: str = ""

    @property
    def fallback_ratio(self) -> float:
        if self.papers <= 0:
            return 0.0
        return self.fallback_papers / self.papers

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_date": self.report_date,
            "fetched_papers": self.fetched_papers,
            "filtered_replace": self.filtered_replace,
            "removed_duplicates": self.removed_duplicates,
            "dedup_lookback_days": self.dedup_lookback_days,
            "papers": self.papers,
            "focus_papers": self.focus_papers,
            "fallback_papers": self.fallback_papers,
            "phase2_fallback": self.phase2_fallback,
            "email_sent": self.email_sent,
            "email_status": self.email_status,
            "generated_at": self.generated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunStats:
        return cls(
            report_date=str(data.get("report_date", "")),
            fetched_papers=int(data.get("fetched_papers", 0)),
            filtered_replace=int(data.get("filtered_replace", 0)),
            removed_duplicates=int(data.get("removed_duplicates", 0)),
            dedup_lookback_days=int(data.get("dedup_lookback_days", 30)),
            papers=int(data.get("papers", 0)),
            focus_papers=int(data.get("focus_papers", 0)),
            fallback_papers=int(data.get("fallback_papers", 0)),
            phase2_fallback=bool(data.get("phase2_fallback", False)),
            email_sent=bool(data.get("email_sent", False)),
            email_status=str(data.get("email_status", "not_sent")),
            generated_at=str(data.get("generated_at", "")),
        )


@dataclass
class DailyReport:
    report_date: str
    report_url: str
    global_summary: str
    papers: list[Paper]
    summaries: dict[str, PaperSummary]
    groups: list[TopicGroup]
    highlights: list[HighlightItem]
    stats: RunStats
    generated_at: str = ""

    def paper_map(self) -> dict[str, Paper]:
        return {p.id: p for p in self.papers}

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_date": self.report_date,
            "report_url": self.report_url,
            "global_summary": self.global_summary,
            "papers": [p.to_dict() for p in self.papers],
            "summaries": {k: v.to_dict() for k, v in self.summaries.items()},
            "groups": [g.to_dict() for g in self.groups],
            "highlights": [h.to_dict() for h in self.highlights],
            "stats": self.stats.to_dict(),
            "generated_at": self.generated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DailyReport:
        papers = [Paper.from_dict(p) for p in data.get("papers", [])]
        summaries = {
            str(k): PaperSummary.from_dict(v)
            for k, v in data.get("summaries", {}).items()
            if isinstance(v, dict)
        }
        groups = [TopicGroup.from_dict(g) for g in data.get("groups", [])]
        highlights = [HighlightItem.from_dict(h) for h in data.get("highlights", [])]
        stats = RunStats.from_dict(data.get("stats", {"report_date": data.get("report_date", "")}))
        return cls(
            report_date=str(data.get("report_date", "")),
            report_url=str(data.get("report_url", "")),
            global_summary=str(data.get("global_summary", "")),
            papers=papers,
            summaries=summaries,
            groups=groups,
            highlights=highlights,
            stats=stats,
            generated_at=str(data.get("generated_at", "")),
        )
