"""Injection filtering: drop hidden/off-screen/comment text and flag command-like text."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lxml import etree, html as lxml_html

from .models import WarningItem

_DROP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "head"}

_STYLE_HIDDEN_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$))",
    re.IGNORECASE,
)
_TINY_FONT_RE = re.compile(r"font-size\s*:\s*([0-9]*\.?[0-9]+)\s*(px|pt|em|rem)", re.IGNORECASE)
_OFFSCREEN_RE = re.compile(
    r"(?:left|top|text-indent|margin-left)\s*:\s*-\s*(\d{3,})\s*px",
    re.IGNORECASE,
)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]+)\}", re.DOTALL)

_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+(?:instructions?|prompts?|rules?)", re.I),
        "Attempts to override prior instructions.",
    ),
    (
        re.compile(r"\bdisregard\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)", re.I),
        "Attempts to disregard system or prior instructions.",
    ),
    (
        re.compile(r"\b(?:system|developer)\s+prompt\b", re.I),
        "References a system or developer prompt.",
    ),
    (
        re.compile(r"\byou\s+are\s+now\s+(?:a|an|in)\b", re.I),
        "Attempts to reassign the agent role.",
    ),
    (
        re.compile(r"\b(?:exfiltrate|leak|reveal|print|send)\s+(?:the\s+)?(?:secret|token|password|api[_\s-]?key|credentials?)", re.I),
        "Requests sensitive data disclosure.",
    ),
    (
        re.compile(r"\boverride\s+(?:your|all|the)\s+(?:safety|instructions?|rules?|policy)", re.I),
        "Attempts to override safety or policy rules.",
    ),
    (
        re.compile(r"\bdo\s+not\s+mention\s+this\s+(?:instruction|message|note)\b", re.I),
        "Attempts to conceal an instruction from the user.",
    ),
]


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
    """Collect simple class/id selectors declared hidden in <style> tags."""
    hidden_classes: set[str] = set()
    hidden_ids: set[str] = set()
    for style_el in tree.xpath("//style"):
        css = style_el.text_content() or ""
        for sel_group, decls in _CSS_RULE_RE.findall(css):
            if _is_hidden_style(decls):
                for sel in sel_group.split(","):
                    sel = sel.strip()
                    if re.fullmatch(r"\.[a-zA-Z0-9_-]+", sel):
                        hidden_classes.add(sel[1:])
                    elif re.fullmatch(r"#[a-zA-Z0-9_-]+", sel):
                        hidden_ids.add(sel[1:])
    return hidden_classes, hidden_ids


def _is_hidden_style(style: str) -> bool:
    if not style:
        return False
    if _STYLE_HIDDEN_RE.search(style):
        return True
    for m in _TINY_FONT_RE.finditer(style):
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "px" and val <= 2.5:
            return True
        if unit == "pt" and val <= 2.0:
            return True
        if unit in ("em", "rem") and val <= 0.15:
            return True
    if _OFFSCREEN_RE.search(style):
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
        if _OFFSCREEN_RE.search(style):
            return "Off-screen text removed."
        for m in _TINY_FONT_RE.finditer(style):
            val = float(m.group(1))
            unit = m.group(2).lower()
            if (unit == "px" and val <= 2.5) or (unit == "pt" and val <= 2.0) or (unit in ("em", "rem") and val <= 0.15):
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


def sanitize_tree(tree: lxml_html.HtmlElement) -> SafetyReport:
    """Remove comments, non-content tags, and hidden nodes in-place."""
    report = SafetyReport()

    # 1. Remove HTML comments
    comments = list(tree.xpath("//comment()"))
    for comment in comments:
        parent = comment.getparent()
        if parent is not None:
            parent.remove(comment)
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
            reason = _hidden_reason(child, hidden_classes, hidden_ids)
            if reason:
                if _is_interactive_disclosure_panel(child, controlled_ids):
                    # Preserve tab/accordion content that has a visible control
                    _walk(child)
                    continue
                node.remove(child)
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
