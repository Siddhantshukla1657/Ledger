# Ledger: Product Requirements Document

> **Status:** Draft | **Last updated:** 26 December 2026 | **Owner:** Ledger team (Siddhant)

## 1. Overview
Ledger is an evidence engine for AI agents, built for Hack the Flame 2.0, "Search for agents". Instead of returning loose text, it returns the exact block, says whether it is current and safe, and points to where to look next. It does not write answers.

## 2. Problem Statement
Agents can return facts that are stale, planted or uncited. The idea document cites [research](https://arxiv.org/html/2503.04800v3) that mixing outdated and current passages reduces answer accuracy. How much Ledger helps has not been measured.

## 3. Goals
- Give the agent proof for each fact.
- Make version drift and conflicts visible.
- Keep page text from steering the agent.
- Pass the `agent-search/1` local check and survive partial failures.

## 4. Non-Goals
- Writing or synthesising answers.
- Using an AI model or paid API.
- Web-wide search.
- Keeping a cache between runs.

## 5. Target Users

| Persona | Description | Primary need |
|---|---|---|
| Calling agent | Software that calls the three endpoints | Small, cited, current evidence |
| Agent developer | Builds on top of Ledger | A predictable contract |
| Judge | Sees a demo under three minutes | Visible proof that it works |

## 6. User Stories
- As a calling agent, I want ranked sources with their best block, so that I can choose where to look.
- As a calling agent, I want a page outline without full text, so that I can open only what I need.
- As a calling agent, I want names and links in a block, so that I can take the next step.
- As a calling agent, I want superseded and conflicting values flagged, so that I do not repeat stale facts.
- As an agent developer, I want results separated by role, so that one role never sees another's content.
- As a judge, I want to see old, new and planted values handled, so that I can trust the claim.

## 7. Requirements

### 7.1 Functional
1. The system must serve `POST /find`, `POST /inspect` and `POST /open` on `127.0.0.1:8787`.
2. `/find` must return `results`, each with an HTTP(S) `url`, its best block, and the names and links in that block.
3. `/inspect` must return `outline` (each item with a `slice_id`) and a `warnings` array.
4. `/open` must return the same `slice_id`, a `content` string and a `warnings` array.
5. The system must split pages into blocks that keep page, position, version, date and warnings.
6. The system must keep table headers attached to each row.
7. Block IDs must be derived from content and stay the same on reload.
8. The system must read the sitemap if present, then follow links within page, depth and time limits.
9. The system must fetch plain HTML first and use a browser for scripted pages.
10. The system must keep a separate index and cache per role.
11. The system must mark older values "superseded", ignore future-dated changes, and return both values as "conflict" when unclear.
12. The system must drop hidden text (except tab or accordion content with a visible control), tiny or off-screen text and HTML comments, and flag command-like text.
13. The system must never send an `error` field.

### 7.2 Non-Functional
- Ready to listen within 30 seconds.
- Each call finishes within the time limit sent by the run (20 seconds in the local check).
- Calls are handled concurrently.
- Reply caps: 64 KB for `/find` and `/inspect`, 256 KB for `/open`, or lower if the service sets it.
- No redirects and no invalid JSON.
- Pinned dependencies and a one-command start.

## 8. Success Metrics
All targets are proposed.

| Metric | Target | Timeframe |
|---|---|---|
| `MODE=check` | Passes | Hour 12 |
| Planted hidden text returned as content | 0 cases on own test sites | Hour 24 |
| Correct current value on version-drift sites | 9 of 10 | Hour 30 |
| Cross-role leaks | 0 | Hour 30 |
| Calls within time limit | 100% in practice run | Hour 30 |
| Comparison with plain Crawl4AI | Results recorded for all six areas | Hour 24 |

## 9. Constraints and Assumptions
- Constraint: the `agent-search/1` contract in `run-benchmark.sh`.
- Constraint: `MODE=final` runs once, with code frozen.
- Assumption: 36 hours and 4 people.
- Assumption: no AI model is needed. Whether one is allowed is unconfirmed.
- Assumption: Ledger is given at least one starting address by some means.

## 10. Dependencies
- The Benchmark Guide and `run-benchmark.sh`.
- Python libraries and a local Chromium browser.
- Test sites built by the team.

## 11. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| No way to learn which sites to search | Med | High | Confirm before coding; keep a configurable seed list |
| Role is sent only on `/find` | Med | High | See architecture.md section 8; confirm with organisers |
| Grader expects a finished answer | Med | High | Confirm the grading rules |
| Spam page claims a newer date | Med | High | Trust official and canonical pages first, else mark conflict |
| Browser rendering exceeds time limit | Med | High | Plain fetch first, deadline budget, fallback |
| Keyword search misses a rephrased question | High | Med | Heading and link text, aliases |
| Low novelty | Med | Med | Lead with proof per block, versions and safety. [Crawl4AI](https://pypi.org/project/crawl4ai/) already renders and filters, and [version-aware retrieval](https://arxiv.org/pdf/2510.08109) is published |

A reviewer scored an earlier version 45.5 out of 100. The current discovery and safety design has not been reviewed.

## 12. Open Questions
- [ ] What extra fields do real runs send, and what do `role` and `freshness` contain?
- [ ] How does the engine learn which sites to search?
- [ ] How does the grader score `warnings` and conflicts?
- [ ] Are AI models or outside APIs allowed?
- [ ] What are the team size and deadline?
