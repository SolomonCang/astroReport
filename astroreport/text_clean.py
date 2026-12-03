from __future__ import annotations

import re
import unicodedata
from typing import Any

ARXIV_ID_RE = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]*/\d{7})", re.I)
VERSION_SUFFIX_RE = re.compile(r"v\d+$", re.I)

_ANNOUNCE_PREFIX_RE = re.compile(
    r"^(?:arXiv:\S+\s+)?Announce Type:\s*([\w-]+)\s*(?:Abstract:\s*)?",
    re.I,
)
_ABSTRACT_ONLY_PREFIX_RE = re.compile(r"^(?:arXiv:\S+\s+)?Abstract:\s*", re.I)

# LaTeX 重音命令 -> Unicode 组合重音符（覆盖欧洲天文作者高频姓名字符）
_TEX_ACCENT_MARKS: dict[str, str] = {
    "'": "\u0301",  # acute: \'e -> é
    "`": "\u0300",  # grave: \`a -> à
    "^": "\u0302",  # circumflex: \^o -> ô
    '"': "\u0308",  # umlaut/diaeresis: \"o -> ö
    "~": "\u0303",  # tilde: \~n -> ñ
    "=": "\u0304",  # macron: \=a -> ā
    ".": "\u0307",  # dot above: \.z -> ż
    "c": "\u0327",  # cedilla: \c{c} -> ç
    "v": "\u030c",  # caron: \v{s} -> š
    "u": "\u0306",  # breve: \u{g} -> ğ
    "H": "\u030b",  # double acute: \H{o} -> ő
    "r": "\u030a",  # ring above: \r{a} -> å
    "k": "\u0328",  # ogonek: \k{a} -> ą
    "d": "\u0323",  # dot below: \d{s} -> ṣ
    "b": "\u0331",  # bar below
}

_TEX_SPECIAL_LETTERS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\\(?:aa)\b\{\}|\\aa\b"), "å"),
    (re.compile(r"\\(?:AA)\b\{\}|\\AA\b"), "Å"),
    (re.compile(r"\\(?:ae)\b\{\}|\\ae\b"), "æ"),
    (re.compile(r"\\(?:AE)\b\{\}|\\AE\b"), "Æ"),
    (re.compile(r"\\(?:oe)\b\{\}|\\oe\b"), "œ"),
    (re.compile(r"\\(?:OE)\b\{\}|\\OE\b"), "Œ"),
    (re.compile(r"\\(?:ss)\b\{\}|\\ss\b"), "ß"),
    (re.compile(r"\{\\o\}|\\o(?![a-zA-Z])"), "ø"),
    (re.compile(r"\{\\O\}|\\O(?![a-zA-Z])"), "Ø"),
    (re.compile(r"\{\\l\}|\\l(?![a-zA-Z])"), "ł"),
    (re.compile(r"\{\\L\}|\\L(?![a-zA-Z])"), "Ł"),
    (re.compile(r"\{\\dj\}|\\dj(?![a-zA-Z])"), "đ"),
    (re.compile(r"\{\\DJ\}|\\DJ(?![a-zA-Z])"), "Đ"),
]

# 匹配 {\'e}, \'{e}, \'e, \'{\i}, \v{s}, \c{c}, \c c 等形式
_TEX_SYMBOL_ACCENT_RE = re.compile(
    r"\{?\\(['`^\"~=.])(?:\{\\?([ijIJ]|[A-Za-z])\}|\\([ij])|([A-Za-z]))\}?"
)
_TEX_LETTER_ACCENT_RE = re.compile(
    r"\{?\\([cvuHrkdb])(?:\{\\?([ijIJ]|[A-Za-z])\}|\s+([A-Za-z]))\}?"
)

# 天体物理高频 LaTeX 符号 -> 可读 Unicode（用于邮件 HTML）
_ASTRO_LATEX_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"M_\{?\\odot\}?"), "M⊙"),
    (re.compile(r"R_\{?\\odot\}?"), "R⊙"),
    (re.compile(r"L_\{?\\odot\}?"), "L⊙"),
    (re.compile(r"Z_\{?\\odot\}?"), "Z⊙"),
    (re.compile(r"M_\{?\\star\}?|M_\*"), "M★"),
    (re.compile(r"R_\{?\\star\}?|R_\*"), "R★"),
    (re.compile(r"T_\{?\\mathrm\{eff\}\}?|T_\{?\\text\{eff\}\}?|T_\{?eff\}?"), "T_eff"),
    (re.compile(r"M_\{?\\oplus\}?"), "M⊕"),
    (re.compile(r"R_\{?\\oplus\}?"), "R⊕"),
    (re.compile(r"\\odot(?![A-Za-z])"), "⊙"),
    (re.compile(r"\\oplus(?![A-Za-z])"), "⊕"),
    (re.compile(r"\\star(?![A-Za-z])"), "★"),
    (re.compile(r"\\lesssim(?![A-Za-z])|\\la(?![A-Za-z])"), "≲"),
    (re.compile(r"\\gtrsim(?![A-Za-z])|\\ga(?![A-Za-z])"), "≳"),
    (re.compile(r"\\simeq(?![A-Za-z])"), "≃"),
    (re.compile(r"\\approx(?![A-Za-z])"), "≈"),
    (re.compile(r"\\sim(?![A-Za-z])"), "∼"),
    (re.compile(r"\\leq(?![A-Za-z])|\\le(?![A-Za-z])"), "≤"),
    (re.compile(r"\\geq(?![A-Za-z])|\\ge(?![A-Za-z])"), "≥"),
    (re.compile(r"\\ll(?![A-Za-z])"), "≪"),
    (re.compile(r"\\gg(?![A-Za-z])"), "≫"),
    (re.compile(r"\\neq(?![A-Za-z])|\\ne(?![A-Za-z])"), "≠"),
    (re.compile(r"\\pm(?![A-Za-z])"), "±"),
    (re.compile(r"\\mp(?![A-Za-z])"), "∓"),
    (re.compile(r"\\times(?![A-Za-z])"), "×"),
    (re.compile(r"\\cdot(?![A-Za-z])"), "·"),
    (re.compile(r"\\propto(?![A-Za-z])"), "∝"),
    (re.compile(r"\\infty(?![A-Za-z])"), "∞"),
    (re.compile(r"\\rightarrow(?![A-Za-z])|\\to(?![A-Za-z])"), "→"),
    (re.compile(r"\\leftarrow(?![A-Za-z])"), "←"),
    (re.compile(r"\\leftrightarrow(?![A-Za-z])"), "↔"),
    (re.compile(r"\\degree(?![A-Za-z])|\^\{\\circ\}|\^\\circ|\\circ(?![A-Za-z])"), "°"),
    (re.compile(r"\\prime(?![A-Za-z])"), "′"),
    (re.compile(r"\\alpha(?![A-Za-z])"), "α"),
    (re.compile(r"\\beta(?![A-Za-z])"), "β"),
    (re.compile(r"\\gamma(?![A-Za-z])"), "γ"),
    (re.compile(r"\\delta(?![A-Za-z])"), "δ"),
    (re.compile(r"\\epsilon(?![A-Za-z])|\\varepsilon(?![A-Za-z])"), "ε"),
    (re.compile(r"\\zeta(?![A-Za-z])"), "ζ"),
    (re.compile(r"\\eta(?![A-Za-z])"), "η"),
    (re.compile(r"\\theta(?![A-Za-z])|\\vartheta(?![A-Za-z])"), "θ"),
    (re.compile(r"\\kappa(?![A-Za-z])"), "κ"),
    (re.compile(r"\\lambda(?![A-Za-z])"), "λ"),
    (re.compile(r"\\mu(?![A-Za-z])"), "μ"),
    (re.compile(r"\\nu(?![A-Za-z])"), "ν"),
    (re.compile(r"\\xi(?![A-Za-z])"), "ξ"),
    (re.compile(r"\\pi(?![A-Za-z])"), "π"),
    (re.compile(r"\\rho(?![A-Za-z])"), "ρ"),
    (re.compile(r"\\sigma(?![A-Za-z])"), "σ"),
    (re.compile(r"\\tau(?![A-Za-z])"), "τ"),
    (re.compile(r"\\phi(?![A-Za-z])|\\varphi(?![A-Za-z])"), "φ"),
    (re.compile(r"\\chi(?![A-Za-z])"), "χ"),
    (re.compile(r"\\psi(?![A-Za-z])"), "ψ"),
    (re.compile(r"\\omega(?![A-Za-z])"), "ω"),
    (re.compile(r"\\Gamma(?![A-Za-z])"), "Γ"),
    (re.compile(r"\\Delta(?![A-Za-z])"), "Δ"),
    (re.compile(r"\\Theta(?![A-Za-z])"), "Θ"),
    (re.compile(r"\\Lambda(?![A-Za-z])"), "Λ"),
    (re.compile(r"\\Sigma(?![A-Za-z])"), "Σ"),
    (re.compile(r"\\Phi(?![A-Za-z])"), "Φ"),
    (re.compile(r"\\Psi(?![A-Za-z])"), "Ψ"),
    (re.compile(r"\\Omega(?![A-Za-z])"), "Ω"),
]

_SUPERSCRIPT_MAP = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_MATH_WRAPPER_RE = re.compile(r"\\(?:mathrm|text|textrm|rm|bf|mathbf|mathit|it|sf|cal)\{([^{}]+)\}")
_MATH_FUNC_RE = re.compile(r"\\(log|ln|sin|cos|tan|exp|max|min|deg)(?![A-Za-z])")
_MATH_SPACE_RE = re.compile(r"\\[,;:! ]")
_SUPERSCRIPT_RE = re.compile(r"\^\{([0-9+\-]+)\}|\^([0-9])")
_INLINE_MATH_RE = re.compile(r"\$([^$]+)\$")


def normalize_arxiv_id(value: str) -> str:
    """将任意 arXiv URL / OAI / 带版本号标识符统一归一为裸 ID（如 2612.02520）。"""
    text = str(value or "").strip().rstrip("/")
    if not text:
        return ""
    for marker in ("oai:arXiv.org:", "/abs/", "/pdf/"):
        if marker in text:
            text = text.split(marker, 1)[1]
            break
    text = text.removeprefix("arXiv:").removeprefix("arxiv:")
    text = text.split("?", 1)[0].split("#", 1)[0]
    if text.endswith(".pdf"):
        text = text[:-4]
    text = VERSION_SUFFIX_RE.sub("", text)
    return text.strip()


def paper_key(paper: Any) -> str:
    """从 Paper 对象或 dict 中提取统一的 arXiv 裸 ID。"""
    if hasattr(paper, "id"):
        for attr in ("id", "link", "pdf_link"):
            key = normalize_arxiv_id(getattr(paper, attr, ""))
            if key:
                return key
        return ""
    if isinstance(paper, dict):
        for field_name in ("id", "link", "pdf_link"):
            key = normalize_arxiv_id(str(paper.get(field_name, "")))
            if key:
                return key
    return ""


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\r", " ").replace("\n", " ")).strip()


def clean_abstract_and_type(text: str) -> tuple[str, str]:
    """清理摘要前缀并提取 Announce Type（若存在）。"""
    cleaned = (text or "").strip()
    announce_type = ""
    match = _ANNOUNCE_PREFIX_RE.match(cleaned)
    if match:
        announce_type = match.group(1).strip().lower()
        cleaned = cleaned[match.end():]
    else:
        cleaned = _ABSTRACT_ONLY_PREFIX_RE.sub("", cleaned)
    cleaned = normalize_whitespace(cleaned)
    return cleaned, announce_type


def decode_tex_accents(text: str) -> str:
    """将作者姓名和标题中的常见 TeX 重音转义转为规范 Unicode（NFC）。"""
    if not text or ("\\" not in text and "~" not in text):
        return text

    def _replace_symbol(match: re.Match[str]) -> str:
        cmd = match.group(1)
        letter = match.group(2) or match.group(3) or match.group(4) or ""
        mark = _TEX_ACCENT_MARKS.get(cmd)
        if not mark or not letter:
            return match.group(0)
        return unicodedata.normalize("NFC", letter + mark)

    def _replace_letter(match: re.Match[str]) -> str:
        cmd = match.group(1)
        letter = match.group(2) or match.group(3) or ""
        mark = _TEX_ACCENT_MARKS.get(cmd)
        if not mark or not letter:
            return match.group(0)
        return unicodedata.normalize("NFC", letter + mark)

    out = text
    out = _TEX_SYMBOL_ACCENT_RE.sub(_replace_symbol, out)
    out = _TEX_LETTER_ACCENT_RE.sub(_replace_letter, out)
    for pattern, repl in _TEX_SPECIAL_LETTERS:
        out = pattern.sub(repl, out)
    return out


def _split_top_level_commas(text: str) -> list[str]:
    """仅在括号深度为 0 时按逗号切分，避免把括号内机构地址的逗号误切为新作者。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def parse_rss_authors(authors_text: str) -> tuple[list[str], str]:
    """解析 arXiv RSS dc:creator 字段，返回 (干净作者列表, 第一作者单位)。"""
    if not authors_text or not authors_text.strip():
        return [], ""

    raw_items = _split_top_level_commas(authors_text)
    authors: list[str] = []
    first_affiliation = ""

    for idx, raw_item in enumerate(raw_items):
        token = normalize_whitespace(decode_tex_accents(raw_item))
        if not token:
            continue

        # 提取末尾括号中的单位（若有），保持作者名整洁
        affil = ""
        m = re.match(r"^([^()]+?)\s*\((.+)\)\s*$", token)
        if m:
            name = m.group(1).strip()
            affil = m.group(2).strip()
        else:
            name = token

        if name:
            authors.append(name)
        if idx == 0 and affil and not affil.lower().startswith("on behalf of"):
            first_affiliation = affil

    return authors, first_affiliation


def format_authors_parts(authors: list[str], max_authors: int = 4) -> tuple[str, str, int]:
    """拆分为 (首作者, 其余展示作者, 总作者数)，便于模板突出首作者并规范标注 et al.。"""
    clean = [normalize_whitespace(decode_tex_accents(a)) for a in authors if str(a).strip()]
    total = len(clean)
    if total == 0:
        return "Unknown", "", 0
    first = clean[0]
    if total == 1:
        return first, "", 1
    shown_rest = clean[1:max_authors]
    rest_text = ", ".join(shown_rest)
    if total > max_authors:
        rest_text = f"{rest_text} et al." if rest_text else "et al."
    return first, rest_text, total


def format_authors_string(authors: list[str], max_authors: int = 5) -> str:
    first, rest, total = format_authors_parts(authors, max_authors=max_authors)
    if total == 0:
        return "Unknown"
    if not rest:
        return first
    if rest == "et al.":
        return f"{first} et al."
    return f"{first}, {rest}"


def _convert_math_expr(expr: str) -> str:
    s = expr
    # 解包 \mathrm{...} / \text{...}
    for _ in range(3):
        updated = _MATH_WRAPPER_RE.sub(r"\1", s)
        if updated == s:
            break
        s = updated
    s = _MATH_FUNC_RE.sub(r"\1", s)
    s = _MATH_SPACE_RE.sub(" ", s)
    for pattern, repl in _ASTRO_LATEX_REPLACEMENTS:
        s = pattern.sub(repl, s)
    s = _SUPERSCRIPT_RE.sub(lambda m: (m.group(1) or m.group(2)).translate(_SUPERSCRIPT_MAP), s)
    # 清理残余大括号，如 _{10} -> _10 或 {(M★/M⊙)} -> (M★/M⊙)
    s = re.sub(r"_\{([^{}]+)\}", r"_\1", s)
    s = s.replace("{", "").replace("}", "")
    return normalize_whitespace(s)


def latex_to_unicode(text: str) -> str:
    """将标题或摘要中的行内 LaTeX 公式与 TeX 重音转换为邮件友好的可读 Unicode。"""
    if not text:
        return ""
    out = decode_tex_accents(text)
    out = _INLINE_MATH_RE.sub(lambda m: _convert_math_expr(m.group(1)), out)
    # 清理 arXiv 摘要偶发的孤立闭合花括号（如 "observational tests.}"）
    out = re.sub(r"(?<!\{)\}", "", out)
    return normalize_whitespace(out)
