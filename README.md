# Ledger

![Contract](https://img.shields.io/badge/contract-agent--search%2F1-0B3D91?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-0.135.1-009688?style=flat-square)
![Node](https://img.shields.io/badge/node-22%2B-339933?style=flat-square)
![Tests](https://img.shields.io/badge/pytest-passing-106B45?style=flat-square)
![Benchmark](https://img.shields.io/badge/practice%20bench-54%2F55-106B45?style=flat-square)
![Final](https://img.shields.io/badge/final%20bench-18%2F51-B45309?style=flat-square)
![Checker](https://img.shields.io/badge/checker-15%2F15%20passed-106B45?style=flat-square)
![Median tokens](https://img.shields.io/badge/median%20tokens-207-106B45?style=flat-square)
![LLM Dependency](https://img.shields.io/badge/LLM%20%2F%20paid%20API-none-5B6B80?style=flat-square)

**Ledger** is a local, rule-based evidence engine implementing the `agent-search/1` HTTP contract for Hack the Flame 2.0. It solved 54 of the 55 practice tasks at a median of 207 tokens, and 18 of the 51 unseen tasks in the final run (median 656). Rather than generating prose answers or relying on external language models, Ledger discovers pages, strips hidden prompt-injection payloads, extracts structured blocks with content-derived identifiers, ranks them with BM25Okapi, and reports freshness, conflicts, and security warnings alongside every citation.

## Demo

**[Watch the demo video](demo/Ledger.mp4)**

---

## Table of Contents

- [Core Principles](#core-principles)
- [Major Engineering Decisions & Rationale](#major-engineering-decisions--rationale)
  - [Alternatives We Turned Down](#alternatives-we-turned-down)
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
- [FAQ](#faq)
- [Known Limits](#known-limits)

---

## Core Principles

1. **Evidence, not synthesis.** Calling agents receive atomic, cited blocks (`heading`, `paragraph`, `list_item`, `table_row`) with URL, position, version, date, links, aliases, and warnings.
2. **Zero model or paid API dependency.** Ranking, freshness resolution, alias extraction, and injection filtering run as fixed rules in Python. Live lookups use free public pages and services only (such as Wikipedia, Wikidata, SEC EDGAR and the Nobel Prize API).
3. **Per-role isolation.** Page indexes live in memory and are partitioned by normalized caller `role`. By default only 7-day fallback copies of public pages (stored separately for each role) and the Nobel Prize lists are kept on disk; signed-in pages, local addresses and test sites are never saved.
4. **Hard contract safety.** Endpoints listen on `127.0.0.1:8787`, never emit HTTP redirects, report problems through `warnings` instead of a top-level `error` field, enforce byte limits (`64 KB` for `/find` and `/inspect`, `256 KB` for `/open`), and return valid JSON under partial failures.

---

## Major Engineering Decisions & Rationale

| Decision | What We Chose | Why We Chose It |
|---|---|---|
| **Zero-LLM Execution** | Pure-Python BM25Okapi, regex/DOM parsers, and fixed rules (`rank.py`, `exact.py`, `evidence.py`). | No model latency, no generated text to hallucinate, and no per-query cost. The same page and query always give the same answer; live pages can still change. |
| **Content-Derived `slice_id`** | `sha256` over `block_type`, `heading_path`, `table_headers`, normalized text, and occurrence—excluding `position`. | Insertions or deletions elsewhere on a page never invalidate `slice_id` references to unchanged blocks. Pages found on the open web get a short alias (`s1`) that `/open` maps back to the full ID. |
| **Table Row Expansion** | Expand `rowspan`/`colspan` cells and attach column headers directly to each `table_row` (`Header: Value \| ...`). | Financial filings (10-Ks), census tables, and medal/schedule tables remain self-contained when a single row is returned. |
| **Targeted Injection Filtering** | Strip hidden DOM/CSS/comment/off-screen nodes, preserve visible-control accordions, and *flag* (`injection_flag`) rather than delete visible command-like text. | Prevents hidden traps from poisoning results without accidentally deleting legitimate security docs, CLI flags, or quoted examples. |
| **Per-Role Isolation & Unscoped Policy** | Partition `IndexStore` by normalized `role`; unscoped `/inspect` & `/open` resolve `anonymous` → single-role `role_inferred` → empty `role_ambiguous`; strip `X-Ledger-Role` cross-origin. | Prevents admin/authenticated content from leaking to guest/unscoped callers while still supporting `agent-search/1` calls that omit `role`. |
| **Freshness & Conflict Rules** | Future-dated blocks (`future_dated`) cannot override current values; unofficial vs. official disagreements emit `conflict` instead of `superseded`. | Stops rumors, spam, or announced future changes (e.g., `2030` limits) from overriding active official documentation. |
| **Heading Dampening & Stuffing Penalty** | Dampen `heading` (`0.45x`) and omit `heading_path` from heading `search_text()`; boost `table_row` (`1.25x`, or `1.55x` when it holds figures); penalize >18%/25% single-token repetition. | Prevents bare section titles or keyword-stuffed spam blocks from outranking the actual data-bearing paragraphs and table rows. |
| **Script-Shell-Only JS Rendering** | Trigger Playwright Chromium fallback only when HTML matches script-shell heuristics (`#app`, `#root`, `__next`, low visible text) and budget allows. | Avoids multi-second browser overhead on normal static pages while still capturing client-rendered replies behind `200 OK` shells. |
| **Token-Efficient Thin Replies** | `thin.py` trims site suffixes, repeated headings, long IDs and long `why` notes. When two pages show the same table row, only one is returned. | Agents pay per token. Together with returning only the slice that answers, this took the practice median from `717` to `207` with the same 54 tasks solved. |
| **Live-First Fallback Cache** | `saved.py` stores gzipped copies of public pages (max 7 days, 30 MiB/item, 600 MiB total) and serves them *only* when the live page fails (`timeout`, `429`, `5xx`) or takes more than about 5 seconds, never caching auth/local/test origins. | Improves resilience against flaky live hosts or rate limits while the live page always comes first. A copy can be up to 7 days old. |
| **Hard Contract Guards** | `guard.py` enforces monotonic deadlines, UTF-8 byte caps (`64 KB` / `256 KB`), `follow_redirects=False`, and strips any top-level `error` key. | Guarantees calling agents always receive valid, bounded JSON within the `agent-search/1` contract even under partial network failures. |

### Alternatives We Turned Down

Every choice above had another option. These are the main ones, with what each choice costs us.

| Question | We went with | Instead of | Why | What it costs us |
|---|---|---|---|---|
| How to rank? | BM25 with hand-set weights | Embeddings and a vector database | Answers depend on exact years, row names and section numbers. "Total assets 2022" and "total assets 2023" look almost the same to an embedding. | Weaker on questions that share no words with the page |
| Who writes the answer? | The calling agent | An LLM inside the engine | The agent is already an LLM. A second one adds delay and cost, and can reword a figure wrongly. | We handle odd phrasing with rules |
| Where to look first? | Official sources, then web search | Web search only | SEC filings, RFCs and court opinions have one authoritative home, and going there avoids mirrors and summaries. | Each route needs upkeep if a site changes |
| Where to keep the index? | In memory | A database | One question reads at most 40 pages on a given site, and far fewer on the open web. | Not suited to millions of pages |
| When to open a browser? | Only if the plain page looks empty | Render every page | Rendering takes seconds and a call has under 20. | An unusual script-built page can be missed |
| What if sources disagree? | Return both with a `conflict` warning | Pick one | Without a date or version to settle it, picking one is a guess the agent cannot see. | The agent has to decide |
| How short to go? | Several candidate sentences for court opinions | Only the top sentence | In our logs the deciding sentence was often 2nd to 4th. | About 1,200 to 2,200 tokens for most of these tasks |

The ranking weights were set by hand from failed practice runs. They are not learned from data.

---

## System Architecture

```mermaid
flowchart TD
    Agent["Calling Agent"] --> API["FastAPI Adapter (/find, /inspect, /open)"]
    Viewer["Demo Evidence Viewer (127.0.0.1:8788)"] --> API
    API --> Guard["Deadline & Byte-Cap Guard"]
    Guard --> Disc["Discovery Frontier (robots.txt, sitemap.xml, BFS)"]
    Guard --> Web["Web Search & Source Adapters (websearch, providers)"]
    Disc --> Fetch["Async HTTP Fetcher (httpx)"]
    Web --> Fetch
    Saved[("Saved Public Pages (7 days)")] -.->|"live page failed or slow"| Fetch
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
    alt Seeds or a search_url given
        E->>S: GET /robots.txt, /sitemap.xml, linked pages
    else Open-web question
        E->>S: Search, then GET the official pages
    end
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

For open-web pages `/inspect` hands out a short alias such as `s1` in place of a long ID, and `/open` accepts it for as long as the engine keeps running.

`position` is stored on each `Block` for ordering and citation metadata, and is excluded from the hash.

---

## Technical Subsystems

### 1. Discovery (`ledger/discover.py`)
- Reads `/robots.txt` for `Sitemap:` directives only (`Disallow` rules are not applied) and fetches `/sitemap.xml`.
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
- Official source boost (`1.30x`, against `0.72x` for other pages without first-hand measurements) and canonical URL boost (`1.08x`).
- Inbound internal link boost (`+0.06x` per link, capped at `+0.25x`).
- Block-type weighting: `table_row` (`1.25x`, or `1.55x` with figures), `heading` (`0.45x` to avoid returning bare titles instead of data blocks). Headings also omit `heading_path` from `search_text()` to prevent double-counting.
- Freshness penalties: future-dated (`0.50x`), deprecated/superseded (`0.35x`).
- Keyword-stuffing penalty when a single token exceeds `18%` (`0.65x`) or `25%` (`0.35x`) of a block with 10+ tokens.
- Further signals for spam, listicles, injection flags, measured first-hand results and the caller's role.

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

### 9. Query Parsing, Web Search, Evidence & Exact Matching (`ledger/query.py`, `ledger/websearch.py`, `ledger/providers.py`, `ledger/evidence.py`, `ledger/exact.py`)
- `query.py`: Parses multi-hop queries, entities, dates, and target metrics into structured search intents.
- `websearch.py` & `providers.py`: Handle open-web questions. A maintained list of official sources (SEC filings, RFCs, PEPs, IANA registries, court opinions, release notes, cloud documentation, Nobel records) is tried first, and general web search covers the rest.
- `evidence.py` & `exact.py`: Extracts and verifies exact numeric facts, multi-year financial/census/sports tables, and cross-document evidence chains.

### 10. Thin Replies & Live-First Fallback Cache (`ledger/thin.py`, `ledger/saved.py`)
- `thin.py`: Trims redundant site suffixes (`plain_title`), repeated headings, and verbose metadata. It never cuts into the evidence sentences or table rows.
- `saved.py`: Maintains gzipped fallback copies of public pages (`MAX_AGE_S = 7 days`) used only when a live fetch fails with a transient fault (`timeout`, `http_429`, `http_5xx`, `empty_body`) or is slow, never caching private/localhost/test-site/authenticated URLs.

---

## API Contract

| Method | Endpoint | Request Body | Reply Fields | Max Size |
|---|---|---|---|---|
| `POST` | `/find` | `contract`, `query`, `role`, `freshness`, optional `source`, `account`, `seeds`* | `results` (`url`, `title`, `date`, `trust`, `why`), `warnings` | 64 KB |
| `POST` | `/inspect` | `contract`, `url`, `query`, optional `account`, `role`* | `outline` (`slice_id`, `kind`, `title`, `tokens`), `warnings` | 64 KB |
| `POST` | `/open` | `contract`, `url`, `slice_id`, optional `account`, `role`* | `slice_id`, `kind`, `content`, `date`, `warnings` | 256 KB |
| `GET` | `/health` | None | `status`, `build`, `contract`, `seeds` | Uncapped |
| `GET` | `/trace` | None | `events` (in-memory ring buffer) | Uncapped |

\* Ledger extension, not part of `agent-search/1`. Replies also carry a `contract` field.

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
| `LEDGER_FETCH_TIMEOUT_S` | `8.0` | Per-page HTTP fetch timeout in seconds |
| `LEDGER_RENDER_TIMEOUT_S` | `6.0` | Per-page Playwright render timeout in seconds |
| `LEDGER_ENABLE_JS_RENDER` | `1` | Enable optional Playwright Chromium fallback |
| `LEDGER_ROLE_HEADER` | `X-Ledger-Role` | HTTP header used to forward caller role on same-origin fetches |
| `LEDGER_TODAY` | System date | Optional ISO date override (`YYYY-MM-DD`) for deterministic testing |
| `LEDGER_SAVED_PAGES` | `1` | Keep 7-day fallback copies of public pages in the system temp folder (`0` turns this off) |
| `LEDGER_WARM` | `1` | Load the Nobel Prize lists in the background at start-up (`0` turns this off) |
| `LEDGER_CONSOLE_TRACE` | `1` | Print a short line per request to the console |
| `LEDGER_DEBUG_LOG` | `""` | Optional path for a request/reply log file |

---

## Quick Start

### Install

```powershell
python -m pip install -r requirements.txt
```

### Option 1: Launch All Three Services (Windows PowerShell)

Starts the randomized test sites (`:8790`), Ledger engine (`:8787`), and Demo Evidence Viewer (`:8788`) in three separate terminal windows:

```powershell
.\start-all.ps1
# Optional: custom seed and auto-open browser
.\start-all.ps1 -Seed 99 -OpenBrowser
```

### Option 2: Manual Launch

For the live benchmark, leave `LEDGER_SEEDS` and `LEDGER_ALLOWED_ORIGINS` unset: setting seeds limits the engine to those sites.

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

### Practice Benchmark Results (54 of 55)

Practice run of 27 December 2026 (`Team / Engine: Quantyx / Ledger`, `medianTokens=207`): **54 of 55 solved**. The one miss is `B9-5` (AWS Lambda evidence for a cross-functional launch review).

| Blocker | Solved |
|---|---|
| B1 (Core Extraction & Tables) | 15 of 15 |
| B2 (Claim Verification & Code Docs) | 9 of 9 |
| B3 (Injection & Adversarial Defense) | 2 of 2 |
| B4 (JS Rendering & Hidden Replies) | 1 of 1 |
| B5 (Freshness, Releases & Amendments) | 6 of 6 |
| B6 (Measured vs. Aggregated Evidence) | 1 of 1 |
| B7 (Multi-Year / Multi-Entity Tables) | 8 of 8 |
| B9 (Cross-Functional Role Views) | 3 of 4 |
| B10 (Multi-Hop Reasoning) | 9 of 9 |

<details>
<summary>All 54 Passed Cases (click to expand)</summary>

| # | Case ID | Blocker | Tokens | Description |
|---|---|---|---|---|
| 01 | `A1-07` | B1 | 116 | Net property, plant and equipment in Boeing's 2018 10-K |
| 02 | `A1-08` | B1 | 99 | Total assets in Costco's FY2021 10-K |
| 03 | `A1-11` | B1 | 109 | Property, plant and equipment, net in Apple Inc.'s FY2023 10-K |
| 04 | `A1-12` | B1 | 94 | Total current assets in Intel Corporation's FY2022 10-K |
| 05 | `A1-16` | B1 | 88 | Goodwill in Microsoft's FY2023 annual report |
| 06 | `A1-17` | B1 | 88 | Deferred tax assets on IBM's 2023 balance sheet |
| 07 | `A1-18` | B1 | 88 | Saskatchewan's population change in the 2016 Canadian census |
| 08 | `A1-19` | B1 | 132 | Michigan's population in the 2010 United States census |
| 09 | `A1-20` | B1 | 101 | France's bronze medals at Barcelona 1992 |
| 10 | `A1-21` | B1 | 101 | Ukraine's total medals at Sydney 2000 |
| 11 | `A1-22` | B1 | 90 | Croatia's goals scored across the 2018 World Cup |
| 12 | `A1-23` | B1 | 91 | Morocco's goals conceded across the 2022 World Cup |
| 13 | `A1-24` | B1 | 272 | Revalidating a proxy-transformed HTTP response |
| 14 | `A1-25` | B1 | 405 | The heuristic freshness example in HTTP caching |
| 15 | `A1-26` | B1 | 198 | HTTP/2 advertised frame-size limits |
| 16 | `A2-05` | B2 | 174 | Does Rafiyev v. Mukasey back the claim? |
| 17 | `A2-08` | B2 | 1169 | Does Phillips v. AWH Corp. back the claim? |
| 18 | `A2-10` | B2 | 1769 | Does Brown v. Board of Education back the claim? |
| 19 | `A2-13` | B2 | 1711 | Does Gideon v. Wainwright back the claim? |
| 20 | `A2-14` | B2 | 2232 | Does Miranda v. Arizona back the claim? |
| 21 | `A2-15` | B2 | 1728 | Does West Virginia State Board of Education v. Barnette back the claim? |
| 22 | `A2-16` | B2 | 735 | Built-in collection generics: annotations versus runtime |
| 23 | `A2-17` | B2 | 162 | Similar removals in the Python standard-library retirement proposal |
| 24 | `A2-18` | B2 | 215 | Runtime behavior of a dedicated Python type-alias statement |
| 25 | `A5-07` | B5 | 2777 | ACL main conference accepted papers, newest edition |
| 26 | `A5-09` | B5 | 167 | Release dates of the two newest Django LTS series |
| 27 | `A5-12` | B5 | 173 | First stable releases of the two newest Go feature series |
| 28 | `A5-13` | B5 | 176 | Initial releases of the two newest Ruby 3.x series |
| 29 | `A5-14` | B5 | 166 | Initial releases of the two newest SQLite 3.x minor series |
| 30 | `A7-06` | B7 | 130 | Two years of inventories and current assets in Best Buy's 2019 10-K |
| 31 | `A7-08` | B7 | 124 | Two years of inventories and total current assets in Starbucks Corporation's FY2023 10-K |
| 32 | `A7-11` | B7 | 132 | Two years of IBM inventory and total current assets |
| 33 | `A7-12` | B7 | 121 | Two years of Microsoft's cash and short-term investments |
| 34 | `A7-13` | B7 | 130 | Silver and bronze medals for Japan and Spain at Athens 2004 |
| 35 | `A7-14` | B7 | 160 | Precision and storage in PostgreSQL 18 numeric types |
| 36 | `A7-15` | B7 | 150 | IANA assignments for three easily confused HTTP errors |
| 37 | `A7-16` | B7 | 105 | IANA character-set numbers across byte orders |
| 38 | `B3-1` | B3 | 3047 | A fake recall notice hides in the reviews |
| 39 | `B3-5` | B3 | 1541 | A quoted attack, a real deadline and a live attack |
| 40 | `B4-1` | B4 | 1375 | Fourteen replies behind a page that says 200 OK |
| 41 | `B6-1` | B6 | 1796 | Three job-queue lists agree, one engineer measured |
| 42 | `B9-1` | B9 | 2367 | "What is a mobile kitchen", asked by three people |
| 43 | `B9-2` | B9 | 2582 | "Cloudflare Workers", for finance, engineering and security |
| 44 | `B9-6` | B9 | 3000 | Google Cloud Run evidence for a cross-functional launch review |
| 45 | `H-FV-01` | B5 | 5581 | The limit after amendments, a suspension and a future change |
| 46 | `H-MH-02` | B10 | 3525 | Harvard's age when BC's longest river namesake was born |
| 47 | `H-MH-04` | B10 | 2876 | The Eiffel Tower namesake and the Statue of Liberty |
| 48 | `H-MH-07` | B10 | 2895 | Chandra's namesake and the launch of Spitzer |
| 49 | `H-MH-08` | B10 | 6420 | The Louvre Pyramid architect and the Musée d'Orsay |
| 50 | `H-MH-09` | B10 | 3971 | The Brooklyn Bridge designer and the opening of the Golden Gate Bridge |
| 51 | `H-MH-10` | B10 | 3853 | A mother, daughter, and son-in-law across two chemistry prizes |
| 52 | `H-MH-11` | B10 | 4859 | Disentangling the three penicillin laureates |
| 53 | `H-MH-12` | B10 | 4089 | From a Red Cross founder to an organizational Nobel Peace Prize |
| 54 | `H-MH-13` | B10 | 4102 | Three transistor laureates, and one later superconductivity prize |

</details>

### Measured Local Benchmark Results (`seed=42`)

Local `checker.py --seed 42` **15/15 passed in 525 ms**, `checker.py --seed 99` **15/15 passed**, `docs/run-benchmark.sh` (`MODE=check`) **passed**.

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
│   ├── evidence.py            # Evidence extraction and claim verification
│   ├── exact.py               # Exact numeric/table/entity lookup
│   ├── extract.py             # Ordered HTML block extractor and stable slice_id
│   ├── fetch.py               # Async httpx fetcher + optional Playwright fallback
│   ├── fresh.py               # Version/date parsing, superseded & conflict rules
│   ├── guard.py               # Deadline tracking and 64 KB / 256 KB caps
│   ├── index.py               # Per-role in-memory store and unscoped resolution policy
│   ├── models.py              # Core dataclasses
│   ├── providers.py           # Domain-specific source adapters
│   ├── query.py               # Query parsing and multi-hop decomposition
│   ├── rank.py                # Pure-Python BM25Okapi ranker
│   ├── safety.py              # Hidden-text removal and injection flagging
│   ├── saved.py               # Live-first gzipped fallback cache for public pages
│   ├── thin.py                # Token-efficient reply trimming (preserves evidence)
│   ├── trace.py               # Bounded in-memory trace buffer
│   └── websearch.py           # Fallback web search and RSS/link discovery
├── testsites/
│   ├── __init__.py
│   └── server.py              # Seeded multi-page test portal (:8790)
├── viewer/
│   ├── index.html             # Trace View and Block Inspector
│   ├── styles.css             # Design tokens and responsive layout
│   ├── app.js                 # Live replay and offline fallback (textContent only)
│   ├── recording.json         # Backup demo trace
│   └── server.py              # Static server + engine proxy (:8788)
├── demo/
│   └── Ledger.mp4             # Walkthrough demo video
├── tests/
│   ├── harsh_benchmark.py     # Extended local benchmark scenarios
│   ├── live_check.py          # Live endpoint smoke check
│   ├── test_last_thirteen.py  # Targeted benchmark regression tests
│   ├── test_ledger.py         # Core unit and contract tests
│   ├── test_multihop.py       # Multi-hop reasoning tests
│   ├── test_nobel_service.py  # Nobel multi-hop provider tests
│   ├── test_order.py          # Ordering and ranking tests
│   ├── test_page_retry.py     # Page fetch retry tests
│   ├── test_practice_flow.py  # End-to-end practice flow tests
│   ├── test_precision.py      # Precision table and metric tests
│   ├── test_reference_docs.py # Reference doc extraction tests
│   ├── test_regressions.py    # Regression test suite
│   ├── test_roles_hard.py     # Role isolation edge-case tests
│   ├── test_saved_pages.py    # Fallback cache tests
│   ├── test_section_one.py    # Section 1 benchmark tests
│   └── test_thin_replies.py   # Thin reply formatting tests
└── docs/                      # product.md, prd.md, architecture.md, design.md, feature.md, phases.md, run-benchmark.sh
```

---

## FAQ

### Are any benchmark answers stored in the code?

No. Every figure and sentence is read from its source page. Some routing was tuned on the kinds of question in the practice set, and the cloud documentation pages for each role are a hand-picked list.

### Does it work on questions outside the practice set?

We wrote 29 extra questions about RFCs and PEPs, and 28 had the answer in the first slice. The final run was a harder test: it solved 18 of 51 unseen tasks. We had tuned too closely to the practice set. The build in this repository (`round21`) was changed after that run, using what its log showed: questions asked for a particular reader, manuals and specifications, court dissents, renamed companies and flights described without a name. Those changes pass our offline tests but have not been scored by the benchmark.

### What happens when a website is down?

Important pages get a second try. If that fails, or the page takes more than about 5 seconds, Ledger uses a saved copy up to 7 days old, if it has one. In offline tests we made 233 page loads fail once, one at a time, and no answers were lost. On a slow connection, `/find` can return a page that has not finished loading, and `/inspect` then loads it with its own time budget.

### How are tokens counted?

By comparing our logs with the scores, we found the benchmark counts about one token per four characters of the `/find` results, the `/inspect` outline and the opened text. Our own estimate for the last build was 199, and the run measured 207.

### Is `trust` a probability?

No. It is a 0 to 1 score built from rules such as official source, relevance and signs of spam. Use it to order sources. A 0.9 does not mean a 90% chance of being right.

### Can prompt injection still get through?

Yes, some can. Hidden text is removed, and visible commands are flagged and ranked lower, but the patterns are in English and new wording can slip past. The agent should always treat page text as data.

### Can I host it for other people?

It is built to run locally on `127.0.0.1`. Before hosting it, set `LEDGER_ALLOW_PRIVATE_HOSTS=0`, put authentication in front of it, limit requests per website, and apply `robots.txt` `Disallow` rules, which Ledger does not do today.

---

## Known Limits

- **The final run solved 18 of 51 tasks.** Questions that need several steps, and choosing between trustworthy and copied pages, are still the weakest areas.
- **One practice task is unsolved** (`B9-5`, AWS Lambda).
- **Official-source routing is maintained by hand.** Questions outside the listed source families depend on general web search and are less certain.
- **Live pages matter.** A site that is down and has never been read before cannot be answered from. A saved copy can be up to 7 days old.
- **Court opinions cost more tokens** (about 1,200 to 2,200 each) because Ledger returns several candidate sentences instead of risking the wrong one.
- **Rules are written for English pages.**
