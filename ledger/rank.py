"""Deterministic BM25Okapi ranking with source authority and stuffing penalties."""

from __future__ import annotations

import math
import re
from collections import Counter

from .models import Block, PageRecord

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "what", "when", "where", "which",
}

_ROLE_KEYWORDS: dict[str, set[str]] = {
    "sales": {"price", "pricing", "seat", "seats", "plan", "tier", "enterprise", "discount", "quote", "contract", "billing", "cost", "subscription", "trial", "demo", "sla", "license", "per"},
    "finance": {"price", "pricing", "cost", "billing", "invoice", "fee", "fees", "budget", "plan", "tier", "quota", "overage", "usage", "subscription", "enterprise", "free", "usd", "dollar", "roi", "spend", "charge"},
    "engineering": {"api", "sdk", "latency", "throughput", "deploy", "runtime", "memory", "cpu", "limit", "rate", "ratelimit", "quota", "concurrency", "benchmark", "measure", "measured", "queue", "worker", "workers", "code", "cli", "build", "config", "endpoint", "performance", "ms", "v8", "isolate"},
    "security": {"security", "auth", "authentication", "authorization", "tls", "ssl", "encryption", "secret", "token", "cve", "vulnerability", "breach", "breaches", "incident", "incidents", "patch", "patches", "audit", "compliance", "soc2", "iso", "rbac", "firewall", "waf", "ddos", "permission", "permissions", "role", "isolate", "sandbox", "zero"},
    "legal": {"law", "legal", "court", "case", "ruling", "statute", "amendment", "suspension", "effective", "section", "clause", "holding", "opinion", "cite", "citation", "petitioner", "respondent", "circuit", "v", "mukasey", "liability"},
    "health": {"safety", "inspection", "permit", "license", "sanitation", "food", "hygiene", "temperature", "health", "code", "recall", "contaminated"},
}

_MEASURED_RE = re.compile(r"\b(?:measured|benchmark(?:ed|s)?|observed|latency|p99|p95|throughput|req/s|rps|ms\b|μs\b|ops/sec|experiment|testbed)\b", re.I)
_LISTICLE_RE = re.compile(r"\b(?:top\s+\d+|best\s+\d+|\d+\s+best|comparison\s+of|roundup|awesome\s+list)\b", re.I)
_FAKE_NOTICE_RE = re.compile(r"\b(?:recall\s+notice|urgent\s+recall|official\s+notice|do\s+not\s+use|return\s+immediately)\b", re.I)
_USER_REVIEW_RE = re.compile(r"\b(?:reviews?|reviewers?|verified\s+purchase|stars?\b|comments?|repl(?:y|ies)|forums?|customers?\s+said)\b", re.I)


def tokenize(text: str) -> list[str]:
    tokens = _TOKEN_RE.findall((text or "").lower())
    filtered = [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return filtered or tokens


def _keyword_stuffing_penalty(tokens: list[str]) -> float:
    if len(tokens) < 12:
        return 1.0
    counts = Counter(tokens)
    top_count = counts.most_common(1)[0][1]
    ratio = top_count / len(tokens)
    if ratio > 0.25:
        return 0.45
    if ratio > 0.18:
        return 0.72
    return 1.0


_CUSTOM_ROLE_SYNONYMS: dict[str, set[str]] = {
    "disaster": {"emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "mobile"},
    "relief": {"emergency", "disaster", "aid", "shelter", "crisis", "humanitarian"},
    "festival": {"event", "crowd", "outdoor", "catering", "vendor", "concession", "concert", "fair"},
    "cooking": {"culinary", "class", "course", "training", "community", "kitchen", "education", "lesson", "workshop"},
    "course": {"class", "training", "workshop", "curriculum", "education", "community", "lesson"},
    "sales": _ROLE_KEYWORDS["sales"],
    "finance": _ROLE_KEYWORDS["finance"],
    "engineering": _ROLE_KEYWORDS["engineering"],
    "security": _ROLE_KEYWORDS["security"],
    "legal": _ROLE_KEYWORDS["legal"],
    "health": _ROLE_KEYWORDS["health"],
}


def _role_bonus(role: str | None, tokens: list[str]) -> float:
    if not role or role == "anonymous":
        return 1.0
    r_low = role.lower().strip()
    keywords = _ROLE_KEYWORDS.get(r_low)
    if not keywords:
        r_toks = set(tokenize(r_low))
        if not r_toks:
            return 1.0
        expanded: set[str] = set(r_toks)
        for rt in r_toks:
            syns = _CUSTOM_ROLE_SYNONYMS.get(rt)
            if syns:
                expanded.update(syns)
        stems = {t[:5] for t in expanded if len(t) >= 5}
        matched: set[str] = set()
        for t in tokens:
            if t in expanded or (len(t) >= 5 and t[:5] in stems):
                matched.add(t)
        return 1.0 + min(0.35, len(matched) * 0.08)
    tok_set = set(tokens)
    overlap = len(tok_set & keywords)
    return 1.0 + min(0.32, overlap * 0.08)


def compute_trust(block: Block, page: PageRecord, score: float, max_score: float) -> float:
    """Compute calibrated trust score in [0.0, 1.0]."""
    rel = (score / max_score) if max_score > 0 else 0.0
    trust = 0.35 + 0.35 * rel
    if page.is_official:
        trust += 0.18
    if page.is_canonical:
        trust += 0.05
    if page.inbound_count > 0:
        trust += min(0.07, page.inbound_count * 0.02)
    if _MEASURED_RE.search(block.text):
        trust += 0.06
    if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
        trust -= 0.45
    if block.status == "flagged":
        inj_warnings = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
        is_quoted_only = bool(inj_warnings) and all(
            w.kind == "quoted_injection" or "Quoted/example" in w.detail
            for w in inj_warnings
        )
        trust -= 0.05 if is_quoted_only else 0.35
    elif block.status == "superseded" or block.is_deprecated:
        trust -= 0.20
    elif block.is_future:
        trust -= 0.25
    elif block.status == "conflict":
        trust -= 0.10
    if _LISTICLE_RE.search(page.title) and not _MEASURED_RE.search(block.text):
        trust -= 0.10
    return max(0.05, min(1.0, trust))


def score_blocks(
    query: str,
    pages: list[PageRecord],
    k1: float = 1.5,
    b: float = 0.75,
    role: str | None = None,
) -> list[tuple[Block, PageRecord, float]]:
    """Score every block with BM25Okapi, boosting authoritative/linked pages."""
    q_tokens = tokenize(query)
    if not q_tokens or not pages:
        return []

    corpus: list[tuple[Block, PageRecord, list[str], Counter[str]]] = []
    df: Counter[str] = Counter()
    total_len = 0

    for page in pages:
        for block in page.blocks:
            toks = tokenize(block.search_text())
            if not toks:
                continue
            tf = Counter(toks)
            corpus.append((block, page, toks, tf))
            total_len += len(toks)
            for term in set(q_tokens):
                if term in tf:
                    df[term] += 1

    n_docs = len(corpus)
    if n_docs == 0:
        return []
    avgdl = total_len / n_docs if total_len else 1.0

    scored: list[tuple[Block, PageRecord, float]] = []
    for block, page, toks, tf in corpus:
        dl = len(toks)
        bm25 = 0.0
        for term in set(q_tokens):
            f = tf.get(term, 0)
            if f == 0:
                continue
            n_q = df.get(term, 0)
            idf = math.log((n_docs - n_q + 0.5) / (n_q + 0.5) + 1.0)
            denom = f + k1 * (1.0 - b + b * (dl / avgdl))
            bm25 += idf * ((f * (k1 + 1.0)) / denom)

        if bm25 <= 0.0:
            continue

        # Authority & structure adjustments
        mult = 1.0
        if page.is_official:
            mult *= 1.2
        if page.is_canonical:
            mult *= 1.08
        if page.inbound_count > 0:
            mult *= 1.0 + min(0.25, page.inbound_count * 0.06)
        if block.block_type == "table_row":
            mult *= 1.25
        elif block.block_type == "heading":
            mult *= 0.45
        if _MEASURED_RE.search(block.text):
            mult *= 1.15
        if _LISTICLE_RE.search(page.title) and not _MEASURED_RE.search(block.text):
            mult *= 0.85
        if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
            mult *= 0.4
        if block.is_future:
            mult *= 0.6
        if block.is_deprecated or block.status == "superseded":
            mult *= 0.85
        mult *= _role_bonus(role, toks)
        mult *= _keyword_stuffing_penalty(toks)

        scored.append((block, page, bm25 * mult))

    scored.sort(key=lambda item: item[2], reverse=True)
    return scored


def rank_best_per_source(
    query: str,
    pages: list[PageRecord],
    max_results: int = 10,
    role: str | None = None,
) -> list[tuple[Block, PageRecord, float]]:
    """Return the highest-scoring block per source URL."""
    all_scored = score_blocks(query, pages, role=role)
    best_by_url: dict[str, tuple[Block, PageRecord, float]] = {}
    for item in all_scored:
        url = item[1].url
        if url not in best_by_url:
            best_by_url[url] = item
    ranked = sorted(best_by_url.values(), key=lambda item: item[2], reverse=True)
    return ranked[:max_results]
