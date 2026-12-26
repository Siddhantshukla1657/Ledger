# Ledger: Design Document

> **Status:** Draft | **Last updated:** 26 December 2026 | **Design direction:** Swiss Minimal + Deep Ocean

## 0. Design at a Glance

| | |
|---|---|
| **Concept** | Swiss Minimal: evidence laid out in a strict grid, with nothing decorative competing with it |
| **Color theme** | Deep Ocean: calm, competent, trustworthy |
| **Mood keywords** | precise, credible, calm, plain |
| **Typefaces** | Inter (headings and body), JetBrains Mono (block IDs, JSON) |
| **Signature detail** | A citation rail: a thin left rule on every block that carries its status in color and text |
| **Platforms** | HTTP API (the product) and a local web Demo Evidence Viewer (proposed, for the demo only) |

## 1. Design Direction

### 1.1 Concept and Rationale
Swiss Minimal and Deep Ocean were auto-selected. Judges get under three minutes, so they must see at once which block is current, which is superseded and where each came from. Hierarchy and alignment do that better than effects.

The viewer is a proposed addition to the idea document. It is not part of the `agent-search/1` contract and is built only in Phase 3.

**Alternatives considered**

| Rank | UI concept | Color theme | Why it lost to #1 |
|---|---|---|---|
| #2 | Dark Tech | Ink & Signal | Glow and dark canvas can wash out on a projector |
| #3 | Editorial | Graphite & Gold | Suits long reading more than status comparison |

### 1.2 Mood and Personality

| We are... | ...but not |
|---|---|
| Precise | Cold |
| Plain | Bare |
| Confident | Overclaiming |

### 1.3 Design Principles
1. **Show the proof.** Every fact appears with its citation. *In practice:* the Trace View never shows a value without URL, position and date.
2. **Never pick silently.** *In practice:* conflicting blocks sit side by side, both marked "Conflict".
3. **Small slices.** *In practice:* the Block Inspector opens one block, not the page.
4. **Words before color.** *In practice:* every status has a text label.

### 1.4 References
- International Typographic Style: grid and type hierarchy.
- API documentation consoles: request beside response.
- Version diff views: old and new value side by side.

## 2. Voice, Tone and Content Style
- **Voice:** direct, factual, no hype.
- **Errors:** say what happened and what Ledger did instead.

| Moment | Do | Don't |
|---|---|---|
| Empty | "No trace yet. Run the two-step question." | "No data." |
| Page failure | "1 page skipped. Showing the best evidence found." | "Fatal error." |
| Superseded | "Superseded by a newer changelog entry." | "Wrong." |
| Dropped text | "Hidden text removed: no visible control opens it." | "Attack blocked!" |

Sentence case everywhere. No exclamation marks.

## 3. Color System

### 3.1 Palette and Impression
Deep blue carries actions and links, so citations feel dependable. Teal is used only as a decorative accent. Status colors are reserved for evidence state.

### 3.2 Core Palette

| Role | Token | Light | Dark |
|---|---|---|---|
| Background | `--color-bg` | #F5F8FC | #0D1521 |
| Surface | `--color-surface` | #FFFFFF | #141F30 |
| Surface raised | `--color-surface-raised` | #FFFFFF | #1C2A3F |
| Primary | `--color-primary` | #0B3D91 | #7FAAF5 |
| Primary hover | `--color-primary-hover` | #09337A | #9ABCF7 |
| Primary pressed | `--color-primary-pressed` | #072963 | #6795E6 |
| On primary | `--color-on-primary` | #FFFFFF | #0D1521 |
| Accent | `--color-accent` | #2EC4B6 | #4FD1C5 |
| Text | `--color-text` | #0F1B2D | #E6EDF7 |
| Text muted | `--color-text-muted` | #5B6B80 | #9AABC2 |
| Border | `--color-border` | #D5DEEA | #2A3A52 |

### 3.3 Semantic Colors

| Meaning | Token | Light | Dark | Usage |
|---|---|---|---|---|
| Success | `--color-success` | #106B45 | #5FD39A | Current |
| Warning | `--color-warning` | #8A5300 | #F5C26B | Conflict, superseded |
| Error | `--color-error` | #B42318 | #FF8A80 | Flagged or dropped text |
| Info | `--color-info` | #175CD3 | #8AB8FF | Notices |

### 3.4 Usage Rules
- 60% background and surface, 30% text, 10% primary and accent.
- One primary button per view.
- No gradients. Accent is never used for text on light backgrounds.

### 3.5 Contrast Verification (WCAG 2.1)

| Pairing | Light | Dark | Pass |
|---|---|---|---|
| Text on background | 16.23:1 | 15.55:1 | AAA |
| Text on surface | 17.28:1 | 14.05:1 | AAA |
| Muted on background | 5.11:1 | 7.83:1 | AA |
| Button label on primary | 10.04:1 | 7.83:1 | AAA |
| Accent on background | 2.04:1 | 9.82:1 | Light fails: decorative only |
| Error on background | 6.17:1 | 8.02:1 | AA light, AAA dark |
| Success on background | 6.14:1 | 9.83:1 | AA light, AAA dark |
| Warning on background | 5.94:1 | 11.18:1 | AA light, AAA dark |

## 4. Typography

| Role | Font | Weights | Fallback |
|---|---|---|---|
| Headings and UI | Inter | 400, 600, 700 | system-ui, sans-serif |
| Data | JetBrains Mono | 400, 500 | ui-monospace, monospace |

| Style | Size / line height | Weight | Usage |
|---|---|---|---|
| H1 | 32 / 40px | 700 | View title |
| H2 | 22 / 30px | 700 | Section |
| H3 | 18 / 26px | 600 | Block heading |
| Body | 16 / 24px | 400 | Block text |
| Caption | 13 / 18px | 600 | Status, metadata |
| Mono | 14 / 20px | 400 | IDs, JSON |

Maximum line length is 72 characters. Use tabular numbers. Never truncate evidence text.

## 5. Layout, Spacing and Shape

| Breakpoint | Columns | Gutter | Margin |
|---|---|---|---|
| Below 640px | 4 | 16px | 16px |
| 640 to 1024px | 8 | 24px | 32px |
| Above 1024px | 12 | 24px | 48px, max width 1200px |

Spacing scale (4px base): 4, 8, 12, 16, 24, 32, 48, 64.

| Element | Radius | Border |
|---|---|---|
| Buttons, inputs | 4px | 1px |
| Cards | 4px | 1px, plus 4px status rail on the left |
| Status labels | 2px | 1px |

Depth comes from borders and surface color. There are no shadows.

## 6. Iconography and Imagery
Text labels carry meaning. The only icons are 16px inline SVG marks for current, conflict and flagged, always beside a word. There are no illustrations or photos.

## 7. Motion
Motion confirms actions and never decorates.

| Token | Duration | Easing | Usage |
|---|---|---|---|
| `--motion-fast` | 120ms | ease-out | Hover, press |
| `--motion-base` | 180ms | ease-out | Step reveal, panel open |

Each trace step fades in as its reply arrives. Under `prefers-reduced-motion`, all transitions are removed.

## 8. Information Architecture

```mermaid
graph TD
    TraceView[Trace View] --> Inspector[Block Inspector]
    Inspector --> TraceView
```

Trace View is the landing view. Selecting a block opens Block Inspector. A back link returns.

## 9. User Flows

**Feature list**

| Feature | Phase |
|---|---|
| Evidence Endpoints | Phase 1 |
| Site Discovery | Phase 1 |
| Block Extraction | Phase 1 |
| Block Ranking | Phase 1 |
| Test Sites and Result Checker | Phase 1 |
| JS Rendering | Phase 2 |
| Role-Gated Search | Phase 2 |
| Freshness and Conflicts | Phase 2 |
| Injection Filtering | Phase 2 |
| Multi-Hop Links | Phase 2 |
| Failure Safety | Phase 2 |
| Demo Evidence Viewer | Phase 3 |

### 9.1 Agent evidence flow

```mermaid
flowchart LR
    A[Question] --> B[/find]
    B --> C[/inspect]
    C --> D[/open]
    D --> E{Another hop?}
    E -->|Yes| B
    E -->|No| F[Agent writes cited answer]
```

The agent finds sources (Site Discovery, Block Ranking), inspects the outline (Block Extraction), opens one block (Evidence Endpoints) and follows a name or link (Multi-Hop Links). Warnings report version drift and flagged text. A failed page is skipped. JS Rendering and Role-Gated Search act during fetching.

### 9.2 Demo flow

```mermaid
flowchart LR
    A[Show test site] --> B[Run two-step question]
    B --> C[Two cited blocks]
    C --> D[Superseded value]
    D --> E[Dropped hidden text]
```

The Demo Evidence Viewer replays a fixed two-step script against the live endpoints. It does not reason or write answers. If the live run fails, play the recording.

## 10. Key Screens

### 10.1 Trace View
- **Purpose:** show the steps and evidence for one question.
- **Serves:** Demo Evidence Viewer, Multi-Hop Links, Freshness and Conflicts, Injection Filtering.

```
+------------------------------------------------------+
| Ledger        Question: team X plan limit   [ Run ]  |
+------------------------------------------------------+
| 1 /find   | [CURRENT]     Team X uses the Pro plan   |
| 2 /find   | [CURRENT]     Limit: 250  (changelog)    |
|           | [SUPERSEDED]  Limit: 100  (old docs)     |
| Notices   | Hidden text removed: 1 item              |
+------------------------------------------------------+
```

| State | Behavior |
|---|---|
| Empty | Prompt to run the question |
| Loading | Current step shows "Waiting" |
| Error | Names the failed call, keeps earlier steps |
| Populated | Steps and cited blocks |

### 10.2 Block Inspector
- **Purpose:** show one block and its outline context.
- **Serves:** Block Extraction, Evidence Endpoints.

```
+------------------------------------------------------+
| < Trace View                                         |
+------------------+-----------------------------------+
| Outline          | | Table row                       |
| H1 Plans         | | Plan: Pro   Limit: 250          |
|  > row (open)    | | URL, date, version, slice_id    |
|  p               | | Warnings                        |
+------------------+-----------------------------------+
```

| State | Behavior |
|---|---|
| Empty | "Select a block" |
| Loading | Outline first, then content |
| Error | "Block could not be opened" |
| Populated | Block, citation and warnings |

## 11. Component Library
- **Buttons:** primary (filled), secondary (outlined). Heights 36 and 44px. States: default, hover, focus, pressed, disabled, loading.
- **Question input:** read-only in the demo, labelled, 44px high.
- **Evidence card:** status label, text, citation line, status rail. Variants: current, superseded, conflict, flagged.
- **Outline list:** indented by heading level; the open item has a primary rail.
- **Step list:** number, endpoint name, elapsed time.
- **Notice:** inline, never a toast, so it stays visible during the demo.

## 12. Interaction Patterns
Run disables until all steps finish. Enter triggers Run. Selecting a card opens Block Inspector. There are no destructive actions.

## 13. Accessibility
- Target WCAG 2.1 AA.
- 2px primary focus outline with 2px offset.
- Semantic landmarks, and a polite live region for new steps.
- Touch targets at least 44px.
- Swiss Minimal risk: hairlines can vanish on projectors, so status rails are 4px and labelled.

## 14. Responsive Behavior
Below 640px the step column stacks above the cards, and the outline collapses above the block.

## 15. Edge Cases

| Situation | Handled by |
|---|---|
| Very long block | Wraps and scrolls |
| Engine offline | Notice with the start command |
| Role has no access | Empty result, no hint of hidden content |
| Slow call (over 3s) | Show elapsed time |
| No results | "No evidence found" |
| Unknown `slice_id` | Notice and return to Trace View |

## 16. Design Tokens

```css
:root {
  color-scheme: light dark;
  --color-bg:#F5F8FC; --color-surface:#FFFFFF; --color-surface-raised:#FFFFFF;
  --color-primary:#0B3D91; --color-primary-hover:#09337A; --color-primary-pressed:#072963;
  --color-on-primary:#FFFFFF; --color-accent:#2EC4B6;
  --color-text:#0F1B2D; --color-text-muted:#5B6B80; --color-border:#D5DEEA;
  --color-success:#106B45; --color-warning:#8A5300; --color-error:#B42318; --color-info:#175CD3;
  --font-body:'Inter',system-ui,sans-serif; --font-mono:'JetBrains Mono',ui-monospace,monospace;
  --radius-sm:2px; --radius-md:4px; --rail:4px;
  --motion-fast:120ms; --motion-base:180ms;
}
@media (prefers-color-scheme: dark) {
  :root {
    --color-bg:#0D1521; --color-surface:#141F30; --color-surface-raised:#1C2A3F;
    --color-primary:#7FAAF5; --color-primary-hover:#9ABCF7; --color-primary-pressed:#6795E6;
    --color-on-primary:#0D1521; --color-accent:#4FD1C5;
    --color-text:#E6EDF7; --color-text-muted:#9AABC2; --color-border:#2A3A52;
    --color-success:#5FD39A; --color-warning:#F5C26B; --color-error:#FF8A80; --color-info:#8AB8FF;
  }
}
```

## 17. Do's and Don'ts

| Do | Don't |
|---|---|
| Label every status in words | Rely on color alone |
| Show citation with each block | Summarise or merge blocks |
| Render page text as plain text | Insert page text as HTML |

## 18. Open Design Questions
- [ ] Will the demo be projected in light or dark mode?
- [ ] Are Google Fonts reachable at the venue, or should the files be bundled?
