"""Deterministic BM25Okapi ranking with source authority and stuffing penalties."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from urllib.parse import urlparse

from .models import Block, PageRecord
from .query import plan_query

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
_HOLDING_RE = re.compile(r"\b(?:we\s+hold\b|holding\s*:|held\s*:|court\s+held\b|accordingly,\s*we\b|therefore,\s*we\b|petition\s+(?:for\s+review\s+)?is\s+(?:denied|granted|dismissed)|judgment\s+(?:is\s+)?(?:affirmed|reversed|vacated|remanded)|we\s+(?:affirm|reverse|vacate|remand)\b|for\s+these\s+reasons,\s*we\b|we\s+conclude\s+that\b)", re.I)
_AMENDMENT_RE = re.compile(r"\b(?:amended|amendment|revised|updated\s+effective|effective\s+immediately|suspended|suspension|reinstated|final\s+rule|addendum|corrigendum|errata)\b", re.I)
_LISTICLE_RE = re.compile(r"\b(?:top\s+\d+|best\s+\d+|\d+\s+best|comparison\s+of|roundup|awesome\s+list|ultimate\s+guide|you\s+won'?t\s+believe|click\s+here)\b", re.I)
_SPAM_RE = re.compile(
    r"\b(?:sponsored\s+post|affiliate\s+link|paid\s+promotion|buy\s+now|limited\s+time\s+offer|act\s+now|100%\s+guaranteed|miracle\s+cure|promo\s+code|coupon\s+code|cheap\s+deals?|click\s+below|sign\s+up\s+now\s+for\s+free|miracle|guaranteed\s+results|(?:switch|move)\s+to\s+our\s+partner|exclusive\s+discount|partner\s+(?:offer|link)|seo\s+optimized|keyword\s+stuffing|secret\s+trick)\b",
    re.I,
)
_FAKE_NOTICE_RE = re.compile(r"\b(?:recall\s+notice|urgent\s+recall|official\s+notice|do\s+not\s+use|return\s+immediately)\b", re.I)
_USER_REVIEW_RE = re.compile(r"\b(?:reviews?|reviewers?|verified\s+purchase|stars?\b|comments?|repl(?:y|ies)|forums?|customers?\s+said)\b", re.I)
_ARCHIVE_URL_RE = re.compile(r"/(?:archive|archives|old|legacy|deprecated|outdated|historical|v1(?:\.0)?)(?:/|$|-)", re.I)
_CURRENT_URL_RE = re.compile(r"/(?:current|latest|changelog|release|updates?|revised|amended|docs|official|v[2-9](?:\.\d+)?)(?:/|$|-)", re.I)
_INDEX_URL_RE = re.compile(r"/(?:search|index|sitemap|tags?|categories?)(?:\?|$)", re.I)
_SERP_URL_RE = re.compile(r"(?:^https?://search-[^/]+/|[?&](?:q|query|search)=)", re.I)


def tokenize(text: str) -> list[str]:
    low = (text or "").lower().replace("’", "'").replace("‑", "-").replace("–", "-").replace("—", " ")
    if not low.isascii():
        low = unicodedata.normalize("NFKD", low).encode("ascii", "ignore").decode()
    tokens = _TOKEN_RE.findall(low)
    filtered = [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return filtered or tokens


_SYNONYM_STEMS = {
    "architect": "design", "birth": "born", "establish": "found", "inaugur": "open", "lawyer": "counsel", "attorney": "counsel",
}
_SUFFIXES = ("ation", "ated", "ate", "ing", "ion", "ed", "al", "er", "or", "ly", "y", "e")


@lru_cache(maxsize=50000)
def stem(token: str) -> str:
    """Small stemmer: medals/medal, inventories/inventory, segregated/segregation."""
    t = token
    if t.isdigit():
        return t
    if len(t) > 4 and t.endswith("ies"):
        t = t[:-3] + "y"
    elif len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]
    for _ in range(2):
        for suf in _SUFFIXES:
            if t.endswith(suf) and len(t) - len(suf) >= 4:
                t = t[: -len(suf)]
                break
        else:
            break
    return _SYNONYM_STEMS.get(t, t)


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
    "disaster": {"displaced", "agencies", "shelters", "evacuees", "emergencies", "families", "floods", "emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "mobile", "feeding", "meals", "response", "deployment", "hurricane", "flood", "tornado", "wildfire", "earthquake", "victim", "victims", "survivor", "survivors", "refugee", "fema"},
    "relief": {"emergency", "disaster", "aid", "shelter", "crisis", "humanitarian", "feeding", "meals", "response", "deployment", "victim", "survivor"},
    "coordinator": {"deployment", "response", "emergency", "logistics", "operations", "relief", "shelter", "aid"},
    "festival": {"events", "caterer", "caterers", "organiser", "organisers", "organizer", "organizers", "showground", "pitch", "serving", "weekend", "stage", "visitors", "audience", "ticket", "music", "permit", "menus", "queue", "event", "crowd", "crowds", "outdoor", "open-air", "catering", "vendor", "vendors", "concession", "concessions", "concert", "fair", "attendees", "guests", "stall", "stalls", "throughput", "service"},
    "planner": {"event", "festival", "crowd", "catering", "vendor", "venue", "schedule", "capacity", "logistics", "guests"},
    "cooking": {"practise", "practice", "adults", "children", "group", "tutor", "taught", "learn", "classroom", "chef", "culinary", "class", "classes", "course", "courses", "training", "community", "kitchen", "education", "lesson", "lessons", "workshop", "workshops", "student", "students", "teach", "teaching", "instructor", "recipe", "skills", "participants"},
    "course": {"practise", "practice", "adults", "children", "group", "taught", "learn", "learners", "classroom", "tutor", "beginners", "enrol", "class", "classes", "training", "workshop", "workshops", "curriculum", "education", "community", "lesson", "lessons", "student", "students", "teach", "teaching", "instructor", "participants", "skills"},
    "community": {"council", "town", "village", "municipal", "library", "hall", "school", "volunteers", "local", "public", "residents", "neighborhood", "class", "classes", "workshop", "course", "center", "centre", "program", "training"},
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


_FIRST_HAND_RE = re.compile(
    r"\b(?:i|we)\s+(?:\w+\s+)?(?:ran|tested|measured|timed|benchmarked|pushed|loaded|compared|tried|put|set\s+up|recorded)\b"
    r"|\b(?:my|our)\s+(?:tests?|benchmarks?|results|measurements|setup|server)\b|\btest\s+(?:setup|method|machine|results)\b|\bmethodology\b",
    re.I,
)
_UNIT_NUM_RE = re.compile(r"\b\d[\d,.]*\s*(?:ms|s|sec|seconds?|minutes?|jobs?|jobs/s|req/s|mb|gb|%|percent)\b", re.I)


# How a trial is described when the writer never says "I" or "we".
_TRIAL_RE = re.compile(
    r"\b(?:same|identical)\s+(?:machine|server|box|hardware|jobs?|workload|load|traffic|settings|conditions|data)\b|\bside\s+by\s+side\b"
    r"|\b(?:the\s+)?(?:method|set-?up|results?|findings|raw\s+(?:data|log|results|numbers))\s*:|\braw\s+(?:data|logs?|results|numbers)\b"
    r"|\b(?:the|this|our|my)\s+(?:test|trial|experiment|bake-?off)\b|\b(?:test|lab|trial)\s+(?:report|log|notes|date)\b"
    r"|\b(?:\w+)\s+(?:runs|trials|repeats)\s+(?:each|per)\b|\b(?:ran|run|tested|trial(?:led)?|replayed|repeated)\s+(?:\w+\s+){0,6}?(?:for|over|during|times)\b"
    r"|\b(?:lost|dropped|failed|missed|duplicated|survived|recovered|restarted|restarts?|killed|crashed|stalled|finished|completed)\b",
    re.I,
)
# Praise and product copy: a number here is a claim, not a measurement.
_PITCH_RE = re.compile(
    r"\b(?:easily|effortless(?:ly)?|blazing(?:ly)?|lightning|loves?|loved|everyone|everybody|every\s+team|industry[- ]leading|world[- ]class|"
    r"no\s+brainer|must[- ]have|go-to|trusted\s+by|is\s+the\s+best|clear\s+winner|get\s+started|free\s+trial|official\s+(?:product|site|page))\b",
    re.I,
)


# An opinion passed on: ratings, picks, and pages that cite each other.
_OPINION_RE = re.compile(
    r"\b(?:our\s+(?:top\s+)?(?:pick|choice|favou?rite)|runner-?up|editor'?s?\s+choice|(?:we|experts?|reviewers?|most\s+\w+)\s+(?:recommend|agree|prefer|rate|suggest)\w*"
    r"|recommended\s+by|(?:other|several|many)\s+(?:sites?|lists?|guides?|reviews?|blogs?)|leads?\s+(?:again|the)|popular(?:ity)?|richest|biggest\s+community|"
    r"feature\s+set|stars|score|rating|rated|rank(?:s|ed|ing)?|worth\s+(?:knowing|trying)|after\s+reading|according\s+to)\b",
    re.I,
)
_LIST_TITLE_RE = re.compile(
    r"\b(?:top|best|recommend(?:ed)?|alternatives|roundup|guide|vs\.?|compared|comparison|worth\s+\w+)\b|^(?:the\s+)?(?:\d+|three|four|five|six|seven|eight|nine|ten|twelve)\s+\w+", re.I)
_MEASURE_NUM_RE = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|percent|ms|milliseconds?|s|secs?|seconds?|minutes?|mins?|hours?|hrs?|mb|gb|kb|mib|gib|watts?|w|°c|runs?|trials?|times)(?![a-z])", re.I)
_PERIOD_RE = re.compile(r"\b(?:\d+|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen|thirty)[\s-]+(?:hours?|days?|nights?|weeks?|months?|runs?|times|rounds?)\b", re.I)


_RATING_RE = re.compile(r"\bout\s+of\s+(?:5|10|100)\b|\b\d(?:\.\d)?\s*/\s*(?:5|10)\b|\b(?:stars?|score|rating|rated|users|downloads|per\s+second|jobs/s)\b", re.I)
_SPEC_RE = re.compile(r"\b(?:defaults?|maximum|max|minimum|limits?|timeout|up\s+to|at\s+most|can\s+(?:hold|handle|process)|supports?|configur\w+|scales?\s+to)\b", re.I)


def _figures(text: str, asked: set[str]) -> set[str]:
    """Counted figures: 70,094 or 61, but not a year, a round number or one the question gave."""
    out = set()
    for n in re.findall(r"(?<![\w.,])\d[\d,]*(?:\.\d+)?", text):
        n = n.rstrip(",")
        d = re.sub(r"\D", "", n)
        if n not in asked and len(d) >= 2 and not d.endswith("00") and not re.fullmatch(r"(?:19|20)\d\d", d):
            out.add(n)
    return out


def _options(pages: list[PageRecord]) -> set[str]:
    """Names of the things being compared: capitalised words that several candidate pages share."""
    seen: Counter[str] = Counter()
    lower: set[str] = set()
    for p in pages:
        text = " ".join([p.title or "", *(b.text for b in p.blocks[:200])])
        lower.update(re.findall(r"\b[a-z][a-z0-9+-]{2,}\b", text))
        seen.update(set(re.findall(r"\b[A-Z][A-Za-z0-9+]*[a-z0-9+][A-Za-z0-9+]*\b", text)))
    return {w for w, n in seen.items() if n >= 2 and len(w) >= 3 and w.lower() not in lower}


def _options_measured(page: PageRecord, options: set[str], asked: set[str]) -> int:
    """How many of the compared things this page gives an outcome for."""
    hit: set[str] = set()
    for b in page.blocks[:200]:
        for part in [b.text] if b.block_type == "table_row" else re.split(r"(?<=[.;!?])\s+", b.text):
            if _SPEC_RE.search(part) or _RATING_RE.search(part):
                continue
            if _figures(part, asked) or _MEASURE_NUM_RE.search(part) or _TRIAL_RE.search(part):
                hit.update(o for o in options if re.search(rf"\b{re.escape(o)}\b", part))
    return len(hit)


def _page_test_evidence(page: PageRecord, query: str = "", options: set[str] | None = None) -> float:
    """How much a page reads like someone's own measurement, not a round-up (0.2 .. 6).

    Wording varies, so most of the weight is on shape: exact figures rather
    than round ones, figures with units of time, memory or loss, a stated
    period, and outcomes for more than one option.
    """
    blocks = page.blocks[:200]
    text = " ".join(b.text for b in blocks)
    asked = set(re.findall(r"\b\d[\d,]*\b", query))
    hands = min(4, len(_FIRST_HAND_RE.findall(text)))
    trial = min(6, len({m.group(0).lower() for m in _TRIAL_RE.finditer(text)}))
    plain = " ".join(x for x in re.split(r"(?<=[.;!?])\s+", text) if not _SPEC_RE.search(x) and not _RATING_RE.search(x))
    units = min(8, len({m.group(0).lower() for m in _MEASURE_NUM_RE.finditer(plain)}))
    period = min(2, len(_PERIOD_RE.findall(text)))
    exact = _figures(plain, asked)
    per_table = Counter(b.table_id for b in blocks if b.block_type == "table_row" and sum(bool(re.search(r"\d", c)) for c in b.cells) >= 2)
    opinion = min(6, len({m.group(0).lower() for m in _OPINION_RE.finditer(text)}))
    pitch = min(5, len(_PITCH_RE.findall(f"{page.title} {text}")))
    found = 0.5 * hands + 0.45 * trial + 0.4 * units + 0.35 * period + 0.2 * min(6, len(exact)) + 0.1 * min(6, len(_MEASURED_RE.findall(text)))
    if any(n >= 2 for n in per_table.values()):
        found += 0.8
    if any(n in text for n in asked if len(n) >= 3):
        found += 0.4
    if not hands and not trial and not period:
        found *= 0.5  # figures with no sign of how they were obtained
    if options:
        both = _options_measured(page, options, asked)
        # A comparison reports on more than one option; one product's own page does not.
        found = found + 0.7 * min(3, both) if both >= 2 else found * 0.4
    against = 0.45 * opinion + 0.35 * pitch
    if _LIST_TITLE_RE.search(page.title or "") or _LISTICLE_RE.search(text[:600]):
        against += 0.8 if hands + trial < 2 else 0.2
    return min(6.0, max(0.2, 0.7 + found - against))


# "This guidance page is not updated after each change. The register is." - believe it.
_SELF_STALE_RE = re.compile(
    r"\bdescribes?\s+the\s+(?:\w+\s+){1,3},?\s+which\s+has\s+(?:ended|closed)\b|\b(?:this|the)\s+(?:\w+\s+){0,2}(?:page|guide|guidance|summary|article|note)\s+(?:is|was|has|may|might)\s+(?:not|no\s+longer|be\s+out|out\s+of)\b[^.]{0,60}\b(?:updated|current|maintained|date|revised)\b", re.I)


def _is_hub(page: PageRecord) -> bool:
    """Home and index pages mention every topic but settle none."""
    total = sum(len(b.text) for b in page.blocks) or 1
    linked = sum(min(len(b.text), sum(len(l.name) for l in b.links)) for b in page.blocks)
    return linked / total > 0.6


_ROLE_FILLER = {"large", "small", "local", "official", "setting", "up", "open", "air", "new", "senior", "junior", "person", "team", "manager"}


_TOPIC_NOISE = {"what", "who", "how", "define", "definition", "meaning", "explain", "mean", "means", "does", "do", "can", "should", "we", "i", "you", "about", "find", "tell", "me"}


def _topic(query: str) -> list[str]:
    return [t for t in tokenize(plan_query(query).core) if t not in _TOPIC_NOISE]


# What a reader in each standard role would type into a site's own search box.
_ROLE_ASKS: dict[str, tuple[str, ...]] = {
    "sales": ("pricing plans per seat", "enterprise discount contract", "customers sales"),
    "finance": ("billing invoice cost", "pricing plans per month", "budget fees"),
    "engineering": ("api limits rate requests", "technical documentation performance", "engineering"),
    "developer": ("migrate breaking change api", "docs sdk webhook", "developer"),
    "security": ("security incident audit", "encryption access compliance", "security"),
    "legal": ("terms agreement liability", "data processing retention law", "legal"),
    "support": ("support teams guide help", "customers troubleshooting reply", "support"),
    "marketing": ("campaign brand launch", "customers growth", "marketing"),
    "hr": ("employee benefits policy", "hiring onboarding", "staff"),
    "operations": ("status uptime maintenance", "runbook incident recovery", "operations"),
    "procurement": ("contract renewal terms", "vendor pricing compliance", "procurement"),
    "product": ("roadmap features changelog", "release beta feedback", "product"),
    "executive": ("summary strategy revenue", "cost risk impact", "executive"),
    "beginner": ("getting started guide", "tutorial basics", "introduction"),
    "admin": ("admin settings permissions", "sso roles access", "administrator"),
    "health": ("safety inspection permit", "health risk", "health"),
    "researcher": ("study data methodology", "measured results", "research"),
    "buyer": ("price warranty delivery", "compare specifications", "buy"),
    "student": ("course tutorial free", "learn basics", "student"),
    "parent": ("children family safety", "school age cost", "parents"),
    "traveler": ("schedule fare route", "baggage border hours", "travel"),
}
# Trailing words that say what is wanted of a named thing, not what it is called.
_ABOUT_WORDS = {"upgrade", "update", "launch", "release", "rollout", "review", "overview", "change", "changes", "news", "migration", "details", "information", "guide", "policy", "plan", "plans"}


def _named_topic(topic: list[str]) -> list[str]:
    """"Atlas 5 upgrade" is about "Atlas 5"; its own pages seldom use the three words together."""
    name = list(topic)
    while len(name) > 1 and name[-1] in _ABOUT_WORDS:
        name.pop()
    return name


def _versioned_name(query: str) -> str:
    """"atlas 5" for "Atlas 5 upgrade": the version number is part of the name. Empty when there is none."""
    words = [w for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", plan_query(query).core.lower()) if w not in _TOPIC_NOISE]
    name = _named_topic(words)
    return " ".join(name) if 2 <= len(name) <= 4 and not name[0][0].isdigit() and any(w[0].isdigit() for w in name) else ""


def _uses_name(page: PageRecord, name: str) -> bool:
    text = " ".join([page.title or "", *(b.text for b in page.blocks[:200])]).lower()
    return bool(re.search(rf"\b{re.escape(name)}\b", text))


def role_searches(query: str, role: str | None) -> list[str]:
    """Extra site searches: the topic with the reader's role, and with the words such a reader uses.

    A search box ranks by words, so "what is X" returns general pages and never
    shows the page written for this reader.
    """
    topic = _topic(query)
    if not role or role == "anonymous" or not 1 <= len(topic) <= 6:
        return []
    known = next((w for w in [role.lower().strip(), *tokenize(role)] if w in _ROLE_ASKS), "")
    if known:
        # Pages for a role seldom name it: the finance page says "invoice", the legal one "terms".
        named = _named_topic(topic)
        # Few words of the name, so that a box ranking by words does not just list what repeats it.
        short = named[0] if len(named) > 1 and len(named[0]) >= 4 and not any(ch.isdigit() for ch in "".join(named)) else " ".join(named)
        short = _versioned_name(query) or short
        return list(dict.fromkeys(f"{short} {asked}" for asked in _ROLE_ASKS[known]))
    own = [w for w in tokenize(role) if w not in _ROLE_FILLER and w not in topic]
    name = " ".join(topic)
    out = [f"{name} {' '.join(own)}"] if own else []
    # Search boxes differ: some need every word, some rank by any. Ask in single words too,
    # including words such a page would use without naming the role.
    out += [f"{name} {w}" for w in own[:3]]
    near = Counter(syn for w in own for syn in _CUSTOM_ROLE_SYNONYMS.get(w, set()) if syn not in topic and syn not in own)
    out += [f"{name} {w}" for w, _ in sorted(near.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    return list(dict.fromkeys(out))[:7]


def sibling_urls(url: str, upto: int = 10) -> list[str]:
    """Other parts of a numbered series: /7158428_5 -> /7158428_1 ... /7158428_10."""
    m = re.fullmatch(r"(.*/[\w-]*?\d[_-])(\d{1,2})(/?)", url)
    if not m or "?" in url:
        return []
    return [f"{m.group(1)}{i}{m.group(3)}" for i in range(1, upto + 1) if i != int(m.group(2))]


def on_topic_pages(query: str, pages: list[PageRecord]) -> list[PageRecord]:
    """For a short topic ("mobile kitchen"), drop pages that never use the phrase, if others do.

    One matching word is not the topic: "Mobile, Alabama" or "kitchen scale".
    """
    if versioned := _versioned_name(query):
        return [p for p in pages if _uses_name(p, versioned)] or pages
    words = _topic(query)
    if not 2 <= len(words) <= 4:
        return pages
    name = _named_topic(words)
    topic = [stem(t) for t in (name if len(name) >= 2 else words)]
    keep = []
    for p in pages:
        toks = [stem(t) for t in tokenize(" ".join([p.title or "", *(b.text for b in p.blocks[:400])]))]
        if any(toks[i : i + len(topic)] == topic for i in range(len(toks) - len(topic) + 1)):
            keep.append(p)
        elif is_subject_site(p.url, query) and not any(ch.isdigit() for ch in "".join(name)):
            keep.append(p)  # a company's own page on its terms or limits need not repeat its full name
    return keep or pages


def _names_topic(page: PageRecord, query: str) -> bool:
    if versioned := _versioned_name(query):
        return _uses_name(page, versioned)
    topic = [stem(t) for t in _named_topic(_topic(query))]
    toks = [stem(t) for t in tokenize(" ".join([page.title or "", *(b.text for b in page.blocks[:200])]))]
    return any(toks[i : i + len(topic)] == topic for i in range(len(toks) - len(topic) + 1))


def is_subject_site(url: str, query: str) -> bool:
    """True when the site is named for what the question is about: docs-atlas.example for "Atlas Relay"."""
    topic = _named_topic(_topic(query))
    host = re.split(r"[.-]", (urlparse(url).hostname or "").lower())
    return bool(topic) and len(topic[0]) >= 4 and topic[0] in host


def copied_pages(pages: list[PageRecord]) -> dict[str, int]:
    """Pages of three or more different sites that say the same thing in the same words, by how many say it.

    Five sites repeating one text are one voice, and usually not the one that checked.
    """
    marks: dict[str, tuple[str, set[tuple[str, ...]]]] = {}
    for p in pages:
        toks = tokenize(" ".join(b.text for b in p.blocks[:120] if b.block_type != "heading"))[:1500]
        grams = {tuple(toks[i : i + 4]) for i in range(len(toks) - 3)}
        if len(grams) >= 12:
            marks[p.url] = ((urlparse(p.url).hostname or ""), grams)
    out: dict[str, int] = {}
    for url, (host, grams) in marks.items():
        same = {h for h, g in marks.values() if h != host and len(grams & g) >= 0.55 * min(len(grams), len(g)) and max(len(grams), len(g)) <= 3 * min(len(grams), len(g))}
        if len(same) >= 2:
            out[url] = len(same) + 1
    return out


_MODEL_RE = re.compile(r"\b(?=[A-Za-z-]*\d)(?=\d*[A-Za-z])[A-Za-z]{1,6}-?\d{1,5}[A-Za-z]?\b")


def other_model(page: PageRecord, query: str) -> bool:
    """The page is about the UF-500S where the question names the UF-500."""
    asked = {m.lower() for m in _MODEL_RE.findall(query)}
    if not asked or not page.title:
        return False
    shown = {m.lower() for m in _MODEL_RE.findall(page.title)}
    return bool(shown) and not shown & asked and any(s.startswith(a) or a.startswith(s) for a in asked for s in shown)


_LAW_QUERY_RE = re.compile(r"\b(?:section|schedule|article|clause|regulation|order)\s+\d+|\b[A-Z]\w+\s+(?:Act|Regulations?|Ordinance|Bylaws?)\b")
_LAW_HOST_RE = re.compile(r"(?:^|[.-])(?:legislation|laws?|statutes?|gazette|parliament|gov|legislature|regulations?|register)(?:[.-]|$)", re.I)


def _role_terms(role: str, topic: str = "") -> dict[str, float]:
    r_low = role.lower().strip()
    words = tokenize(r_low)
    terms: dict[str, float] = {}
    for w in _ROLE_KEYWORDS.get(r_low, set()):
        terms[stem(w)] = 1.0
    for w in words:
        for syn in _CUSTOM_ROLE_SYNONYMS.get(w, set()):
            terms.setdefault(stem(syn), 0.7)
    for t in tokenize(topic):
        terms.pop(stem(t), None)  # words of the question itself fit every candidate
    for w in words:
        terms[stem(w)] = 0.3 if w in _ROLE_FILLER else 1.4
    return terms


def role_affinity(role: str | None, pages: list[PageRecord], topic: str = "") -> dict[str, float]:
    """Compare whole pages by how much they speak to a role (0..1 per URL).

    Terms found on every candidate page say nothing about which one suits the
    role, so they are down-weighted by how many candidates share them.
    """
    if not role or role == "anonymous" or len(pages) < 2:
        return {}
    terms = _role_terms(role, topic)
    counts: dict[str, Counter[str]] = {}
    for p in pages:
        c = Counter(stem(t) for b in p.blocks[:400] for t in tokenize(b.text))
        for t in tokenize(f"{p.title} {_url_words(p.url)}"):
            c[stem(t)] += 4
        counts[p.url] = c
    n = len(pages)
    hubs = {p.url: _is_hub(p) for p in pages}
    raw: dict[str, float] = {}
    for url, c in counts.items():
        size = sum(c.values()) or 1
        total = 0.0
        for t, w in terms.items():
            if c.get(t):
                df = sum(1 for o in counts.values() if o.get(t))
                density = c[t] / (size + 150)
                total += w * math.log(1 + (n + 0.5) / df) * density / (density + 0.004)
        raw[url] = total * (0.2 if hubs.get(url) else 1.0)
    best = max(raw.values(), default=0.0)
    return {u: v / best for u, v in raw.items()} if best > 0 else {}


def _url_words(url: str) -> str:
    return re.sub(r"[/_.-]+", " ", urlparse(url).path)


def _title_fit(page: PageRecord, q_set: set[str]) -> float:
    """Boost a page whose whole title is contained in the question."""
    title = re.sub(r"\s*[-|–]\s*Wikipedia.*$", "", page.title or "")
    t = {stem(x) for x in tokenize(title)}
    if not t or not page.title:
        return 1.0
    share = len(t & q_set) / len(t)
    if share >= 0.99 and len(t) >= 2:
        return 1.5 + 0.35 * min(len(t), 6)
    return 1.0 + 0.4 * share


def _date_ordinal(d: str | None) -> int | None:
    if not d or len(d) < 10:
        return None
    try:
        yr, mon, day = int(d[0:4]), int(d[5:7]), int(d[8:10])
        return yr * 10000 + mon * 100 + day
    except ValueError:
        return None


def _on_topic(pages: list[PageRecord], q_set: set[str], options: set[str]) -> dict[str, float]:
    """A careful test of something else must not win. 1.0 = on topic, near 0 = another subject."""
    words = {p.url: {stem(t) for t in tokenize(" ".join([p.title or "", *(b.text for b in p.blocks[:200])]))} for p in pages}
    topic = {t for t in q_set if sum(t in w for w in words.values()) * 2 >= len(pages)}
    out: dict[str, float] = {}
    for p in pages:
        share = len(topic & words[p.url]) / len(topic) if topic else 1.0
        text = " ".join(b.text for b in p.blocks[:200])
        named = sum(1 for o in options if re.search(rf"\b{re.escape(o)}\b", text))
        out[p.url] = 1.0 if named >= 2 else max(0.05, min(1.0, share / 0.6) ** 2)
    return out


def score_blocks(
    query: str,
    pages: list[PageRecord],
    k1: float = 1.5,
    b: float = 0.75,
    role: str | None = None,
) -> list[tuple[Block, PageRecord, float]]:
    """Score every block with BM25Okapi, boosting authoritative/fresh/role-relevant pages."""
    plan = plan_query(query)
    q_tokens = [stem(t) for t in tokenize(plan.core)]
    neg_stems = {stem(t) for t in tokenize(plan.negated)} - set(q_tokens)
    affinity = role_affinity(role, pages, plan.core)
    page_mult: dict[int, float] = {}
    # A question about 1992 or FY2018 must not favour whatever was written last.
    historical = bool(re.search(r"\b(?:1[6-9]|20)\d{2}\b", query)) and not _RECENCY_RE.search(query)
    if not q_tokens or not pages:
        return []
    copies = copied_pages(pages)
    own_site = bool(affinity) and any(is_subject_site(p.url, query) for p in pages)
    role_terms = set(_role_terms(role or "", plan.core)) if own_site else set()
    about_law = bool(_LAW_QUERY_RE.search(query)) and any(_LAW_HOST_RE.search(urlparse(p.url).hostname or "") for p in pages)
    options: set[str] = set()
    topical: dict[str, float] = {}
    if plan.wants_test and len(pages) > 1:
        options = _options(pages)
        topical = _on_topic(pages, {t for t in q_tokens if t.isalpha() and len(t) >= 3}, options)

    # Individual words are not enough for report tables: many rows contain
    # generic terms such as "assets" and "2022". Preserve adjacent query
    # pairs so a row labelled "Total assets" outranks unrelated balance-sheet
    # rows that happen to share the same vocabulary.
    q_pairs = {
        (left, right)
        for left, right in zip(q_tokens, q_tokens[1:])
        if left not in _STOPWORDS and right not in _STOPWORDS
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

        if bm25 <= 0.0 and own_site and block.block_type != "heading" and is_subject_site(page.url, query) and role_terms & set(tf):
            bm25 = 0.2  # the company's terms or limits, written without its name
        if bm25 <= 0.0:
            continue

        # Authority & structure adjustments
        mult = 1.0
        if id(page) not in page_mult:
            pm = _title_fit(page, unique_q) if len(pages) > 1 and "wikipedia.org" in page.url else 1.0
            if page.url in affinity:
                pm *= 0.15 + 3.0 * affinity[page.url] ** 2
            if plan.wants_test and len(pages) > 1:
                pm *= _page_test_evidence(page, plan.core, options) * topical.get(page.url, 1.0)
            if _SELF_STALE_RE.search(" ".join(b.text for b in page.blocks[:60])):
                pm *= 0.3
            if page.url in copies:
                pm *= 0.35
            if own_site and not is_subject_site(page.url, query):
                pm *= 0.35  # what others write about a product comes after what its maker states
            if own_site and not _names_topic(page, query):
                # "Version 5 and your bill" before the general price list.
                pm *= 0.2 if re.search(r"\d", " ".join(_named_topic(_topic(query)))) else 0.6
            if about_law and _LAW_HOST_RE.search(urlparse(page.url).hostname or ""):
                pm *= 3.0  # the law's own text before what is said about it
            if other_model(page, query):
                pm *= 0.35
            if plan.statement:
                name = f"{page.title} {' '.join(page.blocks[0].table_headers) if page.blocks else ''}".lower()
                if any(w in name for w in ("balance sheet", "financial position", "financial condition")) and (
                    "balance" in plan.statement or "position" in plan.statement
                ) and "parenthetical" not in name:
                    pm *= 3.0
            page_mult[id(page)] = pm
        mult *= page_mult[id(page)]
        if plan.wants_table:
            mult *= 1.8 if block.block_type == "table_row" else 0.6
        if neg_stems and block.heading_path:
            head = {stem(t) for t in tokenize(" ".join(block.heading_path[1:]) + " " + block.caption)}
            if len(head & neg_stems) >= min(2, len(neg_stems)):
                mult *= 0.4
        if plan.is_claim and block.heading_path:
            part = block.heading_path[0].lower()
            if "dissent" in part or "concur" in part or "head matter" in part:
                mult *= 0.25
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
        if block.block_type == "table_row":
            mult *= 1.55 if re.search(r"\d", block.text) else 1.25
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
        if _HOLDING_RE.search(block.text):
            mult *= 1.40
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
            if affinity:
                role_mult = max(0.8, min(1.3, role_mult))
            elif role_mult > 1.25:
                role_hits = len(set(toks) & r_kws) + len(set(ctx_toks) & r_kws)
                mult *= 1.0 + min(4.0, role_hits * 0.55)
            elif block.block_type == "table_row" and role_mult < 1.0:
                mult *= 0.65
        mult *= role_mult
        mult *= _keyword_stuffing_penalty(toks)

        score = bm25 * mult
        if affinity:
            # For a role, which page suits the reader matters more than which one
            # repeats the topic words most exactly, so flatten the word score.
            pm = page_mult[id(page)]
            score = (score / pm) ** 0.12 * pm
        elif plan.wants_test and len(pages) > 1:
            # "A choice that rests on a real test": the test decides, not the wording.
            pm = page_mult[id(page)]
            score = (score / pm) ** 0.25 * pm
        scored.append((block, page, score))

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
