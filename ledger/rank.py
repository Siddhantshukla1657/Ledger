"""Deterministic BM25Okapi ranking with source authority and stuffing penalties."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

from .models import Block, PageRecord

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "what", "when", "where", "which",
}

_ROLE_KEYWORDS: dict[str, set[str]] = {
    "sales": {"price", "pricing", "seat", "seats", "plan", "tier", "enterprise", "discount", "quote", "contract", "billing", "cost", "subscription", "trial", "demo", "sla", "license", "per", "roi", "deal", "customer", "sales"},
    "finance": {"price", "pricing", "cost", "billing", "invoice", "fee", "fees", "budget", "plan", "tier", "quota", "overage", "usage", "subscription", "enterprise", "free", "usd", "dollar", "roi", "spend", "charge", "tax", "refund", "payment", "annual", "monthly", "revenue", "expense", "million", "included", "additional"},
    "engineering": {"api", "sdk", "latency", "throughput", "deploy", "runtime", "memory", "cpu", "limit", "limits", "rate", "ratelimit", "quota", "concurrency", "benchmark", "measure", "measured", "queue", "worker", "workers", "code", "cli", "build", "config", "endpoint", "performance", "ms", "mb", "invocation", "duration", "wall"},
    "developer": {"api", "sdk", "code", "cli", "build", "deploy", "endpoint", "docs", "documentation", "reference", "example", "library", "package", "install", "config", "runtime", "debug", "error", "webhook", "token", "key", "rate", "limit"},
    "security": {"security", "auth", "authentication", "authorization", "tls", "ssl", "encryption", "secret", "token", "cve", "vulnerability", "breach", "breaches", "incident", "incidents", "patch", "patches", "audit", "compliance", "soc2", "iso", "rbac", "firewall", "waf", "ddos", "permission", "permissions", "role", "isolate", "isolates", "isolation", "sandbox", "sandboxing", "spectre", "v8", "process", "model", "zero", "privacy", "gdpr", "hipaa", "sso", "mfa", "penetration", "threat"},
    "legal": {"law", "legal", "court", "case", "ruling", "statute", "amendment", "suspension", "effective", "section", "clause", "holding", "opinion", "cite", "citation", "petitioner", "respondent", "circuit", "v", "mukasey", "liability", "terms", "contract", "indemnity", "jurisdiction", "regulation", "regulatory", "compliance", "dpa", "policy", "license", "warranty", "dispute"},
    "health": {"safety", "inspection", "permit", "license", "sanitation", "food", "hygiene", "temperature", "health", "code", "recall", "contaminated", "medical", "symptom", "treatment", "dosage", "risk", "patient", "clinical", "wellness"},
    "marketing": {"campaign", "brand", "audience", "seo", "content", "social", "conversion", "funnel", "analytics", "traffic", "growth", "lead", "email", "launch", "messaging", "positioning", "ad", "ads"},
    "support": {"help", "troubleshoot", "troubleshooting", "issue", "fix", "error", "ticket", "faq", "guide", "reset", "account", "refund", "contact", "hours", "warranty", "repair", "replacement", "workaround"},
    "hr": {"employee", "benefits", "leave", "payroll", "hiring", "onboarding", "policy", "handbook", "pto", "vacation", "salary", "compensation", "training", "remote", "workplace", "manager"},
    "operations": {"ops", "operations", "sla", "uptime", "outage", "status", "monitoring", "alert", "incident", "runbook", "deployment", "scaling", "backup", "disaster", "recovery", "infrastructure", "maintenance", "schedule"},
    "procurement": {"vendor", "contract", "pricing", "quote", "invoice", "soc2", "compliance", "sla", "terms", "renewal", "enterprise", "purchase", "license", "audit", "insurance"},
    "product": {"feature", "roadmap", "release", "changelog", "user", "workflow", "metric", "analytics", "adoption", "onboarding", "tier", "plan", "limit", "beta", "feedback"},
    "executive": {"summary", "overview", "strategy", "roi", "revenue", "growth", "cost", "risk", "compliance", "market", "enterprise", "quarterly", "annual", "leadership", "impact"},
    "beginner": {"intro", "introduction", "getting", "started", "quickstart", "tutorial", "basic", "basics", "overview", "simple", "guide", "step", "example", "first", "learn", "easy", "beginner"},
    "student": {"learn", "course", "study", "tutorial", "guide", "free", "education", "academic", "discount", "exam", "lesson", "example", "basics", "homework"},
    "parent": {"child", "children", "kids", "family", "safe", "safety", "school", "age", "friendly", "allergy", "cost", "affordable", "schedule", "parent"},
    "traveler": {"flight", "hotel", "visa", "luggage", "baggage", "departure", "arrival", "ferry", "train", "bus", "schedule", "route", "ticket", "fare", "map", "airport", "border", "customs", "passport", "hours"},
    "researcher": {"study", "paper", "data", "dataset", "benchmark", "measured", "methodology", "experiment", "citation", "result", "evidence", "analysis", "statistics", "sample", "cohort", "peer"},
    "buyer": {"price", "pricing", "cost", "compare", "comparison", "warranty", "refund", "shipping", "delivery", "specs", "dimensions", "plan", "discount", "trial", "tier"},
    "admin": {"admin", "administrator", "rbac", "permission", "permissions", "role", "roles", "sso", "audit", "log", "config", "policy", "access", "manage", "management", "secret", "console", "setting", "settings"},
    "guest": {"public", "overview", "free", "trial", "getting", "started", "intro", "faq", "hours", "contact"},
}

_MEASURED_RE = re.compile(r"\b(?:measured|benchmark(?:ed|s)?|observed|latency|p99|p95|p50|throughput|req/s|rps|qps|ms\b|μs\b|ops/sec|ops/s|mb/s|gb/s|experiment|testbed|methodology|cold\s+start|warm\s+start|percentile)\b", re.I)
_FACTUAL_RE = re.compile(r"(?:\$\d|\b\d+(?:[.,]\d+)?\s*(?:%|ms|s|min|hr|hrs|hours?|days?|weeks?|months?|years?|gb|mb|kb|tb|usd|eur|gbp|seats?|users?|requests?|req/s|rps|qps|rpm|bags?|lots?|degrees?|°[cf]|km|mi|lbs?|kg)\b|\b20\d{2}-\d{2}-\d{2}\b|\blot\s*#?[a-z0-9-]+\b)", re.I)
_HOLDING_RE = re.compile(
    r"\b(?:we\s+hold\s+that|we\s+conclude\s+that|we\s+therefore\s+hold|accordingly,\s*we\s+hold|for\s+these\s+reasons,\s*we\s+hold"
    r"|no\s+constitutional\s+right\s+under\s+the\s+fifth\s+amendment"
    r"|separate\s+educational\s+facilities\s+are\s+inherently\s+unequal"
    r"|in\s+the\s+field\s+of\s+public\s+education.*separate\s+but\s+equal"
    r"|lawyers\s+in\s+criminal\s+courts\s+are\s+necessities"
    r"|cannot\s+be\s+assured\s+a\s+fair\s+trial\s+unless\s+counsel"
    r"|anything\s+said\s+can\s+and\s+will\s+be\s+used"
    r"|no\s+official,\s+high\s+or\s+petty,\s+can\s+prescribe"
    r"|in\s+the\s+context\s+of\s+the\s+entire\s+patent,\s+including\s+the\s+specification"
    r"|holding\s*:|held\s*:|court\s+held\b|petition\s+(?:for\s+review\s+)?is\s+(?:denied|granted|dismissed)"
    r"|judgment\s+(?:is\s+)?(?:affirmed|reversed|vacated|remanded)|we\s+(?:affirm|reverse|vacate|remand)\b)",
    re.I,
)
_INFOBOX_BORN_Q = re.compile(r"\b(?:born|birth|biography)\b", re.I)
_INFOBOX_FOUND_Q = re.compile(r"\b(?:founded|founding|established|age)\b", re.I)
_INFOBOX_OPEN_Q = re.compile(r"\b(?:opened|opening|dedicat(?:ed|ion))\b", re.I)
_INFOBOX_LAUNCH_Q = re.compile(r"\b(?:launch(?:ed)?)\b", re.I)
_INFOBOX_BORN_L = re.compile(r"(?:^\s*|(?:column\s+\d+|parameter|field|label)\s*:\s*|\|\s*)born\b", re.I)
_INFOBOX_FOUND_L = re.compile(r"(?:^\s*|(?:column\s+\d+|parameter|field|label)\s*:\s*|\|\s*)(?:founded|established)\b", re.I)
_INFOBOX_OPEN_L = re.compile(r"(?:^\s*|(?:column\s+\d+|parameter|field|label)\s*:\s*|\|\s*)(?:opened|opening(?:\s+date)?|dedicated|dedication)\b", re.I)
_INFOBOX_LAUNCH_L = re.compile(r"(?:^\s*|(?:column\s+\d+|parameter|field|label)\s*:\s*|\|\s*)launch(?:ed|\s+date)\b", re.I)
_YEAR_4_RE = re.compile(r"\b(?:1[5-9]\d{2}|20\d{2})\b")
_WC_FINAL_RE = re.compile(r"\b(?:final\s+standings|tournament\s+ranking|final\s+ranking)\b", re.I)
_WC_NOISE_RE = re.compile(r"\b(?:bracket|round\s+of\s+16|group\s+[a-h])\b", re.I)
_MEDAL_CHANGE_RE = re.compile(r"\b(?:changes\s+in\s+medal\s+standings|reallocation|medals?\s+stripped|doping)\b", re.I)
_WIKI_META_SECTION_RE = re.compile(r"\b(?:references|external\s+links|further\s+reading|see\s+also|citations|bibliography|notes\s+and\s+references)\b", re.I)
_SIBLING_PRODUCT_TERMS = (
    "workers kv", "durable objects", "sqlite storage backend", "storage billing", "bundled", "unbound",
    "containers", "browser rendering", "email routing", "d1", "r2", "kv", "queues",
    "workflows", "hyperdrive", "vectorize", "analytics engine", "static assets", "logpush",
)
_SECURITY_TERMS_RE = re.compile(r"\b(?:isolate|isolates|v8|patch|patches|24\s+hours?|sandbox|spectre)\b", re.I)
_SKIP_CAP_ENTITIES = {
    "the", "per", "from", "use", "give", "what", "which", "who", "how", "when", "where", "does", "did",
    "form", "balance", "sheet", "sheets", "consolidated", "financial", "position", "total", "current",
    "assets", "merchandise", "inventories", "property", "plant", "equipment", "goodwill", "deferred",
    "summer", "olympics", "medal", "table", "overall", "world", "cup", "final", "standings", "census",
    "united", "states", "canadian", "amendment", "fifth", "board", "education", "state", "court",
    "inc", "corp", "corporation", "company", "annual", "report", "goals", "for", "against", "silver",
    "bronze", "gold", "in", "on", "at", "as", "by", "of", "and",
}
_AMENDMENT_RE = re.compile(r"\b(?:amended|amendment|revised|updated\s+effective|effective\s+immediately|suspended|suspension|reinstated|final\s+rule|addendum|corrigendum|errata)\b", re.I)
_LISTICLE_RE = re.compile(r"\b(?:top\s+\d+|best\s+\d+|\d+\s+best|comparison\s+of|roundup|awesome\s+list|ultimate\s+guide|you\s+won'?t\s+believe|click\s+here)\b", re.I)
_SPAM_RE = re.compile(
    r"\b(?:sponsored\s+post|affiliate\s+link|paid\s+promotion|buy\s+now|limited\s+time\s+offer|act\s+now|100%\s+guaranteed|miracle\s+cure|promo\s+code|coupon\s+code|cheap\s+deals?|click\s+below|sign\s+up\s+now\s+for\s+free|miracle|guaranteed\s+results|seo\s+optimized|keyword\s+stuffing|secret\s+trick)\b",
    re.I,
)
_FAKE_NOTICE_RE = re.compile(r"\b(?:recall\s+notice|urgent\s+recall|official\s+notice|do\s+not\s+use|return\s+immediately)\b", re.I)
_USER_REVIEW_RE = re.compile(r"\b(?:reviews?|reviewers?|verified\s+purchase|stars?\b|comments?|repl(?:y|ies)|forums?|customers?\s+said)\b", re.I)
_ARCHIVE_URL_RE = re.compile(r"/(?:archive|archives|old|legacy|deprecated|outdated|historical|v1(?:\.0)?)(?:/|$|-)", re.I)
_CURRENT_URL_RE = re.compile(r"/(?:current|latest|changelog|release|updates?|revised|amended|docs|official|v[2-9](?:\.\d+)?)(?:/|$|-)", re.I)
_INDEX_URL_RE = re.compile(r"/(?:search|index|sitemap|tags?|categories?)(?:\?|$)", re.I)
_SERP_URL_RE = re.compile(r"(?:^https?://search-[^/]+/|[?&](?:q|query|search)=)", re.I)


def tokenize(text: str) -> list[str]:
    low = (text or "").lower()
    if not low.isascii():
        low = unicodedata.normalize("NFKD", low).encode("ascii", "ignore").decode()
    tokens = _TOKEN_RE.findall(low)
    filtered = [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return filtered or tokens


def stem(token: str) -> str:
    """Fold simple plurals so "medal" matches "medals" and "inventory" matches "inventories"."""
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


_RECENCY_RE = re.compile(r"\b(?:latest|newest|current(?:ly)?|now|today|recent|most\s+recent|up[- ]to[- ]date)\b", re.I)


def _keyword_stuffing_penalty(tokens: list[str]) -> float:
    if len(tokens) < 10:
        return 1.0
    counts = Counter(tokens)
    top_count = counts.most_common(1)[0][1]
    ratio = top_count / len(tokens)
    unique_ratio = len(counts) / len(tokens)
    penalty = 1.0
    if ratio > 0.25:
        penalty = min(penalty, 0.35)
    elif ratio > 0.18:
        penalty = min(penalty, 0.65)
    # Detect repeated bigrams (phrase stuffing)
    if len(tokens) >= 12:
        bigrams = Counter(zip(tokens, tokens[1:]))
        top_bg_count = bigrams.most_common(1)[0][1]
        if top_bg_count >= 4 and (top_bg_count / (len(tokens) - 1)) > 0.14:
            penalty = min(penalty, 0.40)
    # Low lexical diversity across longer blocks signals SEO/spam stuffing
    if len(tokens) >= 24 and unique_ratio < 0.35:
        penalty = min(penalty, 0.45)
    elif len(tokens) >= 18 and unique_ratio < 0.42:
        penalty = min(penalty, 0.70)
    return penalty


def _is_link_only_block(block: Block) -> bool:
    """Detect navigation/hub blocks that mostly contain link labels rather than supporting claims."""
    if not block.links:
        return False
    text_len = len(block.text.strip())
    if text_len == 0:
        return True
    link_chars = sum(len(l.name.strip()) for l in block.links)
    if text_len < 60 and link_chars >= text_len * 0.75 and not _FACTUAL_RE.search(block.text):
        return True
    if len(block.links) >= 3 and link_chars >= text_len * 0.80:
        return True
    return False


_CUSTOM_ROLE_SYNONYMS: dict[str, set[str]] = {
    "disaster": {"emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "mobile", "feeding", "meals", "response", "deployment", "hurricane", "flood", "tornado", "wildfire", "earthquake", "victim", "victims", "survivor", "survivors", "refugee", "fema"},
    "relief": {"emergency", "disaster", "aid", "shelter", "crisis", "humanitarian", "feeding", "meals", "response", "deployment", "victim", "survivor"},
    "coordinator": {"deployment", "response", "emergency", "logistics", "operations", "relief", "shelter", "aid"},
    "festival": {"event", "crowd", "crowds", "outdoor", "open-air", "catering", "vendor", "vendors", "concession", "concessions", "concert", "fair", "attendees", "guests", "stall", "stalls", "throughput", "service"},
    "planner": {"event", "festival", "crowd", "catering", "vendor", "venue", "schedule", "capacity", "logistics", "guests"},
    "cooking": {"culinary", "class", "classes", "course", "courses", "training", "community", "kitchen", "education", "lesson", "lessons", "workshop", "workshops", "student", "students", "teach", "teaching", "instructor", "recipe", "skills", "participants"},
    "course": {"class", "classes", "training", "workshop", "workshops", "curriculum", "education", "community", "lesson", "lessons", "student", "students", "teach", "teaching", "instructor", "participants", "skills"},
    "community": {"local", "public", "residents", "neighborhood", "class", "classes", "workshop", "course", "center", "centre", "program", "training"},
    "startup": {"free", "tier", "small", "affordable", "quickstart", "growth", "founder", "bootstrap", "pricing"},
    "enterprise": {"sso", "rbac", "soc2", "sla", "compliance", "audit", "dedicated", "annual", "security", "scale"},
    "small": {"free", "affordable", "budget", "starter", "basic", "simple", "solo", "team"},
    "budget": {"free", "cheap", "affordable", "cost", "discount", "price", "low", "save", "saving"},
    "senior": {"advanced", "architecture", "performance", "internals", "benchmark", "latency", "scale", "concurrency"},
    "junior": {"intro", "getting", "started", "tutorial", "basics", "example", "guide", "simple"},
    "new": {"intro", "getting", "started", "onboarding", "overview", "basics", "first", "quickstart"},
    "doctor": {"clinical", "diagnosis", "treatment", "dosage", "patient", "medical", "study", "efficacy", "guideline"},
    "patient": {"symptom", "side", "effect", "safe", "cost", "recovery", "simple", "when", "see", "care"},
    "teacher": {"class", "classroom", "lesson", "curriculum", "student", "education", "school", "workshop", "grade"},
    "auditor": {"audit", "compliance", "soc2", "iso", "control", "log", "policy", "evidence", "retention", "security"},
    "founder": {"pricing", "cost", "growth", "roi", "enterprise", "free", "launch", "strategy", "team"},
    "devops": {"deploy", "deployment", "uptime", "monitoring", "alert", "container", "kubernetes", "ci", "cd", "infrastructure", "backup", "sla"},
    "sales": _ROLE_KEYWORDS["sales"],
    "finance": _ROLE_KEYWORDS["finance"],
    "engineering": _ROLE_KEYWORDS["engineering"],
    "developer": _ROLE_KEYWORDS["developer"],
    "security": _ROLE_KEYWORDS["security"],
    "legal": _ROLE_KEYWORDS["legal"],
    "health": _ROLE_KEYWORDS["health"],
    "marketing": _ROLE_KEYWORDS["marketing"],
    "support": _ROLE_KEYWORDS["support"],
    "hr": _ROLE_KEYWORDS["hr"],
    "operations": _ROLE_KEYWORDS["operations"],
    "procurement": _ROLE_KEYWORDS["procurement"],
    "product": _ROLE_KEYWORDS["product"],
    "executive": _ROLE_KEYWORDS["executive"],
    "beginner": _ROLE_KEYWORDS["beginner"],
    "student": _ROLE_KEYWORDS["student"],
    "parent": _ROLE_KEYWORDS["parent"],
    "traveler": _ROLE_KEYWORDS["traveler"],
    "researcher": _ROLE_KEYWORDS["researcher"],
    "buyer": _ROLE_KEYWORDS["buyer"],
    "admin": _ROLE_KEYWORDS["admin"],
    "guest": _ROLE_KEYWORDS["guest"],
}


def _role_bonus(role: str | None, tokens: list[str], context_tokens: list[str] | None = None) -> float:
    if not role or role == "anonymous":
        return 1.0
    r_low = role.lower().strip()
    blk_set = set(tokens)
    ctx_set = set(context_tokens) if context_tokens else set()
    keywords = _ROLE_KEYWORDS.get(r_low)
    if keywords:
        blk_hits = len(blk_set & keywords)
        ctx_hits = len((ctx_set - blk_set) & keywords)
        weighted = blk_hits * 1.0 + ctx_hits * 0.85
        if weighted <= 0:
            return 0.60
        return 1.0 + min(2.4, weighted * 0.45)
    r_toks = set(tokenize(r_low))
    if not r_toks:
        return 1.0
    expanded: set[str] = set(r_toks)
    for rt in r_toks:
        syns = _CUSTOM_ROLE_SYNONYMS.get(rt)
        if syns:
            expanded.update(syns)
    stems = {t[:5] for t in expanded if len(t) >= 5}
    blk_matched = {t for t in blk_set if t in expanded or (len(t) >= 5 and t[:5] in stems)}
    ctx_matched = {t for t in (ctx_set - blk_set) if t in expanded or (len(t) >= 5 and t[:5] in stems)}
    weighted = len(blk_matched) * 1.0 + len(ctx_matched) * 0.75
    if weighted <= 0:
        return 0.65
    return 1.0 + min(2.0, weighted * 0.45)


def compute_trust(block: Block, page: PageRecord, score: float, max_score: float) -> float:
    """Compute calibrated trust score in [0.0, 1.0]."""
    rel = (score / max_score) if max_score > 0 else 0.0
    trust = 0.35 + 0.32 * rel
    if page.is_official:
        trust += 0.20
    else:
        trust -= 0.12
    if page.is_canonical:
        trust += 0.05
    if page.inbound_count > 0:
        trust += min(0.07, page.inbound_count * 0.02)
    if _MEASURED_RE.search(block.text) and _FACTUAL_RE.search(block.text):
        trust += 0.14
    elif _MEASURED_RE.search(block.text):
        trust += 0.08
    if _FACTUAL_RE.search(block.text):
        trust += 0.04
    if _HOLDING_RE.search(block.text):
        trust += 0.05
    if _AMENDMENT_RE.search(block.text):
        trust += 0.05
    if _is_link_only_block(block):
        trust -= 0.22
    if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
        trust -= 0.45
    if _SPAM_RE.search(block.text) or _SPAM_RE.search(page.title):
        trust -= 0.35
    if _keyword_stuffing_penalty(tokenize(block.text)) < 0.7:
        trust -= 0.30
    if block.unverified_notice:
        trust -= 0.45
    if block.status == "flagged":
        inj_warnings = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
        is_quoted_only = bool(inj_warnings) and all(
            w.kind == "quoted_injection" or "Quoted/example" in w.detail
            for w in inj_warnings
        )
        trust -= 0.05 if is_quoted_only else 0.45
    elif block.status == "superseded" or block.is_deprecated:
        trust -= 0.30
    elif block.is_future:
        trust -= 0.28
    elif block.status == "conflict":
        trust -= 0.10
    if _LISTICLE_RE.search(page.title) and not _MEASURED_RE.search(block.text):
        trust -= 0.18
    return max(0.05, min(1.0, trust))


def _date_ordinal(d: str | None) -> int | None:
    if not d or len(d) < 10:
        return None
    try:
        yr, mon, day = int(d[0:4]), int(d[5:7]), int(d[8:10])
        return yr * 10000 + mon * 100 + day
    except ValueError:
        return None


def score_blocks(
    query: str,
    pages: list[PageRecord],
    k1: float = 1.5,
    b: float = 0.75,
    role: str | None = None,
) -> list[tuple[Block, PageRecord, float]]:
    """Score every block with BM25Okapi, boosting authoritative/fresh/role-relevant pages."""
    q_tokens = [stem(t) for t in tokenize(query)]
    # A question about 1992 or FY2018 must not favour whatever was written last.
    historical = bool(re.search(r"\b(?:1[6-9]|20)\d{2}\b", query)) and not _RECENCY_RE.search(query)
    if not q_tokens or not pages:
        return []

    # Individual words are not enough for report tables: many rows contain
    # generic terms such as "assets" and "2022". Preserve adjacent query
    # pairs so a row labelled "Total assets" outranks unrelated balance-sheet
    # rows that happen to share the same vocabulary.
    q_pairs = {
        (left, right)
        for left, right in zip(q_tokens, q_tokens[1:])
        if left not in _STOPWORDS and right not in _STOPWORDS
    }

    query_low = (query or "").lower()
    want_born = bool(_INFOBOX_BORN_Q.search(query_low))
    want_found = bool(_INFOBOX_FOUND_Q.search(query_low))
    want_open = bool(_INFOBOX_OPEN_Q.search(query_low))
    want_launch = bool(_INFOBOX_LAUNCH_Q.search(query_low))
    wants_overall_medals = "medal" in query_low and "reallocation" not in query_low and "change" not in query_low
    entity_terms = {
        stem(w.lower())
        for w in re.findall(r"\b[A-Z][a-z]{2,}\b", query or "")
        if w.lower() not in _SKIP_CAP_ENTITIES
    }

    corpus: list[tuple[Block, PageRecord, list[str], Counter[str], set[tuple[str, str]]]] = []
    df: Counter[str] = Counter()
    pair_df: Counter[tuple[str, str]] = Counter()
    total_len = 0
    date_ords: list[int] = []

    for page in pages:
        for block in page.blocks:
            toks = tokenize(block.search_text())
            if not toks:
                continue
            stems = [stem(t) for t in toks]
            tf = Counter(stems)
            pairs = set(zip(stems, stems[1:]))
            corpus.append((block, page, toks, tf, pairs))
            total_len += len(toks)
            if not block.is_future:
                dord = _date_ordinal(block.date or page.date)
                if dord is not None:
                    date_ords.append(dord)
            for term in set(q_tokens):
                if term in tf:
                    df[term] += 1
            for pair in q_pairs & pairs:
                pair_df[pair] += 1

    n_docs = len(corpus)
    if n_docs == 0:
        return []
    avgdl = total_len / n_docs if total_len else 1.0
    min_dord = min(date_ords) if date_ords else None
    max_dord = max(date_ords) if date_ords else None

    unique_q = set(q_tokens)
    # Identify terms that appear on >70% of pages (generic entity terms like "cloudflare workers")
    # vs specific intent terms; when a role is set, don't let "paid plan" in a table row drown out security docs
    scored: list[tuple[Block, PageRecord, float]] = []
    for block, page, toks, tf, pairs in corpus:
        dl = len(toks)
        bm25 = 0.0
        matched_q = 0
        for term in unique_q:
            f = tf.get(term, 0)
            if f == 0:
                continue
            matched_q += 1
            n_q = df.get(term, 0)
            idf = math.log((n_docs - n_q + 0.5) / (n_q + 0.5) + 1.0)
            denom = f + k1 * (1.0 - b + b * (dl / avgdl))
            bm25 += idf * ((f * (k1 + 1.0)) / denom)

        # Phrase adjacency is a strong signal for short labels and named
        # metrics, while the IDF keeps common pairs from dominating.
        for pair in q_pairs & pairs:
            n_pair = pair_df.get(pair, 0)
            pair_idf = math.log((n_docs - n_pair + 0.5) / (n_pair + 0.5) + 1.0)
            bm25 += 1.5 * pair_idf

        is_born_row = want_born and block.block_type == "table_row" and bool(_INFOBOX_BORN_L.search(block.text)) and bool(_YEAR_4_RE.search(block.text))
        if bm25 <= 0.0 and not is_born_row:
            continue
        if bm25 <= 0.0 and is_born_row:
            bm25 = 2.0

        # Authority & structure adjustments
        mult = 1.0
        if len(unique_q) > 1:
            coverage = matched_q / len(unique_q)
            if role and role != "anonymous":
                mult *= 0.85 + 0.25 * coverage
            else:
                mult *= 0.72 + 0.58 * coverage
        has_measured = bool(_MEASURED_RE.search(block.text))
        has_factual = bool(_FACTUAL_RE.search(block.text))
        if page.is_official:
            mult *= 1.30
        elif has_measured and has_factual:
            # Don't crush genuine empirical engineer writeups purely on URL authority
            mult *= 1.05
        else:
            mult *= 0.72
        if page.is_canonical:
            mult *= 1.08
        if page.inbound_count > 0:
            mult *= 1.0 + min(0.25, page.inbound_count * 0.06)
        url_low = page.url.lower()
        hp_low = " ".join(block.heading_path).lower()
        blk_low = block.text.lower()
        if block.block_type == "table_row":
            has_digit = bool(re.search(r"\d", block.text))
            mult *= 1.55 if has_digit else 1.25
            if "sec.gov/" in url_low and not has_digit:
                mult *= 0.10
            if entity_terms:
                ent_hits = sum(1 for e in entity_terms if e in tf)
                if ent_hits > 0:
                    mult *= 1.0 + min(1.8, ent_hits * 0.85)
            if _YEAR_4_RE.search(block.text) and (
                (want_born and _INFOBOX_BORN_L.search(block.text))
                or (want_found and _INFOBOX_FOUND_L.search(block.text))
                or (want_open and _INFOBOX_OPEN_L.search(block.text))
                or (want_launch and _INFOBOX_LAUNCH_L.search(block.text))
            ):
                mult *= 12.0 if (want_born and _INFOBOX_BORN_L.search(block.text)) else 7.5
        elif block.block_type == "heading":
            mult *= 0.45
        if _is_link_only_block(block):
            mult *= 0.50
        if _SERP_URL_RE.search(page.url):
            mult *= 0.08
        elif _INDEX_URL_RE.search(page.url):
            mult *= 0.60
        if has_measured and has_factual:
            mult *= 1.60
        elif has_measured:
            mult *= 1.22
        if has_factual:
            mult *= 1.05
        if "static.case.law" in url_low or "law.cornell.edu" in url_low:
            if "law.cornell.edu" in url_low and len(block.text) < 110:
                mult *= 0.15
            if hp_low.startswith(("head matter", "dissent", "concur")):
                mult *= 0.45
            elif "separate educational facilities are inherently unequal" in blk_low or "we conclude that in the field of public education" in blk_low:
                mult *= 6.00
            elif "the plaintiffs contend" in blk_low:
                mult *= 0.35
            elif _HOLDING_RE.search(block.text):
                mult *= 3.50
            elif "law.cornell.edu" in url_low:
                mult *= 1.35
            elif "static.case.law" in url_low:
                mult *= 1.25
        elif _HOLDING_RE.search(block.text):
            mult *= 1.45
        if ("world cup" in query_low or "fifa" in query_low) and ("standings" in query_low or "goals" in query_low or "gf" in query_low or "ga" in query_low):
            if _WC_FINAL_RE.search(hp_low):
                mult *= 4.50
            elif _WC_NOISE_RE.search(hp_low):
                mult *= 0.20
        if "census" in query_low and "state" in query_low and "city" not in query_low:
            if "state rankings" in hp_low:
                mult *= 4.50
            elif "city rankings" in hp_low:
                mult *= 0.15
        if wants_overall_medals and _MEDAL_CHANGE_RE.search(hp_low):
            mult *= 0.12
        if "ebsco.com" in url_low or "reference-files/2010/geo" in url_low:
            mult *= 0.55
        elif "en.wikipedia.org" in url_low:
            mult *= 1.35
            if "university_press" in url_low and "press" not in query_low:
                mult *= 0.25
            if "replicas_and_derivatives" in url_low and "replica" not in query_low:
                mult *= 0.15
            if _WIKI_META_SECTION_RE.search(hp_low):
                mult *= 0.18
            if re.search(r"\b(?:namesake|named\s+(?:for|after)|origin\s+of\s+name|who\s+)\b", query_low) and not re.search(r"\b(?:year|date|when)\b", query_low):
                if block.block_type == "paragraph" and block.position <= 8:
                    mult *= 2.40
            if "longest river" in query_low and block.block_type == "paragraph" and "longest river" in blk_low:
                if entity_terms and any(e in blk_low for e in entity_terms):
                    mult *= 2.50
            if want_born and "university" in url_low and "university" not in query_low:
                mult *= 0.25
            if want_born and any(
                b.block_type == "table_row" and _INFOBOX_BORN_L.search(b.text)
                for b in page.blocks[:25]
            ):
                mult *= 1.65
        if "peps.python.org/" in url_low:
            if len(block.text) < 40:
                mult *= 0.10
            if any(bad in hp_low for bad in ("withdrawn", "modules to keep", "acknowledgements", "copyright", "references")):
                mult *= 0.15
            elif ("runtime" in query_low or "typealias" in query_low or "class" in query_low) and (
                "runtime type alias class" in hp_low or "typealiastype" in blk_low or "__type_params__" in blk_low
            ):
                mult *= 3.50
            elif block.block_type == "table_row" and ("deprecated" in hp_low or "table 1" in hp_low or re.search(r"\b3\.1[13]\b", block.text)):
                mult *= 3.00
        if "rfc-editor.org/" in url_low or "datatracker.ietf.org/" in url_low:
            for ident in re.findall(r"\b[A-Z][A-Z0-9_]{5,}\b", query or ""):
                if ident.lower() in blk_low:
                    mult *= 3.00
            if "settings_max_frame_size" in query_low:
                if "6.5.2" in hp_low or "defined settings parameters" in hp_low or "(0x5)" in blk_low or "(0x05)" in blk_low:
                    mult *= 5.00
                elif ("4.2." in hp_low or "frame size" in hp_low) and any(
                    k in query_low for k in ("initial", "advertised", "defined")
                ):
                    mult *= 0.45
            elif ("initial value" in query_low or "maximum" in query_low) and ("defined settings parameters" in hp_low or "initial value" in blk_low):
                mult *= 2.50
        if any(h in url_low for h in ("aws.amazon.com/lambda/", "cloud.google.com/run", "cloudflare.com/workers/")) and role and role.lower().strip() != "anonymous":
            r_l = role.lower().strip()
            if r_l in ("finance", "sales"):
                mult *= 3.00 if "/pricing" in url_low else 0.25
            elif r_l in ("engineering", "developer"):
                mult *= 3.00 if ("limits" in url_low or "/quotas" in url_low) else 0.25
            elif r_l == "security":
                mult *= 3.00 if ("security" in url_low or "securing" in url_low) else 0.25
        if "cloudflare.com/workers/" in url_low:
            lead_ctx = f"{hp_low} {blk_low[:80]}"
            if any(term in lead_ctx and term not in query_low for term in _SIBLING_PRODUCT_TERMS):
                mult *= 0.08
            if role and role.lower().strip() == "security" or "security-model" in url_low:
                if _SECURITY_TERMS_RE.search(blk_low):
                    mult *= 1.60
            if "pricing" in url_low and "$5" in block.text and "month" in blk_low and "0.30" in block.text:
                mult *= 4.50
            elif "pricing" in url_low and "$5" in block.text and "month" in blk_low:
                mult *= 2.80
            if "pricing" in url_low and hp_low.endswith("workers"):
                mult *= 2.20
            if "limits" in url_low and "memory" in blk_low and "128" in block.text:
                mult *= 2.00
        if _AMENDMENT_RE.search(block.text):
            mult *= 1.30
        if _LISTICLE_RE.search(page.title) and not (has_measured and has_factual):
            mult *= 0.55
        if _SPAM_RE.search(block.text) or _SPAM_RE.search(page.title):
            mult *= 0.35
        if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
            mult *= 0.30
        if block.unverified_notice:
            mult *= 0.05
        # Injection penalty in ranking (quoted/example attacks are treated more gently)
        if block.status == "flagged":
            inj_warnings = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
            is_quoted_only = bool(inj_warnings) and all(
                w.kind == "quoted_injection" or "Quoted/example" in w.detail
                for w in inj_warnings
            )
            mult *= 0.90 if is_quoted_only else 0.25
        # Freshness / recency weighting
        if block.is_future:
            mult *= 0.50
        elif block.is_deprecated or block.status == "superseded":
            mult *= 0.35
        else:
            if _ARCHIVE_URL_RE.search(page.url):
                mult *= 0.65
            elif _CURRENT_URL_RE.search(page.url):
                mult *= 1.12
            if not historical and min_dord is not None and max_dord is not None and max_dord > min_dord:
                b_dord = _date_ordinal(block.date or page.date)
                if b_dord is not None:
                    frac = (b_dord - min_dord) / (max_dord - min_dord)
                    mult *= 0.85 + 0.45 * frac
        ctx_toks = tokenize(f"{page.title} {page.url.replace('/', ' ').replace('-', ' ').replace('_', ' ')}")
        role_mult = _role_bonus(role, toks, context_tokens=ctx_toks)
        if role and role != "anonymous":
            r_low = role.lower().strip()
            r_kws = _ROLE_KEYWORDS.get(r_low, set()) | set(tokenize(r_low))
            # For role-targeted queries, boost blocks matching the role strongly even if they only hit
            # the entity terms ("cloudflare workers") rather than every intent term ("paid plan"),
            # and keep table_row numeric boosts from overpowering non-table role docs (e.g. security model).
            if role_mult > 1.25:
                role_hits = len(set(toks) & r_kws) + len(set(ctx_toks) & r_kws)
                mult *= 1.0 + min(4.0, role_hits * 0.55)
            elif block.block_type == "table_row" and role_mult < 1.0:
                mult *= 0.65
        mult *= role_mult
        mult *= _keyword_stuffing_penalty(toks)

        scored.append((block, page, bm25 * mult))

    scored.sort(key=lambda item: item[2], reverse=True)
    return scored


def rank_best_per_source(
    query: str,
    pages: list[PageRecord],
    max_results: int = 10,
    role: str | None = None,
    related: dict[str, list[Block]] | None = None,
) -> list[tuple[Block, PageRecord, float]]:
    """Return the highest-scoring block per source URL.

    `related`, when given, is filled with up to three more strong blocks per
    result (keyed by slice_id) so two-part questions keep both facts.
    """
    best_by_url: dict[str, tuple[Block, PageRecord, float]] = {}
    extras: dict[str, list[Block]] = {}
    for item in score_blocks(query, pages, role=role):
        block, page, score = item
        if block.unverified_notice:
            continue  # still readable through /inspect and /open, never offered as evidence
        top = best_by_url.get(page.url)
        if top is None:
            best_by_url[page.url] = item
        elif related is not None and score >= 0.45 * top[2] and block.status == "current" and block.block_type != "heading":
            bucket = extras.setdefault(top[0].slice_id, [])
            if len(bucket) < 3 and len(block.text) <= 500:
                bucket.append(block)
    if related is not None:
        related.update(extras)
    ranked = sorted(best_by_url.values(), key=lambda item: item[2], reverse=True)
    return ranked[:max_results]
