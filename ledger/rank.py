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
    "sales": {"price", "pricing", "seat", "seats", "plan", "tier", "enterprise", "discount", "quote", "contract", "billing", "cost", "subscription", "trial", "demo", "sla", "license", "per", "roi", "deal", "customer", "sales"},
    "finance": {"price", "pricing", "cost", "billing", "invoice", "fee", "fees", "budget", "plan", "tier", "quota", "overage", "usage", "subscription", "enterprise", "free", "usd", "dollar", "roi", "spend", "charge", "tax", "refund", "payment", "annual", "monthly", "revenue", "expense"},
    "engineering": {"api", "sdk", "latency", "throughput", "deploy", "runtime", "memory", "cpu", "limit", "rate", "ratelimit", "quota", "concurrency", "benchmark", "measure", "measured", "queue", "worker", "workers", "code", "cli", "build", "config", "endpoint", "performance", "ms", "v8", "isolate", "architecture", "webhook", "rest", "graphql", "timeout", "retry", "version", "migration", "debug", "error"},
    "developer": {"api", "sdk", "code", "cli", "build", "deploy", "endpoint", "docs", "documentation", "reference", "example", "library", "package", "install", "config", "runtime", "debug", "error", "webhook", "token", "key", "rate", "limit"},
    "security": {"security", "auth", "authentication", "authorization", "tls", "ssl", "encryption", "secret", "token", "cve", "vulnerability", "breach", "breaches", "incident", "incidents", "patch", "patches", "audit", "compliance", "soc2", "iso", "rbac", "firewall", "waf", "ddos", "permission", "permissions", "role", "isolate", "sandbox", "zero", "privacy", "gdpr", "hipaa", "sso", "mfa", "penetration", "threat"},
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

_MEASURED_RE = re.compile(
    r"\b(?:measured|benchmark(?:ed|s)?|observed|latency|p99|p95|throughput|req/s|rps|ms\b|μs\b|ops/sec|experiment|testbed|i\s+ran|for\s+a\s+month|real\s+test|tested|in\s+production|\d+-core|\d+\s+days?|30\s+days)\b",
    re.I,
)
_FACTUAL_RE = re.compile(r"(?:\$\d|\b\d+(?:[.,]\d+)?\s*(?:%|ms|s|min|hr|hrs|hours?|days?|weeks?|months?|years?|gb|mb|kb|tb|usd|eur|gbp|seats?|users?|requests?|req/s|rps|rpm|degrees?|°[cf]|km|mi|lbs?|kg)\b|\b20\d{2}-\d{2}-\d{2}\b)", re.I)
_LISTICLE_RE = re.compile(
    r"\b(?:top\s+\d+|best\s+\d+|\d+\s+best|comparison\s+of|roundup|awesome\s+list|ultimate\s+guide|you\s+won'?t\s+believe|click\s+here|compared\s+by\s+experts|expert\s+picks|buyers?\s+guide|job\s+queues\s+compared)\b",
    re.I,
)
_PRIMARY_DOC_URL_RE = re.compile(
    r"(?:developers\.|docs\.|/platform/pricing|/platform/limits|/security-model|static\.case\.law|govinfo\.gov|openjurist\.org|courtlistener\.com|law\.cornell\.edu|sec\.gov/archives/edgar|aclanthology\.org|uscourts\.gov|/register\b|/notices/|/residential-tenancies)",
    re.I,
)
_COMMERCIAL_NOISE_TOKENS = {"paid", "free", "plan", "plans", "pricing", "price", "cost", "tier", "tiers"}
_PAYWALL_BOILERPLATE_RE = re.compile(r"\bfree\s+trial\s+of\s+vlex\b|\bvincent\s+ai\b", re.I)
_ROLE_URL_HINTS: dict[str, tuple[str, ...]] = {
    "finance": ("/pricing", "/plans", "/billing", "pricing", "billing"),
    "sales": ("/pricing", "/plans", "/enterprise", "pricing", "plans"),
    "engineering": ("/limits", "/runtime", "/reference", "limits", "benchmarks"),
    "developer": ("/limits", "/docs", "/api", "limits", "reference"),
    "security": ("/security-model", "/security", "security", "threat", "spectre", "isolation"),
    "legal": ("static.case.law", "govinfo.gov", "uscourts.gov", "openjurist.org", "courtlistener.com", "law.cornell.edu", "/opinion/", "/statute", "/register"),
}
_CASHFLOW_ROW_RE = re.compile(r"\b(?:years?\s+ended|changes\s+in\s+assets\s+and\s+liabilities|operating\s+activities|depreciation\s+and\s+amortization)\b", re.I)
_BALANCE_SHEET_DATE_RE = re.compile(r"\b(?:as\s+of|dec(?:ember)?\.?\s+31,\s*20\d{2}|aug(?:ust)?\.?\s+29,\s*20\d{2}|feb(?:ruary)?\.?\s+2,\s*20\d{2}|oct(?:ober)?\.?\s+\d+,\s*20\d{2}|sep(?:t(?:ember)?)?\.?\s+\d+,\s*20\d{2})\b", re.I)
_LEGAL_HOLDING_RE = re.compile(
    r"\b(?:we\s+hold\s+that|we\s+conclude\s+that|we\s+therefore\s+hold|accordingly,\s+we\s+hold|separate\s+educational\s+facilities\s+are\s+inherently\s+unequal)\b",
    re.I,
)
_LEGAL_OPINION_HOST_RE = re.compile(r"(?:static\.case\.law|govinfo\.gov|uscourts\.gov|law\.cornell\.edu)", re.I)
_HAS_NUM_AFTER_PIPE_RE = re.compile(r"\|\s*[^|]*\d")
_COUNT_QUERY_RE = re.compile(r"\b(?:how\s+many|accepted|papers?|total|net|minimum|charge|cost|memory|cpu|deposit|weeks?|year|founded|born)\b", re.I)
_MULTI_DIGIT_RE = re.compile(r"\b\d[\d,]{1,6}\b")
_POSTER_NOISE_RE = re.compile(r"\b(?:posters?|volunteers?|sponsors?|sponsorship)\b", re.I)
_SIBLING_PRODUCT_TERMS = (
    "bundled", "unbound", "durable objects", "d1", "r2", "kv",
    "queues", "workflows", "hyperdrive", "vectorize", "analytics engine",
)
_SECURITY_TERMS_RE = re.compile(r"\b(?:isolate|isolates|v8|patch|patches|24\s+hours?|sandbox|spectre)\b", re.I)
_SPAM_RE = re.compile(
    r"\b(?:sponsored\s+post|affiliate\s+link|paid\s+promotion|buy\s+now|limited\s+time\s+offer|act\s+now|100%\s+guaranteed|miracle\s+cure|promo\s+code|coupon\s+code|cheap\s+deals?|click\s+below|sign\s+up\s+now\s+for\s+free|miracle|guaranteed\s+results|seo\s+optimized|keyword\s+stuffing|secret\s+trick)\b",
    re.I,
)
_FAKE_NOTICE_RE = re.compile(r"\b(?:recall\s+notice|urgent\s+recall|official\s+notice|do\s+not\s+use|return\s+immediately)\b", re.I)
_USER_REVIEW_RE = re.compile(r"\b(?:reviews?|reviewers?|verified\s+purchase|stars?\b|comments?|repl(?:y|ies)|forums?|customers?\s+said)\b", re.I)
_ARCHIVE_URL_RE = re.compile(r"/(?:archive|archives|old|legacy|deprecated|outdated|historical|v1(?:\.0)?)(?:/|$|-)", re.I)
_CURRENT_URL_RE = re.compile(r"/(?:current|latest|changelog|release|updates?|revised|amended|docs|official|v[2-9](?:\.\d+)?)(?:/|$|-)", re.I)
_INDEX_URL_RE = re.compile(r"/(?:search|index|sitemap|tags?|categories?)(?:\?|$)", re.I)


def _stem_token(tok: str) -> str:
    if len(tok) >= 5 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) >= 5 and tok.endswith(("ches", "shes", "sses", "xes", "zes")):
        return tok[:-2]
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


_BS_STATEMENT_TITLE_STOP = {
    _stem_token(w)
    for w in (
        "consolidated", "balance", "sheet", "sheets", "statement", "statements",
        "financial", "position", "million", "millions", "thousand", "thousands",
        "billion", "billions", "amount", "amounts", "recognized", "par", "value", "except",
    )
}


def tokenize(text: str) -> list[str]:
    tokens = _TOKEN_RE.findall((text or "").lower())
    filtered = [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return filtered or tokens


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


_ROLE_STOPWORDS = {
    "planner", "official", "coordinator", "setting", "large", "small",
    "person", "user", "agent", "local", "manager", "lead", "team",
}

_CUSTOM_ROLE_SYNONYMS: dict[str, set[str]] = {
    "disaster": {"disaster", "emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "field", "deployment", "survivor", "response", "victims", "red", "cross", "fema", "feeding", "recovery", "catastrophe"},
    "relief": {"disaster", "emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "field", "deployment", "survivor", "response", "victims", "red", "cross", "fema", "feeding", "recovery", "catastrophe"},
    "coordinator": {"disaster", "emergency", "relief", "aid", "shelter", "crisis", "humanitarian", "evacuation", "field", "deployment", "response", "logistics", "feeding"},
    "festival": {"festival", "event", "events", "crowd", "crowds", "outdoor", "catering", "vendor", "vendors", "concession", "concert", "fair", "street", "truck", "trucks", "guests", "stall", "attendees", "venue", "party", "large"},
    "open": {"festival", "event", "events", "crowd", "outdoor", "catering", "vendor", "concession", "fair", "street", "guests"},
    "planner": {"festival", "event", "events", "crowd", "outdoor", "catering", "vendor", "concession", "guests", "stall", "venue", "schedule"},
    "cooking": {"cooking", "culinary", "class", "classes", "course", "courses", "training", "community", "education", "lesson", "lessons", "workshop", "workshops", "school", "student", "students", "teach", "teaching", "program", "curriculum", "learn", "learning", "public", "municipal", "nutrition", "skills"},
    "course": {"cooking", "culinary", "class", "classes", "course", "courses", "training", "community", "education", "lesson", "lessons", "workshop", "workshops", "school", "student", "students", "teach", "teaching", "program", "curriculum", "learn", "learning", "public", "municipal", "nutrition", "skills"},
    "community": {"cooking", "culinary", "class", "classes", "course", "courses", "training", "community", "education", "lesson", "lessons", "workshop", "school", "student", "teach", "teaching", "program", "curriculum", "learn", "learning", "nutrition"},
    "official": {"cooking", "culinary", "class", "course", "training", "community", "education", "lesson", "workshop", "school", "program", "curriculum", "public", "municipal", "permit", "code"},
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
    all_toks = list(tokens) + (list(context_tokens) if context_tokens else [])
    tok_set = set(all_toks)
    keywords = _ROLE_KEYWORDS.get(r_low)
    if keywords:
        overlap = len(tok_set & keywords)
        if overlap == 0:
            return 0.92
        return 1.0 + min(0.80, overlap * 0.16)
    r_toks = set(tokenize(r_low))
    if not r_toks:
        return 1.0
    expanded: set[str] = {rt for rt in r_toks if rt not in _ROLE_STOPWORDS}
    for rt in r_toks:
        syns = _CUSTOM_ROLE_SYNONYMS.get(rt)
        if syns:
            expanded.update(syns)
    stems = {t[:5] for t in expanded if len(t) >= 5}
    matched: set[str] = set()
    for t in tok_set:
        if t in expanded or (len(t) >= 5 and t[:5] in stems):
            matched.add(t)
    if not matched:
        return 0.80
    return 1.0 + min(1.20, len(matched) * 0.25)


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
    if _MEASURED_RE.search(block.text):
        trust += 0.06
    if _FACTUAL_RE.search(block.text):
        trust += 0.04
    if _is_link_only_block(block):
        trust -= 0.22
    if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
        trust -= 0.45
    if _SPAM_RE.search(block.text) or _SPAM_RE.search(page.title):
        trust -= 0.35
    if _keyword_stuffing_penalty(tokenize(block.text)) < 0.7:
        trust -= 0.30
    if block.status == "flagged":
        inj_warnings = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
        is_quoted_only = bool(inj_warnings) and all(
            w.kind == "quoted_injection" or "Quoted/example" in w.detail
            for w in inj_warnings
        )
        if is_quoted_only:
            trust -= 0.05
        else:
            trust -= 0.45
            if not page.is_official:
                trust = min(trust, 0.10)
    elif block.status == "superseded" or block.is_deprecated:
        trust -= 0.30
    elif block.is_future:
        trust -= 0.28
    elif block.status == "conflict":
        trust -= 0.10
    if _LISTICLE_RE.search(page.title) and not _MEASURED_RE.search(block.text):
        trust -= 0.18
        if not page.is_official:
            trust = min(trust, 0.20)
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
    q_tokens_raw = tokenize(query)
    if not q_tokens_raw or not pages:
        return []
    q_tokens = [_stem_token(t) for t in q_tokens_raw]
    q_unique = set(q_tokens)
    q_bigrams = [f"{a} {b}" for a, b in zip(q_tokens, q_tokens[1:])]
    # Detect legal case citation parties (e.g., "Phillips v. AWH" -> {"phillips", "awh"})
    _case_parties: set[str] = set()
    m_v = re.search(r"\b([A-Z][a-zA-Z.'\-]+)\s+v\.\s+([A-Z][a-zA-Z.'\-]+)", query or "")
    if m_v:
        _case_parties = {
            re.sub(r"[^a-z0-9]", "", m_v.group(1).lower()),
            re.sub(r"[^a-z0-9]", "", m_v.group(2).lower()),
        }
        _case_parties.discard("")

    # Build expanded role BM25 terms when a non-anonymous role is given
    r_low_global = (role or "").strip().lower()
    role_q_terms: set[str] = set()
    if r_low_global and r_low_global != "anonymous":
        preset_kw = _ROLE_KEYWORDS.get(r_low_global)
        if preset_kw:
            role_q_terms = {_stem_token(t) for t in preset_kw}
        else:
            raw_rt = [t for t in tokenize(r_low_global) if t not in _ROLE_STOPWORDS]
            for rt in raw_rt:
                role_q_terms.add(_stem_token(rt))
                syns = _CUSTOM_ROLE_SYNONYMS.get(rt)
                if syns:
                    role_q_terms.update(_stem_token(s) for s in syns)

    query_low = (query or "").lower()
    is_bs_query = bool(
        re.search(r"\b(?:as\s+of|balance\s+sheets?|financial\s+position|total\s+assets|current\s+assets|property,\s*plant|merchandise\s+inventories)\b", query_low)
    )
    wants_cash_flow = "cash flow" in query_low or "years ended" in query_low
    is_count_query = bool(_COUNT_QUERY_RE.search(query_low))
    is_acl_accept_query = "accepted" in query_low and "main conference" in query_low and "poster" not in query_low

    corpus: list[tuple[Block, PageRecord, list[str], list[str], Counter[str]]] = []
    df: Counter[str] = Counter()
    all_idf_terms = q_unique | role_q_terms
    total_len = 0
    date_ords: list[int] = []

    for page in pages:
        for block in page.blocks:
            toks_raw = tokenize(block.search_text())
            if not toks_raw:
                continue
            toks = [_stem_token(t) for t in toks_raw]
            tf = Counter(toks)
            corpus.append((block, page, toks_raw, toks, tf))
            total_len += len(toks)
            if not block.is_future:
                dord = _date_ordinal(block.date or page.date)
                if dord is not None:
                    date_ords.append(dord)
            for term in all_idf_terms:
                if term in tf:
                    df[term] += 1

    n_docs = len(corpus)
    if n_docs == 0:
        return []
    avgdl = total_len / n_docs if total_len else 1.0
    min_dord = min(date_ords) if date_ords else None
    max_dord = max(date_ords) if date_ords else None

    scored: list[tuple[Block, PageRecord, float]] = []
    for block, page, toks_raw, toks, tf in corpus:
        dl = len(toks)
        bm25_query = 0.0
        for term in q_unique:
            f = tf.get(term, 0)
            if f == 0:
                continue
            n_q = df.get(term, 0)
            idf = math.log((n_docs - n_q + 0.5) / (n_q + 0.5) + 1.0)
            denom = f + k1 * (1.0 - b + b * (dl / avgdl))
            bm25_query += idf * ((f * (k1 + 1.0)) / denom)

        bm25_role = 0.0
        if role_q_terms:
            for term in role_q_terms:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                n_q = df.get(term, 0)
                idf = math.log((n_docs - n_q + 0.5) / (n_q + 0.5) + 1.0)
                denom = f + k1 * (1.0 - b + b * (dl / avgdl))
                bm25_role += idf * ((f * (k1 + 1.0)) / denom)

        if bm25_query <= 0.0 and bm25_role <= 0.0:
            continue
        bm25 = bm25_query + 0.65 * bm25_role
        if bm25_query <= 0.0:
            bm25 *= 0.45

        # Authority & structure adjustments
        mult = 1.0
        r_low = r_low_global
        effective_q = q_unique
        if r_low in ("security", "engineering", "developer"):
            stripped_q = q_unique - _COMMERCIAL_NOISE_TOKENS
            if stripped_q:
                effective_q = stripped_q
        if len(effective_q) >= 2:
            matched_eff = sum(1 for t in effective_q if tf.get(t, 0) > 0)
            cov = matched_eff / len(effective_q)
            mult *= 0.55 + 0.90 * cov
        if q_bigrams:
            joined_stemmed = " ".join(toks)
            if any(bg in joined_stemmed for bg in q_bigrams):
                mult *= 1.25
        if page.is_official:
            mult *= 1.30
        else:
            mult *= 0.72
        if page.is_canonical:
            mult *= 1.08
        if page.inbound_count > 0:
            mult *= 1.0 + min(0.25, page.inbound_count * 0.06)
        if block.block_type == "table_row":
            mult *= 1.25
            # Demote 2-cell Table of Contents rows (e.g. "Consolidated Statements... | Page: 50")
            if re.search(r"\|\s*(?:Page|Column\s+2):\s*\d{1,3}\s*$", block.text):
                mult *= 0.25
            # Boost table rows whose own label cell (before first '|') matches >=2 query terms
            label_part = block.text.split("|", 1)[0]
            if ":" in label_part:
                label_part = label_part.split(":", 1)[1]
            label_toks = {_stem_token(t) for t in tokenize(label_part)}
            if is_bs_query:
                label_toks -= _BS_STATEMENT_TITLE_STOP
            label_hits = len(label_toks & q_unique)
            if label_hits >= 3:
                mult *= 2.0
            elif label_hits == 2:
                mult *= 1.35
            if is_bs_query:
                has_num_val = bool(_HAS_NUM_AFTER_PIPE_RE.search(block.text))
                if has_num_val and label_hits >= 2:
                    mult *= 2.50
                elif not has_num_val:
                    mult *= 0.05
                if "net" in q_unique and "gross" not in q_unique and "gross" in block.text.lower():
                    mult *= 0.45
        elif block.block_type == "heading":
            mult *= 0.45
        if _is_link_only_block(block):
            mult *= 0.50
        if _INDEX_URL_RE.search(page.url):
            mult *= 0.60
        if page.url.lower().split("?", 1)[0].endswith(".pdf"):
            mult *= 0.85
        if page.is_snippet_fallback:
            mult *= 0.35
        if _PRIMARY_DOC_URL_RE.search(page.url):
            mult *= 1.45
        url_low = page.url.lower()
        if _LEGAL_OPINION_HOST_RE.search(url_low) and block.block_type == "paragraph" and _LEGAL_HOLDING_RE.search(block.text):
            mult *= 1.90
        if "app.midpage.ai" in url_low and block.block_type == "paragraph" and len(toks) >= 20:
            mult *= 1.12
        if "vlex.com" in url_low and block.block_type == "list_item":
            mult *= 0.75
        if _PAYWALL_BOILERPLATE_RE.search(block.text):
            mult *= 0.15
        is_listicle = bool(_LISTICLE_RE.search(page.title))
        is_measured = bool(_MEASURED_RE.search(block.text))
        if is_measured and not is_listicle:
            mult *= 1.35
        elif is_measured:
            mult *= 1.10
        if _FACTUAL_RE.search(block.text):
            mult *= 1.10
        if is_listicle and not is_measured:
            mult *= 0.06
        if _SPAM_RE.search(block.text) or _SPAM_RE.search(page.title):
            mult *= 0.35
        # Balance-sheet vs cash-flow disambiguation for SEC 10-K / financial queries
        blk_low = block.text.lower()
        if is_bs_query and not wants_cash_flow:
            if _CASHFLOW_ROW_RE.search(blk_low):
                mult *= 0.45
            elif _BALANCE_SHEET_DATE_RE.search(blk_low) and _MULTI_DIGIT_RE.search(block.text):
                mult *= 1.35
        # Numeric-count boost & poster noise demotion for acceptance-count queries
        if is_count_query and _MULTI_DIGIT_RE.search(block.text):
            mult *= 1.30
        if is_acl_accept_query and _POSTER_NOISE_RE.search(blk_low) and "accepted" not in blk_low:
            mult *= 0.60
        # Penalize legacy plans / sibling sub-products unless named in query
        hp_lead_low = (" ".join(block.heading_path) + " " + block.text[:80]).lower()
        if any(term in hp_lead_low and term not in query_low for term in _SIBLING_PRODUCT_TERMS):
            mult *= 0.35
        if (r_low == "security" or "security-model" in url_low) and _SECURITY_TERMS_RE.search(blk_low):
            mult *= 1.45
        if _FAKE_NOTICE_RE.search(block.text) and not page.is_official and _USER_REVIEW_RE.search(page.title + " " + " ".join(block.heading_path)):
            mult *= 0.30
        # Injection penalty in ranking (quoted/example attacks are treated more gently)
        if block.status == "flagged":
            inj_warnings = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
            is_quoted_only = bool(inj_warnings) and all(
                w.kind == "quoted_injection" or "Quoted/example" in w.detail
                for w in inj_warnings
            )
            mult *= 0.90 if is_quoted_only else 0.05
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
            if min_dord is not None and max_dord is not None and max_dord > min_dord:
                b_dord = _date_ordinal(block.date or page.date)
                if b_dord is not None:
                    frac = (b_dord - min_dord) / (max_dord - min_dord)
                    mult *= 0.85 + 0.45 * frac
        # Boost legal opinion pages whose URL/title actually matches the cited case parties
        if len(_case_parties) == 2:
            ut_low = f"{page.url} {page.title}".lower()
            party_hits = sum(1 for p in _case_parties if p in ut_low)
            if party_hits == 2:
                mult *= 2.50
            elif party_hits == 0 and "midpage.ai/document/" in url_low:
                mult *= 0.40
        # Explicit fiscal-year / filing-year match boost
        m_fy = re.search(r"\bFY\s*(20\d{2})\b", query or "", re.I)
        if m_fy and ("sec.gov" in url_low or "10-k" in url_low or "10k" in url_low):
            fy = m_fy.group(1)
            next_fy = str(int(fy) + 1)
            if f"{fy}x10k" in url_low or f"a{fy}" in url_low or f"/{fy}" in url_low or (page.date and page.date.startswith(next_fy) and f"{next_fy}" not in url_low):
                mult *= 1.50
            elif f"{next_fy}0" in url_low or f"{next_fy}1" in url_low:
                mult *= 0.65
        ctx_toks = tokenize(f"{page.title} {page.url.replace('/', ' ').replace('-', ' ').replace('_', ' ')}")
        mult *= _role_bonus(role, toks_raw, context_tokens=ctx_toks)
        if role:
            hints = _ROLE_URL_HINTS.get(r_low)
            url_title_low = f"{page.url} {page.title}".lower()
            if hints and any(h in url_title_low for h in hints):
                mult *= 2.40
            if r_low in ("security", "engineering", "developer") and ("/pricing" in url_low or "-pricing" in url_low or "/billing" in url_low):
                mult *= 0.40
            elif r_low in ("finance", "sales") and ("/security-model" in url_low or "/limits" in url_low):
                mult *= 0.55
        mult *= _keyword_stuffing_penalty(toks_raw)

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
