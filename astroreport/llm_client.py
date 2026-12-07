from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from astroreport.models import (
    FOCUS_AREAS,
    FOCUS_AREA_SET,
    HighlightItem,
    Paper,
    PaperSummary,
    TopicGroup,
)
from astroreport.prompts import (
    PHASE1_JSON_SCHEMA,
    PHASE2_JSON_SCHEMA,
    build_phase1_messages,
    build_phase2_messages,
)
from astroreport.text_clean import normalize_arxiv_id, normalize_whitespace

BATCH_SIZE = 12
MAX_WORKERS = 3
REQUEST_TIMEOUT_SECONDS = 90
MAX_RETRIES = 2
RETRY_BASE_DELAY = 1.5

_NON_RETRYABLE_HTTP_RE = re.compile(r"\bHTTP (401|402|403|404)\b|\b(insufficient_quota|billing_hard_limit_reached)\b")
DEEPSEEK_MODEL = "deepseek-flash"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
JsonRequest = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class SummarizationResult:
    global_summary: str
    summaries: dict[str, PaperSummary]
    groups: list[TopicGroup]
    highlights: list[HighlightItem]
    phase2_fallback: bool = False
    fallback_ids: list[str] = field(default_factory=list)


def build_chat_url(api_base: str | None) -> str:
    if not api_base:
        raise ValueError("api_base 未配置，请在 config.json 中设置 api_base 字段。")
    base = api_base.strip()
    if not base:
        raise ValueError("api_base 不能为空字符串，请在 config.json 中设置有效的 api_base 字段。")
    if base.endswith("/chat/completions"):
        return base
    return base.rstrip("/") + "/chat/completions"


def _adapt_provider_payload(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """根据目标服务商做非破坏性参数适配，保证调用方 dict 不被修改。"""
    hostname = urllib.parse.urlsplit(url).hostname
    adapted = dict(payload)

    if hostname == "api.openai.com":
        if "max_tokens" in adapted:
            adapted.setdefault("max_completion_tokens", adapted.pop("max_tokens"))
        model = str(adapted.get("model", ""))
        if model in {"gpt-6-luna", "gpt-6.1-terra"} or model.startswith("gpt-5.4"):
            adapted.setdefault("reasoning_effort", "none")
        if model == "gpt-6.1-terra":
            adapted.pop("temperature", None)
    elif hostname == "api.deepseek.com":
        adapted = {"thinking": {"type": "disabled"}, **adapted}
        # DeepSeek 当前兼容 json_object，不保证支持 strict json_schema
        if isinstance(adapted.get("response_format"), dict) and adapted["response_format"].get("type") == "json_schema":
            adapted["response_format"] = {"type": "json_object"}
    else:
        # 未知第三方兼容代理默认降级为 json_object 以确保最大兼容性
        if isinstance(adapted.get("response_format"), dict) and adapted["response_format"].get("type") == "json_schema":
            adapted["response_format"] = {"type": "json_object"}

    return adapted


def _call_api(url: str, api_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """使用独立子进程硬限制单次请求总耗时（防止服务商持续发空 keepalive 无限挂起）。"""
    adapted = _adapt_provider_payload(url, payload)
    try:
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--request-worker"],
            input=json.dumps({"url": url, "api_key": api_key, "payload": adapted}),
            capture_output=True,
            text=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(
            f"LLM request exceeded {REQUEST_TIMEOUT_SECONDS} seconds in total"
        ) from exc

    if completed.returncode != 0:
        raise RuntimeError("LLM request worker exited unexpectedly")
    result = json.loads(completed.stdout)
    if "error" in result:
        raise RuntimeError(result["error"])
    return result["response"]


def _request_worker() -> None:
    """通过 stdin 读取密钥与请求体，避免 API Key 出现在进程参数列表中。"""
    args = json.load(sys.stdin)
    key = args["api_key"]
    req = urllib.request.Request(
        args["url"],
        data=json.dumps(args["payload"]).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            result: dict[str, Any] = {"response": json.loads(resp.read().decode("utf-8"))}
    except urllib.error.HTTPError as exc:
        error_code = ""
        try:
            error = json.loads(exc.read(65536)).get("error", {})
            value = error.get("code") or error.get("type")
            if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value):
                error_code = f" ({value})"
        except (ValueError, AttributeError, OSError):
            pass
        result = {"error": f"HTTP {exc.code}{error_code}"}
    except Exception as exc:
        result = {"error": type(exc).__name__}

    output = json.dumps(result, ensure_ascii=False)
    print(output.replace(key, "[redacted]") if key else output)


def _log_error(msg: str) -> None:
    safe = msg
    for name in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        key = os.environ.get(name)
        if key:
            safe = safe.replace(key, "[redacted]")
    print(f"      摘要诊断: {safe.splitlines()[0][:250]}")
    try:
        with open("summarize_openai_error.log", "a", encoding="utf-8") as f:
            f.write(safe + "\n")
    except OSError:
        pass


def _parse_response_json(response: dict[str, Any]) -> dict[str, Any]:
    choice = response["choices"][0]
    if choice.get("finish_reason") == "length":
        raise ValueError("LLM output was truncated at the token limit")
    raw = choice["message"].get("content", "")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("LLM returned empty content")
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM output must be a JSON object")
    return parsed


def _call_json_with_retry(
    url: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    max_retries: int = MAX_RETRIES,
) -> dict[str, Any]:
    """带指数退避与 schema 自动回退的 JSON 调用。"""
    current_payload = dict(payload)
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            response = _call_api(url, api_key, current_payload)
            return _parse_response_json(response)
        except Exception as exc:
            last_exc = exc
            err_text = str(exc)
            if _NON_RETRYABLE_HTTP_RE.search(err_text):
                raise
            # 若目标模型对 strict json_schema 返回 400，下次重试回退到 json_object
            if (
                "HTTP 400" in err_text
                and isinstance(current_payload.get("response_format"), dict)
                and current_payload["response_format"].get("type") == "json_schema"
            ):
                current_payload = dict(current_payload)
                current_payload["response_format"] = {"type": "json_object"}
            if attempt < max_retries:
                time.sleep(RETRY_BASE_DELAY * (2 ** attempt))

    assert last_exc is not None
    raise last_exc


def make_fallback_paper_summary(paper: Paper) -> PaperSummary:
    short = normalize_whitespace(paper.summary)
    if len(short) > 220:
        short = short[:217] + "..."
    return PaperSummary(
        id=paper.id,
        summary=short or "摘要生成失败，已降级。",
        keywords=list(paper.categories[:3]),
        focus_area="none",
        relevance="low",
        facilities=[],
        is_fallback=True,
    )


def build_deterministic_groups(
    papers: list[Paper],
    summaries: dict[str, PaperSummary],
) -> list[TopicGroup]:
    """当 Phase 2 失败或跳过时，依据 Phase 1 方向与主分类生成兜底分组，确保输出不空壳。"""
    if not papers:
        return []

    buckets: dict[str, list[str]] = {}
    is_focus_map: dict[str, bool] = {}

    cat_names = {
        "astro-ph.SR": "太阳与恒星物理 (astro-ph.SR)",
        "astro-ph.EP": "地球与行星天体物理 (astro-ph.EP)",
        "astro-ph.GA": "星系天体物理 (astro-ph.GA)",
        "astro-ph.HE": "高能天体物理 (astro-ph.HE)",
        "astro-ph.CO": "宇宙学与河外星系 (astro-ph.CO)",
        "astro-ph.IM": "天文仪器与方法 (astro-ph.IM)",
    }

    for paper in papers:
        sitem = summaries.get(paper.id)
        if sitem and sitem.focus_area in FOCUS_AREA_SET:
            label = sitem.focus_area
            is_focus_map[label] = True
        else:
            pcat = paper.primary_category or (paper.categories[0] if paper.categories else "")
            label = cat_names.get(pcat, "其他天文")
            is_focus_map.setdefault(label, False)
        buckets.setdefault(label, []).append(paper.id)

    ordered_labels: list[str] = [f for f in FOCUS_AREAS if f in buckets]
    non_focus = [
        lbl for lbl in buckets if lbl not in FOCUS_AREA_SET and lbl != "其他天文"
    ]
    non_focus.sort(key=lambda lbl: len(buckets[lbl]), reverse=True)
    ordered_labels.extend(non_focus)
    if "其他天文" in buckets:
        ordered_labels.append("其他天文")

    return [
        TopicGroup(
            label=lbl,
            intro="",
            is_focus=is_focus_map.get(lbl, False),
            paper_ids=buckets[lbl],
        )
        for lbl in ordered_labels
    ]


def build_fallback_result(
    papers: list[Paper],
    *,
    global_summary: str = "今日文献已更新，当前为降级基础摘要。",
) -> SummarizationResult:
    summaries = {p.id: make_fallback_paper_summary(p) for p in papers}
    groups = build_deterministic_groups(papers, summaries)
    return SummarizationResult(
        global_summary=global_summary,
        summaries=summaries,
        groups=groups,
        highlights=[],
        phase2_fallback=True,
        fallback_ids=[p.id for p in papers],
    )


def _summarize_single_batch(
    papers_batch: list[Paper],
    batch_start_index: int,
    *,
    request: JsonRequest,
    focus_text: str,
) -> list[PaperSummary]:
    payload: dict[str, Any] = {
        "temperature": 0.3,
        "max_tokens": 8192,
        "response_format": {
            "type": "json_schema",
            "json_schema": PHASE1_JSON_SCHEMA,
        },
        "messages": build_phase1_messages(papers_batch, batch_start_index, focus_text),
    }
    parsed = request(payload)

    raw_items = parsed.get("items", [])
    items_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict) and item.get("id"):
                items_by_id[normalize_arxiv_id(str(item["id"]))] = item

    results: list[PaperSummary] = []
    for paper in papers_batch:
        raw = items_by_id.get(normalize_arxiv_id(paper.id))
        if not raw or not str(raw.get("summary", "")).strip():
            results.append(make_fallback_paper_summary(paper))
            continue

        focus_area = str(raw.get("focus_area", "none")).strip()
        if focus_area not in FOCUS_AREA_SET:
            focus_area = "none"
        relevance = str(raw.get("relevance", "low")).strip().lower()
        if relevance not in {"high", "medium", "low"}:
            relevance = "medium" if focus_area in FOCUS_AREA_SET else "low"
        if focus_area == "none" and relevance == "high":
            relevance = "medium"

        raw_keywords = raw.get("keywords", [])
        keywords = [
            normalize_whitespace(str(k))
            for k in (raw_keywords if isinstance(raw_keywords, list) else [])
            if str(k).strip()
        ][:3]
        raw_facilities = raw.get("facilities", [])
        facilities = [
            normalize_whitespace(str(f))
            for f in (raw_facilities if isinstance(raw_facilities, list) else [])
            if str(f).strip()
        ][:2]

        results.append(
            PaperSummary(
                id=paper.id,
                summary=normalize_whitespace(str(raw["summary"])),
                keywords=keywords,
                focus_area=focus_area,
                relevance=relevance,
                facilities=facilities,
                is_fallback=False,
            )
        )
    return results


def _summarize_batch_with_split(
    papers_batch: list[Paper],
    batch_start_index: int,
    *,
    request: JsonRequest,
    focus_text: str,
) -> list[PaperSummary]:
    """单批失败时自动二分拆小重试，将异常影响收缩至单篇。"""
    try:
        return _summarize_single_batch(
            papers_batch,
            batch_start_index,
            request=request,
            focus_text=focus_text,
        )
    except Exception as exc:
        if len(papers_batch) <= 1 or _NON_RETRYABLE_HTTP_RE.search(str(exc)):
            _log_error(
                f"Phase1 batch starting #{batch_start_index} (size={len(papers_batch)}) failed: {exc}"
            )
            return [make_fallback_paper_summary(p) for p in papers_batch]

        mid = len(papers_batch) // 2
        print(
            f"      [Phase 1] 论文 #{batch_start_index}–#{batch_start_index + len(papers_batch) - 1} "
            f"批失败（{type(exc).__name__}），二分拆批重试 ({mid}+{len(papers_batch) - mid})"
        )
        left = _summarize_batch_with_split(
            papers_batch[:mid],
            batch_start_index,
            request=request,
            focus_text=focus_text,
        )
        right = _summarize_batch_with_split(
            papers_batch[mid:],
            batch_start_index + mid,
            request=request,
            focus_text=focus_text,
        )
        return left + right


def _summarize_global_and_groups(
    papers: list[Paper],
    summaries_by_id: dict[str, PaperSummary],
    *,
    request: JsonRequest,
    focus_text: str,
) -> tuple[str, list[HighlightItem], list[TopicGroup]]:
    payload: dict[str, Any] = {
        "temperature": 0.3,
        "max_tokens": 8192,
        "response_format": {
            "type": "json_schema",
            "json_schema": PHASE2_JSON_SCHEMA,
        },
        "messages": build_phase2_messages(papers, summaries_by_id, focus_text),
    }
    parsed = request(payload)

    global_summary = str(parsed.get("global_summary", "")).strip()
    if not global_summary:
        raise ValueError("Phase 2 returned empty global_summary")

    norm_to_pid = {normalize_arxiv_id(p.id): p.id for p in papers}

    # 解析 highlights（兼容新 highlights 数组及旧 related_ids 列表）
    highlights: list[HighlightItem] = []
    seen_hl: set[str] = set()
    raw_highlights = parsed.get("highlights")
    if isinstance(raw_highlights, list):
        for h in raw_highlights:
            if not isinstance(h, dict):
                continue
            key = normalize_arxiv_id(str(h.get("id") or h.get("paper_id") or ""))
            pid = norm_to_pid.get(key)
            if pid and pid not in seen_hl:
                seen_hl.add(pid)
                highlights.append(
                    HighlightItem(
                        paper_id=pid,
                        why_it_matters=normalize_whitespace(str(h.get("why_it_matters", ""))),
                    )
                )
    elif isinstance(parsed.get("related_ids"), list):
        for rid in parsed["related_ids"]:
            key = normalize_arxiv_id(str(rid))
            pid = norm_to_pid.get(key)
            if pid and pid not in seen_hl:
                seen_hl.add(pid)
                highlights.append(HighlightItem(paper_id=pid, why_it_matters=""))
    highlights = highlights[:3]

    # 解析 groups，立即将 1-based indices 转换为稳定的 paper_ids
    groups: list[TopicGroup] = []
    raw_groups = parsed.get("groups", [])
    if isinstance(raw_groups, list):
        for g in raw_groups:
            if not isinstance(g, dict):
                continue
            label = normalize_whitespace(str(g.get("label", "")))
            raw_indices = g.get("indices", [])
            if not label or not isinstance(raw_indices, list):
                continue
            paper_ids: list[str] = []
            for raw_idx in raw_indices:
                if isinstance(raw_idx, bool):
                    continue
                try:
                    i = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if 1 <= i <= len(papers):
                    paper_ids.append(papers[i - 1].id)
            if paper_ids:
                is_focus = bool(g.get("is_focus", label in FOCUS_AREA_SET))
                if label in FOCUS_AREA_SET:
                    is_focus = True
                groups.append(
                    TopicGroup(
                        label=label,
                        intro=normalize_whitespace(str(g.get("intro", ""))),
                        is_focus=is_focus,
                        paper_ids=paper_ids,
                    )
                )

    return global_summary, highlights, groups


def summarize_papers(
    papers: list[Paper],
    *,
    model: str,
    api_key: str,
    api_base: str | None = None,
    deepseek_key: str = "",
    focus_text: str = "",
    batch_size: int = BATCH_SIZE,
    max_workers: int = MAX_WORKERS,
    on_batch: Callable[[dict[str, PaperSummary]], None] | None = None,
) -> SummarizationResult:
    """两阶段 LLM 总结：Phase 1 有界并发+二分降批；Phase 2 全局导读+精选+分组。"""
    if not papers:
        return SummarizationResult(
            global_summary="今日没有匹配的新文献。",
            summaries={},
            groups=[],
            highlights=[],
            phase2_fallback=False,
            fallback_ids=[],
        )

    if not api_key and not deepseek_key:
        return build_fallback_result(
            papers,
            global_summary="API Key 缺失或错误，未能加载 LLM，以下为基础降级摘要。",
        )

    url = build_chat_url(api_base) if api_key else ""
    primary_unavailable = Event()

    def request(payload: dict[str, Any]) -> dict[str, Any]:
        if api_key and not primary_unavailable.is_set():
            try:
                return _call_json_with_retry(url, api_key, {**payload, "model": model})
            except Exception as exc:
                if not deepseek_key:
                    raise
                if _NON_RETRYABLE_HTTP_RE.search(str(exc)):
                    primary_unavailable.set()
                print(f"      主模型 {model} 调用失败，切换到 DeepSeek ({type(exc).__name__})")
        return _call_json_with_retry(DEEPSEEK_URL, deepseek_key, {**payload, "model": DEEPSEEK_MODEL})

    # ── Phase 1: 有界并发批处理 ──────────────────────────────────────
    batches: list[tuple[int, int, list[Paper]]] = []
    for batch_no, start in enumerate(range(0, len(papers), batch_size), start=1):
        batches.append((batch_no, start + 1, papers[start:start + batch_size]))

    total_batches = len(batches)
    worker_count = max(1, min(max_workers, total_batches))
    print(
        f"      [Phase 1] 共 {len(papers)} 篇，分 {total_batches} 批"
        f"（batch_size={batch_size}, workers={worker_count}）"
    )

    def _run_batch(job: tuple[int, int, list[Paper]]) -> tuple[int, list[PaperSummary]]:
        batch_no, start_idx, chunk = job
        print(
            f"      [Phase 1] 开始批次 {batch_no}/{total_batches}，"
            f"论文 #{start_idx}–#{start_idx + len(chunk) - 1}"
        )
        items = _summarize_batch_with_split(
            chunk,
            start_idx,
            request=request,
            focus_text=focus_text,
        )
        return batch_no, items

    summaries_by_id: dict[str, PaperSummary] = {}
    if worker_count == 1:
        for job in batches:
            _, items = _run_batch(job)
            for item in items:
                summaries_by_id[item.id] = item
            if on_batch is not None:
                on_batch(dict(summaries_by_id))
    else:
        batch_results: dict[int, list[PaperSummary]] = {}
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            for batch_no, items in pool.map(_run_batch, batches):
                batch_results[batch_no] = items
        for batch_no in sorted(batch_results):
            for item in batch_results[batch_no]:
                summaries_by_id[item.id] = item
        if on_batch is not None:
            on_batch(dict(summaries_by_id))

    fallback_ids = [p.id for p in papers if summaries_by_id.get(p.id) and summaries_by_id[p.id].is_fallback]

    # ── Phase 2: 全局概览 + 精选 + 分组 ─────────────────────────────
    print(f"      [Phase 2] 全局概览 + 精选推荐 + 主题分组（共 {len(papers)} 篇）")
    try:
        global_summary, highlights, groups = _summarize_global_and_groups(
            papers,
            summaries_by_id,
            request=request,
            focus_text=focus_text,
        )
        phase2_fallback = False
    except Exception as exc:
        _log_error(f"Phase2 failed: {exc}")
        print(f"      [Phase 2] 失败（{type(exc).__name__}），启用确定性兜底分组")
        global_summary = "全局总结生成失败，已自动按关注方向与学科分类整理。"
        highlights = []
        groups = build_deterministic_groups(papers, summaries_by_id)
        phase2_fallback = True

    return SummarizationResult(
        global_summary=global_summary,
        summaries=summaries_by_id,
        groups=groups,
        highlights=highlights,
        phase2_fallback=phase2_fallback,
        fallback_ids=fallback_ids,
    )


if __name__ == "__main__" and sys.argv[1:] == ["--request-worker"]:
    _request_worker()
