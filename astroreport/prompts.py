from __future__ import annotations

import json
from typing import Any

from astroreport.models import FOCUS_AREAS, Paper, PaperSummary

PHASE1_JSON_SCHEMA: dict[str, Any] = {
    "name": "paper_batch_summaries",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "id",
                        "focus_area",
                        "relevance",
                        "summary",
                        "keywords",
                        "facilities",
                    ],
                    "properties": {
                        "id": {"type": "string"},
                        "focus_area": {
                            "type": "string",
                            "enum": [*FOCUS_AREAS, "none"],
                        },
                        "relevance": {
                            "type": "string",
                            "enum": ["high", "medium", "low"],
                        },
                        "summary": {"type": "string"},
                        "keywords": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "facilities": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                },
            }
        },
    },
}

PHASE2_JSON_SCHEMA: dict[str, Any] = {
    "name": "daily_overview_and_groups",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["global_summary", "highlights", "groups"],
        "properties": {
            "global_summary": {"type": "string"},
            "highlights": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "why_it_matters"],
                    "properties": {
                        "id": {"type": "string"},
                        "why_it_matters": {"type": "string"},
                    },
                },
            },
            "groups": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["label", "intro", "is_focus", "indices"],
                    "properties": {
                        "label": {"type": "string"},
                        "intro": {"type": "string"},
                        "is_focus": {"type": "boolean"},
                        "indices": {
                            "type": "array",
                            "items": {"type": "integer"},
                        },
                    },
                },
            },
        },
    },
}


def build_phase1_messages(
    papers_batch: list[Paper],
    batch_start_index: int,
    focus_text: str,
) -> list[dict[str, str]]:
    compact = []
    for idx, paper in enumerate(papers_batch, start=batch_start_index):
        compact.append({
            "index": idx,
            "id": paper.id,
            "title": paper.title,
            "authors": paper.authors[:6],
            "abstract": paper.summary,
            "categories": paper.categories,
            "comments": paper.comments[:160] if paper.comments else "",
        })

    prompt = {
        "task": "为以下天体物理论文生成中文分级摘要、关键词及仪器/方法实体标签。",
        "focus_areas_enum": list(FOCUS_AREAS),
        "focus_skill": focus_text,
        "output_schema_guide": {
            "items": [{
                "id": "与输入完全一致的 arXiv id",
                "focus_area": "严格命中 focus_areas_enum 中某项的精确名称，无关则填 'none'",
                "relevance": "high（直接核心相关）| medium（存在实质性关联）| low（与核心研究方向无关的外围文献）",
                "summary": "中文摘要：high/medium 写 100-160 字结构化精读（方法/数据→核心定量结果→与核心方向关联）；low 写 ≤55 字一句话核心速览",
                "keywords": ["最多3个具体物理过程、观测指标或天体子类术语"],
                "facilities": ["最多2个文中明确使用的望远镜、巡天、仪器或数值代码，如 JWST/NIRSpec、SPIRou、Gaia DR4、Bifrost；无则填 []"],
            }],
        },
        "rules": [
            "严格返回符合 schema 的 JSON 对象，根键为 'items'，不要输出 markdown 代码块",
            "必须覆盖输入中的每一篇论文，且 id 与输入一一对应",
            "严格遵守 focus_skill 边界：仅当系外行星论文涉及恒星磁场、磁活动干扰（RV/凌星）、高能辐射大气逃逸或星-行磁相互作用时才归入 '系外行星与恒星活动'，普通行星动力学/大气/形成论文应填 'none' 与 'low'；仅当双星论文聚焦光变或变星物理（食双星、椭球变星、心跳星、活动双星、激变变星、共生星、双星中的脉动变星等）时才归入 '双星变星'，不涉及光变或变星特征的致密天体双星或一般双星演化统计应填 'none' 与 'low'",
            "严守科学忠实度：准确保留原文的天体子类、样本范围、关键数值、否定结论与不确定性，不得将特定子类结论外推至更宽泛类别，不得把相关性、候选体或模型推断改写为因果、确认或直接观测",
            "中文表达自然流畅，避免生硬半英半中直译（例如保留完整的 'Sun-as-a-star' 或译为 '太阳整盘观测'，不要写 '太阳-as-a-star'）；无公认中文译名的专业术语可保留规范英文",
            "high/medium 摘要控制在 160 字以内，low 摘要控制在 55 字以内",
        ],
        "papers": compact,
    }

    return [
        {
            "role": "system",
            "content": "你是严谨的天体物理学术编辑助手，擅长精准区分科研主题边界并输出忠实、精炼的中文文献简报。",
        },
        {
            "role": "user",
            "content": json.dumps(prompt, ensure_ascii=False),
        },
    ]


def build_phase2_messages(
    papers: list[Paper],
    summaries_by_id: dict[str, PaperSummary],
    focus_text: str,
) -> list[dict[str, str]]:
    compact = []
    for idx, paper in enumerate(papers, start=1):
        sitem = summaries_by_id.get(paper.id)
        compact.append({
            "index": idx,
            "id": paper.id,
            "title": paper.title,
            "authors": paper.authors[:5],
            "focus_area": sitem.focus_area if sitem else "none",
            "relevance": sitem.relevance if sitem else "low",
            "summary": sitem.summary if sitem else "",
            "facilities": sitem.facilities if sitem else [],
            "primary_category": paper.primary_category,
            "categories": paper.categories,
        })

    prompt = {
        "task": "基于以下天体物理文献的分级摘要，生成当日全局概览、精选推荐列表及主题分组。",
        "focus_areas_enum": list(FOCUS_AREAS),
        "focus_skill": focus_text,
        "output_schema_guide": {
            "global_summary": "4-6句中文概览（约180-280字）：①当日整体态势（若出现集中数据发布如 Gaia DR4 专题须指出规模及其中与核心方向相关的亮点）；②核心研究方向命中分布与重要进展；③点名 1-2 篇最值得精读的论文及其贡献",
            "highlights": [{
                "id": "入选今日精选的论文 arXiv id（最多3篇，优先从 high/medium 中选取）",
                "why_it_matters": "一句简明推荐理由（35字以内），点明核心突破或与关注方向的直接契合点",
            }],
            "groups": [{
                "label": "主题组名（12字以内）；核心组必须使用 focus_areas_enum 中的精确名称",
                "intro": "该组一句话共同关注点（18字以内）",
                "is_focus": "true（属于核心关注方向）或 false（外围常规天文主题或大事件专题）",
                "indices": "[属于该组的文献 index 整数数组]",
            }],
        },
        "rules": [
            "严格返回符合 schema 的 JSON 对象，不要输出 markdown 代码块",
            "global_summary 中点名重点论文时，必须使用输入 authors 字段中提供的真实作者姓名指代，严禁虚构作者，严禁使用文献编号（如'文献3'）代替作者",
            "global_summary 中不要自行罗列索引列表（如 '重点方向：...[1,2,3]'），系统会自动渲染分类导航",
            "highlights 最多选 3 篇，按推荐优先级排序，且应涵盖 global_summary 点名的重点论文",
            "groups 必须不重不漏覆盖全部 1..N 篇输入文献；不要生成空组；不要人为按数量机械切分 '（一）'/'（二）'",
            "核心组（is_focus=true）必须严格对应 focus_areas_enum 名称与边界，严禁将 relevance=low 的无关文献混入核心组",
            "外围文献（is_focus=false）按物理宏主题合理归类（例如存在 ≥5 篇同源大发布时可单设专题组如 'Gaia DR4 专题'，其余可归入星系演化、AGN 与黑洞、恒星演化与非变星双星、系外行星与原行星盘、太阳系与空间天气等），仅无法归类时使用 '其他天文'",
            "保持科学严谨，不得扩大逐篇摘要中的限定条件、适用范围与不确定性",
        ],
        "papers": compact,
    }

    return [
        {
            "role": "system",
            "content": "你是严谨的天体物理学术编辑助手，负责编排每日文献简报的导读、精选推荐与主题目录。",
        },
        {
            "role": "user",
            "content": json.dumps(prompt, ensure_ascii=False),
        },
    ]
