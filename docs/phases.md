# Ledger: Phases

> **Status:** Draft | **Last updated:** 26 December 2026

## Roadmap Summary

| Phase | Name | Goal | Target duration |
|---|---|---|---|
| Phase 1 | Contract Pass | Three endpoints return real cited blocks and pass the check | Hours 0 to 12 |
| Phase 2 | Trusted Evidence | Evidence is current, safe, role-aware and time-bounded | Hours 12 to 24 |
| Phase 3 | Final Run and Demo | Practice, fix, freeze, run once and present | Hours 24 to 36 |

Owners: Person 1 (server, adapter, safety), Person 2 (finding, fetching, rendering, roles), Person 3 (blocks, ranking, versions), Person 4 (test sites, checking, demo). Injection filtering is assigned to Person 3 as a proposal.

---

## Phase 1: Contract Pass
**Goal:** An agent can find, inspect and open a block on a static site.

**Scope:** Evidence Endpoints, Site Discovery, Block Extraction, Block Ranking, Test Sites and Result Checker.

**Out of scope:** Browser rendering, roles, version logic, demo viewer.

**Deliverables:**
- Server listening on `127.0.0.1:8787`.
- Link-following fetcher with limits.
- Blocks with stable IDs, ranked by BM25.
- Test sites with random values for all six areas.

**Dependencies:** Contract section of the Benchmark Guide read.

**Exit criteria:** `MODE=check` passes and a reload gives the same block IDs.

---

## Phase 2: Trusted Evidence
**Goal:** Ledger can be trusted when pages are scripted, stale, hostile or broken.

**Scope:** JS Rendering, Role-Gated Search, Freshness and Conflicts, Injection Filtering, Multi-Hop Links, Failure Safety.

**Out of scope:** Demo viewer, new ranking methods.

**Deliverables:**
- Browser fallback and role-separated indexes.
- Superseded and conflict warnings.
- Hidden-text filtering and command flags.
- Names, links and aliases in results.
- Time limits and fallbacks.
- Comparison against plain Crawl4AI.

**Dependencies:** Phase 1.

**Exit criteria:** Own test sites show no hidden-text or cross-role leaks, and a broken page does not fail a call.

---

## Phase 3: Final Run and Demo
**Goal:** A frozen, rehearsed submission.

**Scope:** Demo Evidence Viewer, failure testing, ranking fixes.

**Out of scope:** New engine features.

**Deliverables:**
- `MODE=practice` run and fix list.
- Demo Evidence Viewer and backup recording.
- One `MODE=final` run.

**Dependencies:** Phase 2.

**Exit criteria:** Final run completed once on frozen code, and the demo rehearsed in under three minutes.

---

## Future / Not Yet Scheduled
- Matching for rephrased questions without an AI model, such as synonym lists.
- Persistent index across runs.
- Non-HTML sources such as PDFs.
