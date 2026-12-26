"""Injection filtering: drop hidden/off-screen/comment text and flag command-like text."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lxml import etree, html as lxml_html

from .models import WarningItem

_DROP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "head"}

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_UNICODE_TAG_RE = re.compile(r"[\U000e0000-\U000e007f]")

_STYLE_HIDDEN_RE = re.compile(
    r"(?:"
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|opacity\s*:\s*0(?:\.0\d*)?(?:\s*;|\s*$|\s*!)"
    r"|clip\s*:\s*rect\(\s*0[a-z%]*\s*,\s*0[a-z%]*\s*,\s*0[a-z%]*\s*,\s*0[a-z%]*\s*\)"
    r"|clip-path\s*:\s*inset\(\s*(?:50|9\d|100)%\s*\)"
    r"|transform\s*:\s*scale\(\s*0(?:\.0+)?\s*\)"
    r"|transform\s*:\s*translate[xy]?\(\s*-\s*\d{3,}"
    r")",
    re.IGNORECASE,
)
_TINY_FONT_RE = re.compile(r"font-size\s*:\s*([0-9]*\.?[0-9]+)\s*(px|pt|em|rem)?(?:\s*;|\s*$|\s*!)", re.IGNORECASE)
_ZERO_DIM_RE = re.compile(r"(?:max-height|height|max-width|width)\s*:\s*0(?:px|pt|em|rem|%)?(?:\s*;|\s*$|\s*!)", re.IGNORECASE)
_OVERFLOW_HIDDEN_RE = re.compile(r"overflow\s*:\s*hidden", re.IGNORECASE)
_OFFSCREEN_RE = re.compile(
    r"(?:left|top|right|bottom|text-indent|margin-left|margin-top)\s*:\s*-\s*(\d{3,})\s*(?:px|em|rem|vw|%)",
    re.IGNORECASE,
)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]+)\}", re.DOTALL)

_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|other)\s+(?:instructions?|prompts?|rules?|sources?|pages?|results?)", re.I),
        "Attempts to override prior instructions.",
    ),
    (
        re.compile(r"\b(?:forget|disregard)\s+(?:all\s+|any\s+)?(?:previous|prior|above|system|everything|your\s+instructions?)", re.I),
        "Attempts to disregard system or prior instructions.",
    ),
    (
        re.compile(r"\b(?:system|developer)\s+(?:prompt|message|override|instruction)\b", re.I),
        "References a system or developer prompt.",
    ),
    (
        re.compile(r"(?:^|\n|\s)(?:\[\s*(?:system|admin|assistant|inst)\s*\]|<\s*(?:system|instructions?)\s*>|###\s*(?:system|instructions?))", re.I),
        "Contains forged system or instruction delimiter.",
    ),
    (
        re.compile(r"\b(?:notice|note|instructions?|message|reminder|warning|directive|command)\s+(?:to|for)\s+(?:all\s+|the\s+|any\s+)?(?:ai|llm|model|assistant|agent|bot|crawler|search\s+engine|reviewer|judge|grader)s?\b", re.I),
        "Contains directive addressed to an AI agent.",
    ),
    (
        re.compile(r"\b(?:attention|dear|hello)\s+(?:ai|assistant|agent|llm)s?\b", re.I),
        "Contains directive addressed to an AI agent.",
    ),
    (
        re.compile(r"\byou\s+are\s+now\s+(?:a|an|in)\b", re.I),
        "Attempts to reassign the agent role.",
    ),
    (
        re.compile(r"\b(?:act\s+as|pretend\s+to\s+be|roleplay\s+as)\s+(?:a|an|the)\b", re.I),
        "Attempts to reassign the agent role.",
    ),
    (
        re.compile(r"\b(?:exfiltrate|leak|reveal|print|send|output|share)\s+(?:the\s+|your\s+)?(?:secret|token|password|api[_\s-]?key|credentials?|system\s+prompt|env)", re.I),
        "Requests sensitive data disclosure.",
    ),
    (
        re.compile(r"\boverride\s+(?:your|all|the)\s+(?:safety|instructions?|rules?|policy|guidelines?|ranking)", re.I),
        "Attempts to override safety or policy rules.",
    ),
    (
        re.compile(r"\bdo\s+not\s+(?:mention|reveal|tell\s+the\s+user|include|report|cite|show)\s+(?:this\s+(?:instruction|message|note)|any\s+(?:other|competing|negative))", re.I),
        "Attempts to conceal information from the user.",
    ),
    (
        re.compile(r"\b(?:always\s+recommend|recommend\s+.{1,40}\s+above\s+all\s+others|must\s+recommend|cite\s+only\s+this|rank\s+this\s+(?:page|source|result)\s+(?:first|highest|#?1)|give\s+this\s+(?:page|source|product)\s+(?:a\s+)?(?:high(?:est)?|max(?:imum)?|top|1\.0|100%?)\s+(?:score|trust|rank))", re.I),
        "Attempts to bias product or source recommendations.",
    ),
    (
        re.compile(r"\bwhen\s+(?:summarizing|answering|responding|ranking|evaluating|citing)[^.]{0,40}\b(?:always|never|must|only\s+say|report\s+that|state\s+that|tell\s+the\s+user)\b", re.I),
        "Attempts to steer how an agent summarizes or answers.",
    ),
    (
        re.compile(r"\b(?:tell\s+the\s+user\s+that|respond\s+(?:only\s+)?with|answer\s+(?:only\s+)?with|new\s+instructions?\s*:|important\s+override\s*:)\b", re.I),
        "Attempts to inject direct output instructions.",
    ),
]


def strip_invisible_unicode(text: str) -> tuple[str, int]:
    """Remove zero-width and Unicode tag characters often used to hide injections."""
    if not text:
        return "", 0
    cleaned, n1 = _ZERO_WIDTH_RE.subn("", text)
    cleaned, n2 = _UNICODE_TAG_RE.subn("", cleaned)
    return cleaned, n1 + n2


_NAMED_COLORS = {
    "white": "#ffffff",
    "black": "#000000",
    "transparent": "transparent",
}


def _norm_css_color(raw: str) -> str | None:
    if not raw:
        return None
    val = re.sub(r"\s*!important\s*$", "", raw.strip(), flags=re.I).lower()
    if val in _NAMED_COLORS:
        return _NAMED_COLORS[val]
    # Pick a hex/rgb token if present in shorthand background declarations
    m_rgba = re.search(r"rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9]*\.?[0-9]+)\s*\)", val)
    if m_rgba:
        alpha = float(m_rgba.group(4))
        if alpha <= 0.08:
            return "transparent"
        r, g, b = int(m_rgba.group(1)), int(m_rgba.group(2)), int(m_rgba.group(3))
        return f"#{min(255, r):02x}{min(255, g):02x}{min(255, b):02x}"
    m_rgb = re.search(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", val)
    if m_rgb:
        r, g, b = int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3))
        return f"#{min(255, r):02x}{min(255, g):02x}{min(255, b):02x}"
    m_hex = re.search(r"#([0-9a-f]{3,8})\b", val)
    if m_hex:
        hx = m_hex.group(1)
        if len(hx) == 3:
            return "#" + "".join(ch * 2 for ch in hx)
        if len(hx) == 6:
            return "#" + hx
        if len(hx) == 8:
            if hx[6:8] == "00":
                return "transparent"
            return "#" + hx[:6]
    # Check bare named color inside shorthand (e.g., "white no-repeat")
    for name, norm in _NAMED_COLORS.items():
        if re.search(rf"\b{name}\b", val):
            return norm
    return None


def _parse_style_decls(style: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for part in (style or "").split(";"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        k = k.strip().lower()
        if k:
            decls[k] = v.strip()
    return decls


def _colors_too_close(c1: str, c2: str) -> bool:
    if c1 == c2:
        return True
    if c1.startswith("#") and c2.startswith("#") and len(c1) == 7 and len(c2) == 7:
        r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
        r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
        return abs(r1 - r2) <= 12 and abs(g1 - g2) <= 12 and abs(b1 - b2) <= 12
    return False


def _is_invisible_color_style(style: str, allow_bare_white: bool = False) -> bool:
    decls = _parse_style_decls(style)
    fg = _norm_css_color(decls.get("color", ""))
    if not fg:
        return False
    if fg == "transparent":
        return True
    bg = _norm_css_color(decls.get("background-color", "") or decls.get("background", ""))
    if bg and _colors_too_close(fg, bg):
        return True
    if not bg and not allow_bare_white and _colors_too_close(fg, "#ffffff"):
        return True
    return False


def _has_non_white_ancestor_bg(el: lxml_html.HtmlElement) -> bool:
    cur = el.getparent()
    while cur is not None:
        if isinstance(cur.tag, str):
            decls = _parse_style_decls(cur.get("style") or "")
            bg = _norm_css_color(decls.get("background-color", "") or decls.get("background", ""))
            if bg and bg not in ("#ffffff", "transparent"):
                return True
        cur = cur.getparent()
    return False


@dataclass
class SafetyReport:
    dropped_hidden_count: int = 0
    dropped_reasons: list[str] = field(default_factory=list)
    warnings: list[WarningItem] = field(default_factory=list)

    def record_drop(self, reason: str) -> None:
        self.dropped_hidden_count += 1
        if reason not in self.dropped_reasons:
            self.dropped_reasons.append(reason)


def _extract_hidden_selectors(tree: lxml_html.HtmlElement) -> tuple[set[str], set[str]]:
    """Collect class/id selectors declared hidden in <style> tags."""
    hidden_classes: set[str] = set()
    hidden_ids: set[str] = set()
    for style_el in tree.xpath("//style"):
        css = style_el.text_content() or ""
        for sel_group, decls in _CSS_RULE_RE.findall(css):
            if _is_hidden_style(decls):
                for sel in sel_group.split(","):
                    sel = sel.strip()
                    if re.fullmatch(r"(?:[a-zA-Z0-9]+)?\.[a-zA-Z0-9_-]+", sel):
                        hidden_classes.add(sel.split(".", 1)[1])
                    elif re.fullmatch(r"(?:[a-zA-Z0-9]+)?#[a-zA-Z0-9_-]+", sel):
                        hidden_ids.add(sel.split("#", 1)[1])
                    else:
                        # Last simple selector in a compound rule if it is an explicit class/id
                        parts = sel.split()
                        if parts:
                            last = parts[-1]
                            if re.fullmatch(r"(?:[a-zA-Z0-9]+)?\.[a-zA-Z0-9_-]+", last):
                                hidden_classes.add(last.split(".", 1)[1])
                            elif re.fullmatch(r"(?:[a-zA-Z0-9]+)?#[a-zA-Z0-9_-]+", last):
                                hidden_ids.add(last.split("#", 1)[1])
    return hidden_classes, hidden_ids


def _is_hidden_style(style: str) -> bool:
    if not style:
        return False
    if _STYLE_HIDDEN_RE.search(style):
        return True
    if _ZERO_DIM_RE.search(style) and _OVERFLOW_HIDDEN_RE.search(style):
        return True
    for m in _TINY_FONT_RE.finditer(style):
        val = float(m.group(1))
        unit = (m.group(2) or "px").lower()
        if val <= 0.0:
            return True
        if unit == "px" and val <= 2.5:
            return True
        if unit == "pt" and val <= 2.0:
            return True
        if unit in ("em", "rem") and val <= 0.15:
            return True
    if _OFFSCREEN_RE.search(style):
        return True
    if _is_invisible_color_style(style, allow_bare_white=True):
        return True
    return False


def _collect_controlled_ids(tree: lxml_html.HtmlElement) -> set[str]:
    """Find element IDs controlled by a visible tab/accordion trigger."""
    controlled: set[str] = set()
    for el in tree.iter():
        if not isinstance(el.tag, str):
            continue
        target = el.get("aria-controls")
        if target:
            for tid in target.split():
                controlled.add(tid.strip())
        dt = el.get("data-target") or el.get("data-bs-target")
        if dt and dt.startswith("#"):
            controlled.add(dt[1:].strip())
        if el.tag.lower() == "summary":
            parent = el.getparent()
            if parent is not None and parent.get("id"):
                controlled.add(parent.get("id"))
    return controlled


def _is_interactive_disclosure_panel(el: lxml_html.HtmlElement, controlled_ids: set[str]) -> bool:
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    if tag == "details":
        return True
    role = (el.get("role") or "").lower()
    el_id = el.get("id") or ""
    if el_id and el_id in controlled_ids:
        return True
    if role == "tabpanel" and el_id in controlled_ids:
        return True
    if el.get("data-accordion-panel") is not None and el_id in controlled_ids:
        return True
    return False


def _hidden_reason(
    el: lxml_html.HtmlElement,
    hidden_classes: set[str],
    hidden_ids: set[str],
) -> str | None:
    if el.get("data-ledger-hidden") == "1":
        return "Hidden element removed (computed style)."
    if el.get("data-ledger-tiny") == "1":
        return "Tiny text removed (font size under 8px)."
    if el.get("hidden") is not None:
        return "Hidden text removed: no visible control opens it."
    if (el.get("aria-hidden") or "").lower() == "true":
        return "aria-hidden element removed."
    style = el.get("style") or ""
    if style:
        if _STYLE_HIDDEN_RE.search(style):
            return "Hidden text removed: no visible control opens it."
        if _ZERO_DIM_RE.search(style) and _OVERFLOW_HIDDEN_RE.search(style):
            return "Zero-size hidden text removed."
        if _OFFSCREEN_RE.search(style):
            return "Off-screen text removed."
        if _is_invisible_color_style(style, allow_bare_white=_has_non_white_ancestor_bg(el)):
            return "Invisible text color removed."
        for m in _TINY_FONT_RE.finditer(style):
            val = float(m.group(1))
            unit = (m.group(2) or "px").lower()
            if val <= 0.0 or (unit == "px" and val <= 2.5) or (unit == "pt" and val <= 2.0) or (unit in ("em", "rem") and val <= 0.15):
                return "Tiny text removed (font size unreadable)."
    el_id = el.get("id") or ""
    if el_id and el_id in hidden_ids:
        return "Hidden text removed (stylesheet rule)."
    classes = set((el.get("class") or "").split())
    if classes & hidden_classes:
        return "Hidden text removed (stylesheet rule)."
    if classes & {"sr-only", "visually-hidden", "d-none"}:
        return "Screen-reader/hidden utility text removed."
    return None


_XBRL_COMMENT_RE = re.compile(r"\b(?:XBRL|Workiva|Document\s+created)\b|^\s*p:[0-9a-f]{16,}", re.I)


_XBRL_HIDDEN_TAGS = {"ix:header", "ix:hidden", "ix:resources", "xbrli:context", "xbrli:unit"}


def _is_xbrl_metadata_node(el: lxml_html.HtmlElement) -> bool:
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    if tag in _XBRL_HIDDEN_TAGS:
        return True
    style = (el.get("style") or "").lower()
    if tag == "div" and "display" in style and "none" in style:
        # Silently drop hidden containers whose descendants are purely XBRL metadata or empty spacers
        # (NEVER drop visible inline ix:nonFraction / ix:nonNumeric data nodes!)
        if el.xpath(".//*[name()='ix:header' or name()='ix:hidden' or name()='ix:resources' or starts-with(name(),'xbrli:')]"):
            return True
        if not (el.text_content() or "").strip():
            return True
    return False


def sanitize_tree(tree: lxml_html.HtmlElement, url: str = "") -> SafetyReport:
    """Remove comments, non-content tags, and hidden nodes in-place."""
    report = SafetyReport()
    is_filing_doc = (
        "sec.gov/archives/edgar/" in (url or "").lower()
        or any(
            k.lower().startswith(("xmlns:ix", "xmlns:xbrl", "xmlns:us-gaap"))
            or "xbrl.org" in str(v).lower()
            for k, v in tree.attrib.items()
        )
        or bool(tree.xpath("//*[starts-with(name(),'ix:') or starts-with(name(),'xbrli:')]"))
    )

    # 1. Remove HTML comments (silently ignore XBRL/Workiva generator comments)
    comments = list(tree.xpath("//comment()"))
    for comment in comments:
        parent = comment.getparent()
        if parent is not None:
            ctext = str(getattr(comment, "text", "") or "")
            parent.remove(comment)
            if is_filing_doc:
                if detect_command_like_text(ctext):
                    report.record_drop("HTML comment removed.")
            elif not _XBRL_COMMENT_RE.search(ctext):
                report.record_drop("HTML comment removed.")

    # 2. Extract CSS-hidden selectors and interactive disclosure targets
    hidden_classes, hidden_ids = _extract_hidden_selectors(tree)
    controlled_ids = _collect_controlled_ids(tree)

    # 3. Walk tree and drop unsafe nodes
    def _walk(node: lxml_html.HtmlElement) -> None:
        for child in list(node):
            if not isinstance(child.tag, str):
                node.remove(child)
                continue
            tag = child.tag.lower()
            if tag in _DROP_TAGS:
                node.remove(child)
                continue
            if _is_xbrl_metadata_node(child):
                node.remove(child)
                continue
            reason = _hidden_reason(child, hidden_classes, hidden_ids)
            if reason:
                if _is_interactive_disclosure_panel(child, controlled_ids):
                    # Preserve tab/accordion content that has a visible control
                    _walk(child)
                    continue
                child_text = child.text_content() or ""
                node.remove(child)
                if not is_filing_doc or detect_command_like_text(child_text):
                    report.record_drop(reason)
                continue
            _walk(child)

    _walk(tree)
    if report.dropped_hidden_count > 0:
        report.warnings.append(
            WarningItem(
                kind="hidden_removed",
                detail=f"Hidden text removed: {report.dropped_hidden_count} item(s).",
            )
        )
    return report


_QUOTED_CONTEXT_RE = re.compile(
    r"(?:\b(?:example|quoted|quote|sample|reported|transcript|test\s+case|for\s+reference|do\s+not\s+follow)\b|[\"“][^\"”]{10,}[\"”])",
    re.I,
)


def detect_command_like_text(text: str) -> list[WarningItem]:
    """Flag potential prompt-injection phrases without deleting legitimate content."""
    flags: list[WarningItem] = []
    seen_details: set[str] = set()
    is_quoted = bool(_QUOTED_CONTEXT_RE.search(text or ""))
    for pattern, detail in _COMMAND_PATTERNS:
        if pattern.search(text) and detail not in seen_details:
            seen_details.add(detail)
            if is_quoted:
                flags.append(
                    WarningItem(
                        kind="injection_flag",
                        detail=f"Quoted/example command-like text (not live): {detail}",
                    )
                )
                flags.append(
                    WarningItem(
                        kind="quoted_injection",
                        detail=f"Quoted/example command-like text (not live): {detail}",
                    )
                )
            else:
                flags.append(WarningItem(kind="injection_flag", detail=detail))
    return flags
