# Ledger: Todo

> **Last updated:** 26 December 2026. Check items off as they are completed.

## Phase 1: Contract Pass
- [ ] Read the Benchmark Guide HTTP contract section (all)
- [ ] Confirm seed addresses, `role`, `freshness`, grading, allowed models, team size and deadline (all)
- [ ] Pin dependencies and write the one-command start (P1)
- [ ] Evidence Endpoints: serve the three routes on `127.0.0.1:8787` (P1)
- [ ] Add reply size caps and no-redirect, no-`error` rules (P1)
- [ ] Site Discovery: sitemap, link following, limits (P2)
- [ ] Block Extraction: blocks, table headers, stable `slice_id` (P3)
- [ ] Block Ranking: BM25 and source preference (P3)
- [ ] Test Sites and Result Checker for all six areas (P4)
- [ ] Pass `MODE=check`

## Phase 2: Trusted Evidence
- [ ] JS Rendering with Playwright and crash restart (P2)
- [ ] Role-Gated Search with per-role index and browser context (P2)
- [ ] Settle `role` handling for `/inspect` and `/open` (P1, P2)
- [ ] Freshness and Conflicts, including future-dated changes (P3)
- [ ] Injection Filtering: hidden, off-screen, comments, command flags (P3)
- [ ] Multi-Hop Links: names, links, aliases (P3)
- [ ] Failure Safety: deadlines, fallbacks, caps (P1)
- [ ] Restrict fetching to allowed origins (P1)
- [ ] Compare with plain Crawl4AI and record results (P4)

## Phase 3: Final Run and Demo
- [ ] Run `MODE=practice` and write the fix list
- [ ] Failure testing: broken pages, slow pages, browser crash, parallel calls (P2)
- [ ] Ranking fixes (P3)
- [ ] Set up design tokens from design.md section 16 (P4)
- [ ] Load Inter and JetBrains Mono, with system fallback (P4)
- [ ] Build components: buttons, evidence card, outline list, step list, notice (P4)
- [ ] Build Trace View and Block Inspector (P4)
- [ ] Responsive check at 375px, 768px and 1280px (P4)
- [ ] Accessibility audit: keyboard, focus, contrast, live region (P4)
- [ ] Record the backup demo
- [ ] Freeze code and run `MODE=final` once
- [ ] Rehearse the demo in under three minutes

## Backlog / Unscheduled
- [ ] Synonym lists for rephrased questions
- [ ] Support for PDF sources
