from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = "config/config.json"
DEFAULT_RETENTION_DAYS = 5
DEFAULT_DEDUP_LOOKBACK_DAYS = 30
DEFAULT_SEEN_RETENTION_DAYS = 45
DEFAULT_MAX_FALLBACK_RATIO = 0.30
DEFAULT_FROM_EMAIL = "onboarding@resend.dev"
DEFAULT_ADMIN_EMAIL = "astrocang@gmail.com"


@dataclass
class ArxivConfig:
    categories: list[str] = field(default_factory=lambda: ["astro-ph.EP", "astro-ph.SR", "astro-ph.GA"])
    include_replace: bool = False
    enrich_metadata: bool = True


@dataclass
class ReportConfig:
    dedup_lookback_days: int = DEFAULT_DEDUP_LOOKBACK_DAYS
    retention_days: int = DEFAULT_RETENTION_DAYS
    seen_ledger_days: int = DEFAULT_SEEN_RETENTION_DAYS


@dataclass
class OpenAIConfig:
    model: str = "gpt-6.1-terra"
    api_base: str = "https://api.openai.com/v1"
    batch_size: int = 12
    max_workers: int = 3


@dataclass
class EmailConfig:
    from_email: str = DEFAULT_FROM_EMAIL
    admin_email: str = DEFAULT_ADMIN_EMAIL
    recipients: list[str] = field(default_factory=list)
    skip_empty: bool = True
    max_fallback_ratio: float = DEFAULT_MAX_FALLBACK_RATIO


@dataclass
class AppConfig:
    arxiv: ArxivConfig
    report: ReportConfig
    openai: OpenAIConfig
    email: EmailConfig


def _parse_email_list(raw: str) -> list[str]:
    parts = re.split(r"[,;\n\r]+", raw or "")
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        addr = part.strip()
        if addr and addr not in seen:
            seen.add(addr)
            result.append(addr)
    return result


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    raw: dict = {}
    cfg_path = Path(path)
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))

    arxiv_raw = raw.get("arxiv", {})
    arxiv_cfg = ArxivConfig(
        categories=[str(c).strip() for c in arxiv_raw.get("categories", []) if str(c).strip()],
        include_replace=bool(arxiv_raw.get("include_replace", False)),
        enrich_metadata=bool(arxiv_raw.get("enrich_metadata", True)),
    )

    report_raw = raw.get("report", {})
    dedup_days = max(1, int(report_raw.get("dedup_lookback_days", DEFAULT_DEDUP_LOOKBACK_DAYS)))
    retention_days = max(1, int(report_raw.get("retention_days", DEFAULT_RETENTION_DAYS)))
    seen_days = max(dedup_days, int(report_raw.get("seen_ledger_days", DEFAULT_SEEN_RETENTION_DAYS)))
    report_cfg = ReportConfig(
        dedup_lookback_days=dedup_days,
        retention_days=retention_days,
        seen_ledger_days=seen_days,
    )

    openai_raw = raw.get("openai", {})
    openai_cfg = OpenAIConfig(
        model=(os.getenv("OPENAI_MODEL") or str(openai_raw.get("model", "gpt-6.1-terra"))).strip(),
        api_base=(os.getenv("OPENAI_API_BASE") or str(openai_raw.get("api_base", "https://api.openai.com/v1"))).strip(),
        batch_size=max(1, int(openai_raw.get("batch_size", 12))),
        max_workers=max(1, int(openai_raw.get("max_workers", 3))),
    )

    email_raw = raw.get("email", {})
    env_recipients = _parse_email_list(os.getenv("REPORT_RECIPIENTS", ""))
    file_recipients = [str(r).strip() for r in raw.get("mail_list", []) if str(r).strip()]
    recipients = env_recipients if env_recipients else file_recipients

    admin_email = (
        os.getenv("ADMIN_EMAIL", "").strip()
        or str(email_raw.get("admin_email", "")).strip()
        or (recipients[0] if recipients else DEFAULT_ADMIN_EMAIL)
    )

    email_cfg = EmailConfig(
        from_email=str(email_raw.get("from_email", DEFAULT_FROM_EMAIL)).strip() or DEFAULT_FROM_EMAIL,
        admin_email=admin_email,
        recipients=recipients,
        skip_empty=bool(email_raw.get("skip_empty", True)),
        max_fallback_ratio=float(email_raw.get("max_fallback_ratio", DEFAULT_MAX_FALLBACK_RATIO)),
    )

    return AppConfig(
        arxiv=arxiv_cfg,
        report=report_cfg,
        openai=openai_cfg,
        email=email_cfg,
    )


def load_focus_area_text() -> str:
    candidates = (
        Path("config/focus_area.md"),
        Path("config/skill.md"),
        Path("skill.md"),
    )
    for candidate in candidates:
        try:
            if candidate.exists():
                text = candidate.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except OSError:
            continue
    return ""
