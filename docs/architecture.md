# Ledger: Architecture

> **Status:** Draft | **Last updated:** 26 December 2026

## 1. System Overview
Ledger is a single local process serving three endpoints. It fetches pages, turns them into blocks, filters unsafe text, ranks blocks and reports freshness. It does not generate answers. The stack below is a recommendation.

## 2. Architecture Diagram

```mermaid
graph TD
    Agent[Calling agent] --> API[FastAPI: find, inspect, open]
    API --> Guard[Deadline and size guard]
    Guard --> Disc[Discovery]
    Disc --> Fetch[HTTP fetcher]
    Fetch --> Render[Playwright fallback]
    Fetch --> Extract[Block extractor]
    Render --> Extract
    Extract --> Safety[Injection filter]
    Safety --> Index[(Per-role in-memory index)]
    Index --> Rank[BM25 ranking]
    Rank --> Fresh[Freshness and conflicts]
    Fresh --> API
    Viewer[Demo Evidence Viewer] --> API
    Disc --> Sites[Target sites]
```

## 3. Tech Stack

| Layer | Technology | Rationale |
|---|---|---|
| Engine | Python 3.11, FastAPI, Uvicorn | Async handles parallel calls |
| Fetching | httpx | Async with timeouts and redirect limits |
| Rendering | Playwright, Chromium | Runs scripted pages |
| Parsing | lxml | Fast, keeps document order |
| Ranking | rank-bm25 | No model needed |
| Storage | In-memory | No cache may survive between runs |
| Demo frontend | Static HTML, CSS and vanilla JavaScript | No build step; hand-written components, no UI library |
| Hosting | Localhost | Required listen address |
| Auth | Caller `role` passed through | Semantics to be confirmed |

## 4. Component Breakdown

| Component | Responsibility | Interface | Depends on |
|---|---|---|---|
| Adapter | Validate requests, shape replies | HTTP JSON | All below |
| Guard | Deadline, byte caps, no `error` field | `run(step, deadline)` | None |
| Discovery | Seeds, sitemap, link queue | `discover(query, role)` | Fetcher |
| Fetcher and renderer | Get pages as a role | `get(url, role)` | httpx, Playwright |
| Extractor | Blocks, IDs, outline, links | `blocks(page)` | lxml |
| Injection filter | Drop hidden, flag commands | `clean(blocks)` | Extractor |
| Ranker | Score and pick best blocks | `rank(query, role)` | Index |
| Freshness | Superseded and conflict warnings | `check(blocks)` | Index |
| Viewer server | Serve the demo on `127.0.0.1:8788` | Static files and proxy | Engine, trace log |

Suggested layout: `ledger/` (`api.py`, `guard.py`, `discover.py`, `fetch.py`, `extract.py`, `safety.py`, `rank.py`, `fresh.py`), `viewer/`, `testsites/`.

## 5. Data Model

```mermaid
erDiagram
    ROLE_INDEX ||--o{ PAGE : holds
    PAGE ||--o{ BLOCK : contains
    BLOCK ||--o{ LINK : lists
    BLOCK ||--o{ WARNING : carries
    PAGE { string url string version string date }
    BLOCK { string slice_id string type int position string text string table_headers }
    LINK { string name string url }
    WARNING { string kind string detail }
```

`slice_id` is a hash of block type, heading path, headers, normalised text and occurrence number. Position is stored but left out of the hash, so edits elsewhere do not change IDs.

## 6. API Design

| Method | Endpoint | Purpose | Request body | Reply must contain |
|---|---|---|---|---|
| POST | `/find` | Ranked sources | `contract`, `query`, `role`, `freshness` | `results` with `url` |
| POST | `/inspect` | Outline | `contract`, `url`, `query` | `outline` with `slice_id`, `warnings` |
| POST | `/open` | One block | `contract`, `url`, `slice_id` | `slice_id`, `content`, `warnings` |

Contract name: `agent-search/1`. `/inspect` and `/open` must rebuild a page that is not in memory.

## 7. Infrastructure and Deployment
- One start command runs the engine in the foreground; it must listen within 30 seconds.
- Pin Python packages and the Chromium version.
- Install the browser before the run, not at startup.
- Run order: `MODE=check`, `MODE=practice`, freeze, `MODE=final`.

## 8. Security Considerations

**Open contract gap:** only `/find` carries `role`, but indexes are separated by role. `/inspect` and `/open` therefore cannot tell which role is asking.

Proposed default until confirmed: serve `/inspect` and `/open` from the anonymous view. If a URL has no anonymous view and only one role has found it, serve that view. Otherwise return nothing with a warning. The one-role fallback still trusts whoever knows the URL, so it is not real access control.

Other controls:
- Page text is data and is never executed as an instruction.
- Fetch only allowed origins, so a request cannot make Ledger reach arbitrary internal addresses.
- Use a separate browser context per role.
- Never send a role's credentials to another origin.
- The viewer renders page text with `textContent`, never `innerHTML`.

## 9. Scalability and Performance
Expected load is small and concurrent. The likely bottleneck is rendering. Use one shared browser, limit open pages, render only when needed and share in-flight fetches for the same URL and role. Parse off the event loop if it blocks.

## 10. Key Technical Decisions

| Decision | Alternatives | Why |
|---|---|---|
| Block as the unit | Whole page, fixed chunks | Precise, citable |
| BM25 | Embeddings | No model or API |
| Static fetch first | Always render | Saves time |
| Memory only | Database | No persistence needed |
| Return evidence, not answers | Built-in synthesis | Agent combines facts |

## 11. Open Technical Questions
- [ ] Where do seed addresses come from?
- [ ] How is `role` applied when fetching (header, cookie or other)?
- [ ] Can `role` be identified on `/inspect` and `/open`?
- [ ] What values can `freshness` take?
- [ ] What should `/open` return for an unknown `slice_id`?
