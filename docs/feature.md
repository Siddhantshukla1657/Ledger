# Ledger: Feature List

> **Status:** Draft | **Last updated:** 26 December 2026

## Feature Summary

| # | Feature | Category | Phase | Priority | Status |
|---|---|---|---|---|---|
| 1 | Evidence Endpoints | API | Phase 1 | Must-have | Planned |
| 2 | Site Discovery | Crawling | Phase 1 | Must-have | Planned |
| 3 | Block Extraction | Extraction | Phase 1 | Must-have | Planned |
| 4 | Block Ranking | Search | Phase 1 | Must-have | Planned |
| 5 | Test Sites and Result Checker | Testing | Phase 1 | Must-have | Planned |
| 6 | JS Rendering | Fetching | Phase 2 | Must-have | Planned |
| 7 | Role-Gated Search | Access | Phase 2 | Must-have | Planned |
| 8 | Freshness and Conflicts | Trust | Phase 2 | Must-have | Planned |
| 9 | Injection Filtering | Safety | Phase 2 | Must-have | Planned |
| 10 | Multi-Hop Links | Search | Phase 2 | Must-have | Planned |
| 11 | Failure Safety | Reliability | Phase 2 | Must-have | Planned |
| 12 | Demo Evidence Viewer | Demo | Phase 3 | Nice-to-have | Planned |

---

## 1. Evidence Endpoints
**Phase:** Phase 1 | **Priority:** Must-have

**What it does:** Serves `/find`, `/inspect` and `/open`.

**User story:** As a calling agent, I want a small, predictable contract, so that I can search, look and open.

**How it works:**
1. A request arrives.
2. Ledger validates it, runs the step within the deadline and caps the reply size.
3. It returns valid JSON with no `error` field.

**Inputs:** `/find`: `contract`, `query`, `role`, `freshness`. `/inspect`: `contract`, `url`, `query`. `/open`: `contract`, `url`, `slice_id`.

**Outputs:** `results`; `outline` and `warnings`; `slice_id`, `content` and `warnings`.

**Edge cases:**
- Reply too large: trim lowest-ranked results or outline items. For an oversized block, cut at a safe boundary and add a warning.
- Unknown `slice_id` after refetch: return the same ID, empty content and a warning. Confirm this against the guide.

**Dependencies:** Features 2 to 4.

## 2. Site Discovery
**Phase:** Phase 1 | **Priority:** Must-have

**What it does:** Finds pages from a starting address.

**User story:** As a calling agent, I want newer pages found, so that I do not stop at an old one.

**How it works:**
1. Take the starting address from configuration (the real source is unconfirmed).
2. Read the sitemap if present, then follow links, question-matching link text first.
3. Stop at page, depth or time limits, not at the first match.

**Inputs:** Seed addresses, query. **Outputs:** Fetched pages.

**Edge cases:** Loops are removed by URL. Off-origin links are not followed unless allowed. Broken pages are skipped.

**Dependencies:** A seed address.

## 3. Block Extraction
**Phase:** Phase 1 | **Priority:** Must-have

**What it does:** Splits a page into headings, paragraphs, list items and table rows.

**User story:** As a calling agent, I want only the block I asked for, so that I read less.

**How it works:**
1. Parse the page.
2. Create blocks with page, position, version, date and warnings, attaching table headers to rows.
3. Derive each `slice_id` from the content.

**Inputs:** HTML. **Outputs:** Blocks and outline.

**Edge cases:** Identical blocks on one page get an occurrence number. Merged table cells are expanded into each row.

**Dependencies:** Site Discovery.

## 4. Block Ranking
**Phase:** Phase 1 | **Priority:** Must-have

**What it does:** Ranks blocks and sources for a query.

**User story:** As a calling agent, I want the best block from each source first.

**How it works:**
1. Score blocks with BM25.
2. Favour official, canonical and linked-to pages; push down keyword stuffing.
3. Return one best block per source.

**Inputs:** Query, block index. **Outputs:** Ranked `results`.

**Edge cases:** No match returns an empty `results` array. Heading text is included so short rows can match.

**Dependencies:** Block Extraction.

## 5. Test Sites and Result Checker
**Phase:** Phase 1 | **Priority:** Must-have

**What it does:** Local sites with random values covering discovery, rendering and roles, freshness, injection, extraction and multi-hop.

**User story:** As a team member, I want planted answers, so that I can prove behaviour without hard-coding.

**How it works:**
1. Generate sites with random values.
2. Call the endpoints.
3. Compare replies with expected values, and run plain Crawl4AI on the same sites.

**Inputs:** Random seed. **Outputs:** Pass and fail report.

**Edge cases:** A failed case records the seed so it can be repeated.

**Dependencies:** Evidence Endpoints.

## 6. JS Rendering
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Renders pages that need scripts.

**User story:** As a calling agent, I want scripted content, so that I do not miss facts.

**How it works:**
1. Fetch plain HTML.
2. If content depends on scripts and time remains, open it in the browser.
3. Extract from the rendered page.

**Inputs:** URL, role, remaining time. **Outputs:** Rendered HTML.

**Edge cases:** Browser crash: restart and use plain HTML. Slow page: stop at the time budget.

**Dependencies:** Playwright with Chromium.

## 7. Role-Gated Search
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Fetches as the caller's role and keeps results apart.

**User story:** As an agent developer, I want role separation, so that content does not leak.

**How it works:**
1. Pass the role through when fetching.
2. Store pages and blocks under that role.
3. Search only that role's index.

**Inputs:** `role`. **Outputs:** Role-scoped results.

**Edge cases:** Missing or unknown role uses anonymous access. `/inspect` and `/open` carry no role; see architecture.md section 8.

**Dependencies:** Site Discovery; the guide's definition of `role`.

## 8. Freshness and Conflicts
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Marks values that are superseded or in conflict.

**User story:** As a calling agent, I want version drift flagged, so that I do not repeat stale facts.

**How it works:**
1. Read deprecation notices, version numbers, effective dates and changelogs.
2. Ignore changes dated in the future.
3. Mark older values "superseded". If unclear, return both as "conflict".

**Inputs:** Related blocks, `freshness`. **Outputs:** `warnings`.

**Edge cases:** A newer date from a non-official page does not override an official one; mark conflict.

**Dependencies:** Block Extraction, Block Ranking.

## 9. Injection Filtering
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Removes hidden text and flags command-like text.

**User story:** As a calling agent, I want planted text kept out, so that pages cannot steer me.

**How it works:**
1. Treat page text only as data.
2. Drop hidden, tiny and off-screen text and HTML comments. Keep tab and accordion text only with a visible control.
3. Flag command-like text in what remains.

**Inputs:** Parsed or rendered page. **Outputs:** Clean blocks and warnings.

**Edge cases:** Plain HTML cannot show computed styles from stylesheets, so render when styles may hide text. Legitimate instructions in documentation are flagged, not deleted.

**Dependencies:** JS Rendering.

## 10. Multi-Hop Links
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Lists names and links in each result's block.

**User story:** As a calling agent, I want the next lead, so that I can chain facts.

**How it works:**
1. Extract links and names from the block.
2. Collect aliases from headings, link text and "also called" phrases.
3. If two names might match, return both.

**Inputs:** Blocks. **Outputs:** Names, links, aliases in `/find` results.

**Edge cases:** A link outside the allowed origins is listed but not fetched.

**Dependencies:** Block Extraction.

## 11. Failure Safety
**Phase:** Phase 2 | **Priority:** Must-have

**What it does:** Returns the best valid reply even when something breaks.

**User story:** As an agent developer, I want calls to succeed partially, so that one bad page does not end a task.

**How it works:**
1. Set a deadline for each request.
2. Cap page size, redirects, depth and browser time.
3. Skip failures and return what was found.

**Inputs:** Time limit. **Outputs:** Valid JSON.

**Edge cases:** A target site's redirect is followed up to the cap; Ledger's own endpoints never redirect.

**Dependencies:** All fetching features.

## 12. Demo Evidence Viewer
**Phase:** Phase 3 | **Priority:** Nice-to-have

**What it does:** A proposed local page with Trace View and Block Inspector.

**User story:** As a judge, I want to see the evidence, so that I can trust the claim.

**How it works:**
1. Run replays the scripted two-step question.
2. A small viewer server calls the engine.
3. Cards show status and citation. The dropped-text count comes from a local trace log.

**Inputs:** Endpoint replies, trace log. **Outputs:** Two views.

**Edge cases:** Engine offline: show the start command, then use the recording.

**Dependencies:** Phase 2 features.

---

## Deferred / Future Features
- Answer writing: outside the engine's role.
- AI reranking: would need a model.
- Persistent cache: rules say none survives between runs.
