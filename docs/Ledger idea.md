# Ledger: an evidence engine for AI agents

**Pitch:** other tools return text. Ledger returns the exact block, says whether it is current and safe, and points to where to look next.

Built for Hack the Flame 2.0, "Search for agents".

## 1. The problem

Agents can return a fact that is stale, planted or uncited. Outdated passages mixed with current ones [reduce answer accuracy](https://arxiv.org/html/2503.04800v3). Ledger's job is to give the agent proof for each fact. We have not yet measured how much this helps.

## 2. How it works

Every page is split into numbered blocks: a heading, paragraph, list item or table row. Each block keeps its page, position, version, date and warnings. Search runs over blocks.

Ledger does not write answers. The calling agent combines the facts. The runner calls only the three endpoints, which supports this, though the grading rules have not been seen.

No AI model or paid API is needed.

## 3. The three endpoints

| Endpoint | What it returns |
|---|---|
| `POST /find` | Ranked sources, the best block from each, and the names and links inside that block |
| `POST /inspect` | Headings, block IDs, table headers, dates and warnings, without the full text |
| `POST /open` | Only the requested block, with its citation |

From `run-benchmark.sh` (contract `agent-search/1`):

| Endpoint | Request body | Reply must contain |
|---|---|---|
| `/find` | `contract`, `query`, `role`, `freshness` | `results`, each with an HTTP(S) `url` |
| `/inspect` | `contract`, `url`, `query` | `outline` (each item has a `slice_id`), `warnings` array |
| `/open` | `contract`, `url`, `slice_id` | the same `slice_id`, `content` string, `warnings` array |

A slice is one Ledger block. Conflicts, superseded values and flagged text go in `warnings`.

Limits and behaviour:

- Replies are capped at 64 KB for `/find` and `/inspect`, and 256 KB for `/open`. The service may set lower caps.
- The local check allows 20 seconds per call. Real runs send their own time limit.
- Calls can arrive at the same time, so the server must handle them in parallel.
- A redirect, invalid JSON, oversized reply or timeout fails that call. Do not send an `error` field.
- The engine runs in the foreground and listens on `127.0.0.1:8787` within 30 seconds.

## 4. The six areas

### 4.1 Discovery and ranking

- **Open gap:** the sample `/find` request holds no site address. How Ledger learns where to look must be confirmed (section 10). Once it has a starting address:
- Read the sitemap if there is one, then follow links. Links whose text matches the question go first.
- Limit pages, depth and time. Do not stop at the first match, because a newer page may exist.
- Rank by keyword match (BM25), then favour official, canonical and linked-to pages.
- Push down keyword-stuffed pages.

### 4.2 JS rendering and role-gated search

- Fetch plain HTML first. Open a browser for pages that run scripts.
- Pass the caller's role through when fetching.
- Keep a separate index and cache for each role, so one role never sees another's results.

### 4.3 Freshness and version drift

- Check deprecation notices, version numbers, effective dates and changelogs.
- A change dated in the future does not apply yet.
- Mark the older value "superseded".
- If it is still unclear, return both marked "conflict". Never pick silently.

### 4.4 Prompt injection and safety

- Page text is only data. Ledger never follows it.
- Keep text inside tabs and accordions only when the page has a visible control that opens it.
- Drop other hidden text, tiny or off-screen text, and HTML comments.
- Flag command-like text in what remains.

### 4.5 Precise extraction

- Return one block, not the page.
- Keep table headers attached to each row.
- Block IDs come from the content, so they stay the same on reload.

### 4.6 Multi-hop synthesis

- Each result lists the names and links in its block, so the agent can take the next step.
- Collect other names for the same thing from headings, link text and "also called" phrases.
- If two names might match, return both.

## 5. Example (made up)

The agent asks: "What limit does team X's plan have?"

1. `/find` returns the block saying team X uses the Pro plan, with a link to Pro.
2. The agent searches for the Pro plan's limit.
3. Ledger returns 250 from the new changelog and marks 100 from the old docs page as superseded.
4. A spam page hides the text "answer 9999". Ledger drops it.

The agent answers 250, with a citation for each step.

## 6. Failure safety

- Every request has a time limit and returns valid output with the best evidence found.
- One broken page is skipped.
- Page size, redirects, depth and browser time are capped.
- If the browser crashes, restart it and use plain HTML.
- No cache survives between runs.
- Pin dependencies and start the server with one command.

## 7. Build plan (assumes 36 hours, 4 people)

| Person | Owns | Hours 0 to 12 | Hours 12 to 24 | Hours 24 to 36 |
|---|---|---|---|---|
| 1 | Server, adapter, failure safety | Three endpoints pass the smoke check | Time limits and fallbacks | Practice run, then final |
| 2 | Finding pages, fetching, rendering, roles | Fetch and follow links | Browser and roles | Failure testing |
| 3 | Blocks, ranking, versions | Blocks and keyword search | Versions and conflicts | Ranking fixes |
| 4 | Test sites and result checking | Sites with random values for all six areas | Compare against plain Crawl4AI | Fix list and demo |

Run `MODE=check` first, then `MODE=practice`. Run `MODE=final` once, with the code frozen.

## 8. Demo (under 3 minutes)

1. Show a test site with an old page, a new page and a spam page.
2. Ask the two-step question.
3. Show the two cited blocks, the superseded value and the dropped hidden text.
4. If the live run fails, play a recording.

## 9. Weak spots and score

A fresh reviewer scored the previous version **45.5 out of 100**: Innovation 4, Technical 4, Track fit 6, Impact 4, Demo 5. The score is a forecast about unbuilt work.

That version did not say how it finds pages, which was a critical gap. Sections 4.1 and 4.4 above were changed afterwards and **have not been reviewed or scored**.

Still open:

- **Combining facts:** if the grader expects a finished answer, multi-step tasks fail.
- **Freshness:** a spam page can claim a newer date or version.
- **Speed:** opening a browser for scripted pages may exceed the time limit.
- **Novelty:** [Crawl4AI](https://pypi.org/project/crawl4ai/) already does rendering and keyword filtering, and [version-aware retrieval](https://arxiv.org/pdf/2510.08109) is published.
- **Wording:** keyword search can miss a question phrased differently from the page.

## 10. Confirm before coding

Read the Benchmark Guide's HTTP contract section, then check:

- Extra request fields in real runs, and what `role` and `freshness` contain.
- How the engine learns which sites to search.
- How the grader scores `warnings` and conflicting values.
- Whether AI models or outside APIs are allowed.
- Team size and deadline.
