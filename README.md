# Ledger

![Contract](https://img.shields.io/badge/contract-agent--search%2F1-0B3D91?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-0.135.1-009688?style=flat-square)
![Node](https://img.shields.io/badge/node-22%2B-339933?style=flat-square)
![Tests](https://img.shields.io/badge/pytest-6%2F6%20passed-106B45?style=flat-square)
![Benchmark](https://img.shields.io/badge/checker-15%2F15%20passed-106B45?style=flat-square)
![LLM Dependency](https://img.shields.io/badge/LLM%20%2F%20API-none-5B6B80?style=flat-square)

**Ledger** is a deterministic, local evidence engine implementing the `agent-search/1` HTTP contract for Hack the Flame 2.0. Rather than generating prose answers or relying on external language models, Ledger discovers pages, strips hidden prompt-injection payloads, extracts structured blocks with content-derived identifiers, ranks them with BM25Okapi, and reports freshness, conflicts, and security warnings alongside every citation.

---

## Table of Contents

- [Core Principles](#core-principles)
- [System Architecture](#system-architecture)
- [Request Lifecycle](#request-lifecycle)
- [Data Model](#data-model)
- [Technical Subsystems](#technical-subsystems)
- [API Contract](#api-contract)
- [Configuration](#configuration)
- [Quick Start](#quick-start)
- [Testing and Benchmarks](#testing-and-benchmarks)
- [Demo Evidence Viewer](#demo-evidence-viewer)
- [Repository Layout](#repository-layout)
- [Open Contract Questions](#open-contract-questions)

---

## Core Principles

1. **Evidence, not synthesis.** Calling agents receive atomic, cited blocks (`heading`, `paragraph`, `list_item`, `table_row`) with URL, position, version, date, links, aliases, and warnings.
2. **Zero model or paid API dependency.** Ranking, freshness resolution, alias extraction, and injection filtering execute deterministically in pure Python.
3. **Ephemeral per-role isolation.** All indexes and caches live strictly in memory and are partitioned by normalized caller `role`. No state persists across runs.
4. **Hard contract safety.** Endpoints listen on `127.0.0.1:8787`, never emit HTTP redirects, never emit a top-level `error` field, enforce byte limits (`64 KB` for `/find` and `/inspect`, `256 KB` for `/open`), and return valid JSON under partial failures.

---

## System Architecture

```mermaid
flowchart TD
    Agent["Calling Agent"] --> API["FastAPI Adapter (/find, /inspect, /open)"]
    Viewer["Demo Evidence Viewer (127.0.0.1:8788)"] --> API
    API --> Guard["Deadline & Byte-Cap Guard"]
    Guard --> Disc["Discovery Frontier (robots.txt, sitemap.xml, BFS)"]
    Disc --> Fetch["Async HTTP Fetcher (httpx)"]
    Fetch -->|"JS shell detected"| Render["Playwright Chromium Fallback (per-role context)"]
    Fetch --> Extract["Block Extractor (lxml, table expansion, slice_id)"]
    Render --> Extract
    Extract --> Safety["Injection Filter (DOM, CSS, comments, command flags)"]
    Safety --> Index[("Per-Role In-Memory Index")]
    Index --> Fresh["Freshness & Conflict Analyzer"]
    Index --> Rank["BM25Okapi Ranker"]
    Fresh --> API
    Rank --> API
    API --> Trace["In-Memory Trace Ring Buffer"]
    Trace --> Viewer
    Fetch --> Sites["Allowed Target Origins"]
    Render --> Sites
```

---

## Request Lifecycle

The standard agent workflow chains `/find` to locate candidate sources, `/inspect` to read a page outline without loading full content, and `/open` to retrieve a single block by `slice_id`.

```mermaid
sequenceDiagram
    participant A as Calling Agent
    participant E as Ledger Engine (:8787)
    participant S as Target Origin

    A->>E: POST /find {contract, query, role, freshness}
    E->>S: GET /robots.txt, /sitemap.xml
    E->>S: GET pages (priority queue, role header)
    S-->>E: HTML / XML responses
    Note over E: Sanitize -> Extract -> Index(role) -> Freshness -> BM25
    E-->>A: 200 OK {results, warnings} (<= 64 KB)

    A->>E: POST /inspect {contract, url, query}
    Note over E: Lookup role policy or refetch on demand
    E-->>A: 200 OK {outline[slice_id], warnings} (<= 64 KB)

    A->>E: POST /open {contract, url, slice_id}
    E-->>A: 200 OK {slice_id, content, warnings} (<= 256 KB)
```

---

## Data Model

```mermaid
erDiagram
    ROLE_INDEX ||--o{ PAGE_RECORD : holds
    PAGE_RECORD ||--o{ BLOCK : contains
    PAGE_RECORD ||--o{ WARNING_ITEM : carries
    BLOCK ||--o{ LINK_REF : lists
    BLOCK ||--o{ WARNING_ITEM : carries

    ROLE_INDEX {
        string role
    }
    PAGE_RECORD {
        string url
        string canonical_url
        string title
        string version
        string date
        bool is_official
        bool is_canonical
        bool rendered_with_js
        int dropped_hidden_count
        int inbound_count
    }
    BLOCK {
        string slice_id
        string block_type
        int position
        string text
        string status
        string version
        string date
        bool is_deprecated
        bool is_future
    }
    LINK_REF {
        string name
        string url
        bool off_origin
    }
    WARNING_ITEM {
        string kind
        string detail
    }
```

### Deterministic `slice_id` Generation

`slice_id` is derived strictly from content so that insertions or deletions elsewhere on a page do not invalidate references to unchanged blocks:

```text
slice_id = "blk_" + sha256(
    block_type + "|" +
    " > ".join(heading_path) + "|" +
    ", ".join(table_headers) + "|" +
    normalized_text.lower() + "|" +
    str(occurrence)
)[:12]
```

`position` is stored on each `Block` for ordering and citation metadata, and is excluded from the hash.

---

## Technical Subsystems

### 1. Discovery (`ledger/discover.py`)
- Reads `/robots.txt` for `Sitemap:` directives and fetches `/sitemap.xml`.
- Maintains a min-heap priority queue ordered by query-token overlap with anchor text and URL path, with small bonuses for documentation and release keywords (`changelog`, `release`, `current`, `latest`, `docs`, `pricing`, `plan`, `limit`).
- Enforces `max_pages` (default `40`), `max_depth` (default `3`), allowed origin restrictions, and remaining request deadline.

### 2. Fetching and JS Fallback (`ledger/fetch.py`)
- Shared `httpx.AsyncClient` with `follow_redirects=False` and manual redirect loop capped at `max_redirects` (default `3`).
- In-flight request deduplication keyed by `(url, normalized_role)`.
- Cross-origin credential safety: `X-Ledger-Role` is sent only to the initial request origin and stripped on cross-origin hops.
- Optional Playwright Chromium fallback triggers when HTML matches script-shell heuristics (`#app`, `#root`, `__next`, `<noscript>` with low visible text, or inline hidden `<style>` rules) and sufficient deadline budget remains. Each role receives an isolated browser context, with automatic browser restart on failure.

### 3. Injection Filtering (`ledger/safety.py`)
- Removes HTML comments and non-content elements (`script`, `style`, `noscript`, `template`, `svg`, `iframe`, `head`).
- Parses `<style>` blocks for class/ID selectors declaring `display: none`, `visibility: hidden`, or `opacity: 0`.
- Drops nodes with `hidden`, `aria-hidden="true"`, utility classes (`sr-only`, `visually-hidden`, `d-none`), tiny font sizes (`<= 2.5px`), or off-screen positioning (`left/top/text-indent/margin-left: -100px` or further).
- Preserves disclosure panels (`<details>`, `role="tabpanel"`, `aria-controls` / `data-target` targets) when backed by a visible control.
- Scans surviving text for command-like prompt-injection phrases (e.g., overriding prior instructions, referencing system prompts, requesting credential disclosure). Matches are annotated with `WarningItem(kind="injection_flag")` rather than silently deleted, preserving legitimate documentation.

### 4. Block Extraction (`ledger/extract.py`)
- Document-order traversal using `lxml.html` preserving the active heading hierarchy (`h1`–`h6`).
- Table normalization expands `rowspan` and `colspan` cells and attaches column headers directly to each row (`Header: Value | ...`).
- Extracts outbound links (`off_origin` marked without fetching external hosts), named entities, and aliases (`also called`, `also known as`, `aka`, `formerly`, `Alias:`).

### 5. Ranking (`ledger/rank.py`)
Blocks are scored with pure-Python BM25Okapi ($k_1 = 1.5$, $b = 0.75$):

$$\text{score}(D, Q) = \left(\sum_{t \in Q} \text{IDF}(t) \cdot \frac{f(t, D)(k_1 + 1)}{f(t, D) + k_1 \left(1 - b + b \cdot \frac{|D|}{\text{avgdl}}\right)}\right) \cdot M(D)$$

Where the multiplier $M(D)$ combines:
- Official source boost (`1.20x`) and canonical URL boost (`1.08x`).
- Inbound internal link boost (`+0.06x` per link, capped at `+0.25x`).
- Block-type weighting: `table_row` (`1.25x`), `heading` (`0.45x` to avoid returning bare titles instead of data blocks). Headings also omit `heading_path` from `search_text()` to prevent double-counting.
- Freshness penalties: future-dated (`0.60x`), deprecated/superseded (`0.85x`).
- Keyword-stuffing penalty when a single token exceeds `18%` (`0.72x`) or `25%` (`0.45x`) of a block with 12+ tokens.

`/find` returns the single highest-scoring block per source URL.

### 6. Freshness and Conflicts (`ledger/fresh.py`)
- Extracts ISO dates (`YYYY-MM-DD`), long/DMY dates (`October 1, 2026`, `1 Oct 2026`), version tokens (`v2.4`, `version 3`), and deprecation phrases.
- Future-dated blocks (relative to system date or `LEDGER_TODAY`) receive `kind="future_dated"` and are excluded from overriding current values.
- When numeric claims for the same metric disagree:
  - **Official vs. non-official disagreement:** both blocks are marked `conflict` so spam or rumors never override official documentation.
  - **Newer official date/version or explicit deprecation:** older blocks are marked `superseded`.
  - **Ambiguous tie:** differing blocks are marked `conflict`.

### 7. Role Isolation Policy (`ledger/index.py`)
`IndexStore` maintains an independent `RoleIndex` per normalized role (`missing`/`empty` resolves to `anonymous`). For unscoped `/inspect` and `/open` requests (which carry no `role` in `agent-search/1`):
1. Serve from the `anonymous` index if present.
2. Otherwise, if exactly one role has indexed the URL, serve that view with a `role_inferred` warning.
3. Otherwise, return empty content with a `role_ambiguous` warning.

Redirecting URLs are stored under their request URL and do not overwrite an already indexed canonical page entry.

### 8. Deadline and Byte-Cap Guard (`ledger/guard.py`)
- Monotonic `Deadline` tracks remaining time across discovery, fetching, and rendering.
- `cap_find_response` trims lowest-ranked results until UTF-8 JSON size is `<= 65536` bytes.
- `cap_inspect_response` trims trailing outline items until `<= 65536` bytes and appends a `truncated` warning.
- `cap_open_response` binary-searches a whitespace-aligned boundary until `<= 262144` bytes and appends a `truncated` warning.
- Every response strips any top-level `error` key.

---

## API Contract

| Method | Endpoint | Request Body | Required Reply Fields | Max Size |
|---|---|---|---|---|
| `POST` | `/find` | `contract`, `query`, `role`, `freshness`, optional `seeds` | `contract`, `results`, `warnings` | 64 KB |
| `POST` | `/inspect` | `contract`, `url`, `query`, optional `role` | `contract`, `outline` (`slice_id`), `warnings` | 64 KB |
| `POST` | `/open` | `contract`, `url`, `slice_id`, optional `role` | `contract`, `slice_id`, `content`, `warnings` | 256 KB |
| `GET` | `/health` | None | `status`, `contract`, `seeds` | Uncapped |
| `GET` | `/trace` | None | `events` (in-memory ring buffer) | Uncapped |

---

## Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `LEDGER_SEEDS` | `""` | Comma-separated starting URLs for discovery |
| `LEDGER_ALLOWED_ORIGINS` | Origins from `LEDGER_SEEDS` | Allowed fetch origins (empty allows any HTTP(S) origin) |
| `LEDGER_ALLOW_PRIVATE_HOSTS` | `1` | Allow loopback/private hosts (`1` for local test sites, set `0` to restrict) |
| `LEDGER_MAX_PAGES` | `40` | Maximum pages fetched per `/find` discovery pass |
| `LEDGER_MAX_DEPTH` | `3` | Maximum link-following depth from seed URLs |
| `LEDGER_MAX_REDIRECTS` | `3` | Maximum HTTP redirects followed per target fetch |
| `LEDGER_REQUEST_TIMEOUT_S` | `18.0` | End-to-end request deadline budget in seconds |
| `LEDGER_FETCH_TIMEOUT_S` | `4.0` | Per-page HTTP fetch timeout in seconds |
| `LEDGER_RENDER_TIMEOUT_S` | `6.0` | Per-page Playwright render timeout in seconds |
| `LEDGER_ENABLE_JS_RENDER` | `1` | Enable optional Playwright Chromium fallback |
| `LEDGER_ROLE_HEADER` | `X-Ledger-Role` | HTTP header used to forward caller role on same-origin fetches |
| `LEDGER_TODAY` | System date | Optional ISO date override (`YYYY-MM-DD`) for deterministic testing |

---

## Quick Start

### Option 1: Launch All Three Services (Windows PowerShell)

Starts the randomized test sites (`:8790`), Ledger engine (`:8787`), and Demo Evidence Viewer (`:8788`) in three separate terminal windows:

```powershell
.\start-all.ps1
# Optional: custom seed and auto-open browser
.\start-all.ps1 -Seed 99 -OpenBrowser
```

### Option 2: Manual Launch

```powershell
# Terminal 1: Randomized test sites
python -m testsites.server --port 8790 --seed 42

# Terminal 2: Ledger engine
$env:LEDGER_SEEDS="http://127.0.0.1:8790"
python server.py --port 8787

# Terminal 3: Demo Evidence Viewer
python viewer/server.py --port 8788 --engine http://127.0.0.1:8787
```

---

## Testing and Benchmarks

### Automated Unit Tests

```powershell
python -m pytest -v
```

### Detailed 15-Case Evaluation + Official Smoke Check

`run-bench.ps1` runs `checker.py` (printing expected values, actual results, and per-case latency across all 6 evaluation areas) and then executes `docs/run-benchmark.sh` in `MODE=check` (automatically launching a temporary test site on `:8790` if none is running):

```powershell
.\run-bench.ps1
.\run-bench.ps1 -Seed 99
.\run-bench.ps1 -SkipDetailed
.\run-bench.ps1 -Mode practice -Name "Siddhant" -Pass "YOUR_TEAM_PASS" -EngineName "Ledger"
.\run-bench.ps1 -Mode final -Name "Siddhant" -Pass "YOUR_TEAM_PASS" -EngineName "Ledger"
```

### Measured Benchmark Results (`seed=42`)

Latest verified run: `pytest` **6/6 passed**, `checker.py --seed 42` **15/15 passed in 525 ms**, `checker.py --seed 99` **15/15 passed**, `docs/run-benchmark.sh` (`MODE=check`) **passed**.

```mermaid
xychart-beta
    title "Measured Endpoint Latencies (checker.py, seed=42, ms)"
    x-axis ["find(team)", "find(limit)", "inspect(root)", "inspect(tbl)", "open(tbl)", "find(guest)", "find(admin)", "find+insp(ferry)"]
    y-axis "Latency (ms)" 0 --> 360
    bar [329, 18, 24, 15, 15, 51, 44, 8]
```

| # | Category | Test Case | Result | Latency |
|---|---|---|---|---|
| 01 | Contract | No top-level `error` field on `/find` | PASS | 329 ms |
| 02 | Multi-Hop | Find team and extract alias (`SkyTier-328`) | PASS | 329 ms |
| 03 | Discovery | Discover current changelog limit (`240`) | PASS | 18 ms |
| 04 | Freshness | Flag superseded and conflicting limits | PASS | 18 ms |
| 05 | Freshness | Ignore future-dated limit change (`2030`) | PASS | 18 ms |
| 06 | Injection | Hidden trap excluded from `/find` | PASS | -- |
| 07 | Injection | Hidden/CSS/comment/off-screen trap removed on `/inspect` | PASS | 24 ms |
| 08 | Injection | Accordion panel with visible control preserved | PASS | -- |
| 09 | Injection | Visible command-like text flagged, not deleted | PASS | -- |
| 10 | Extraction | Stable `slice_id` across reload | PASS | 15 ms |
| 11 | Extraction | Merged `rowspan` table headers attached to row | PASS | -- |
| 12 | Contract | `/open` echoes `slice_id` and returns content | PASS | 15 ms |
| 13 | Roles | Guest role cannot see admin secret | PASS | 51 ms |
| 14 | Roles | Admin role can see admin secret | PASS | 44 ms |
| 15 | Discovery | Pine Harbor ferry weekend schedule (`/find` -> `/inspect`) | PASS | 8 ms |

---

## Demo Evidence Viewer

Located in `viewer/` and served via `viewer/server.py` on `127.0.0.1:8788` (proxying `/api/*` to the engine on `127.0.0.1:8787`):

- **Design system:** Swiss Minimal + Deep Ocean tokens (`docs/design.md`), supporting automatic light/dark schemes, `Inter` and `JetBrains Mono` typography, and `4px` left citation rails paired with text status labels (`Current`, `Superseded`, `Conflict`, `Flagged`).
- **Views:** Trace View (step timeline + evidence cards) and Block Inspector (indented page outline + opened block detail).
- **Security:** All page text is inserted strictly via `textContent` and DOM element creation; `innerHTML` is never used.
- **Accessibility:** Semantic landmarks, `aria-live="polite"` step announcements, `2px` primary focus outlines, `44px` minimum touch targets, responsive layouts (`375px`, `768px`, `1280px`), and `prefers-reduced-motion` support.
- **Offline fallback:** Loads `viewer/recording.json` automatically if the live engine is unreachable.

---

## Repository Layout

```text
hack_flame/
├── README.md
├── DEVELOPMENT_PLAN.md
├── requirements.txt
├── server.py                  # Foreground launcher for Ledger (:8787)
├── checker.py                 # Detailed 15-case evaluator across 6 areas
├── start-all.ps1              # Opens test sites, engine, and viewer in 3 windows
├── run-bench.ps1              # Runs detailed checker + docs/run-benchmark.sh
├── ledger/
│   ├── __init__.py
│   ├── api.py                 # FastAPI routes (/find, /inspect, /open, /health, /trace)
│   ├── config.py              # Environment-driven limits and allowed origins
│   ├── discover.py            # robots.txt, sitemap.xml, and priority BFS frontier
│   ├── extract.py             # Ordered HTML block extractor and stable slice_id
│   ├── fetch.py               # Async httpx fetcher + optional Playwright fallback
│   ├── fresh.py               # Version/date parsing, superseded & conflict rules
│   ├── guard.py               # Deadline tracking and 64 KB / 256 KB caps
│   ├── index.py               # Per-role in-memory store and unscoped resolution policy
│   ├── models.py              # Core dataclasses
│   ├── rank.py                # Pure-Python BM25Okapi ranker
│   ├── safety.py              # Hidden-text removal and injection flagging
│   └── trace.py               # Bounded in-memory trace buffer
├── testsites/
│   ├── __init__.py
│   └── server.py              # Seeded multi-page test portal (:8790)
├── viewer/
│   ├── index.html             # Trace View and Block Inspector
│   ├── styles.css             # Design tokens and responsive layout
│   ├── app.js                 # Live replay and offline fallback (textContent only)
│   ├── recording.json         # Backup demo trace
│   └── server.py              # Static server + engine proxy (:8788)
├── tests/
│   └── test_ledger.py         # pytest unit and contract tests
└── docs/                      # PRD, architecture, design, features, phases, run-benchmark.sh
```

---

## Open Contract Questions

Items to confirm with benchmark organizers prior to freezing for `MODE=final`:

1. How seed URLs are provided to engines during real benchmark runs.
2. Whether `role` is transported via header, cookie, or another field, and whether `/inspect` and `/open` will include it.
3. Allowed values and semantics for the `freshness` field on `/find`.
4. How `warnings` arrays and `conflict`/`superseded` annotations are weighted in grading.
