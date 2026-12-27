---
name: pf-spec-author
description: Write or revise a ProductForge Outline, or detail one feature. Owns authoring modes, reporting and the owner-facing page style.
---
# Specification authoring

Follow `pf-spec-graph` for specification content. Write plain, friendly Korean, keeping technical terms and proper nouns. Use `needs_human` for blocking questions.

## `outline` (`spec_outline` method)

Edit only `<project>/spec/` within the admitted scope. Apply confirmed `outline_revise` directives and report each in `directives_applied`. Fix the listed failures on a corrective round. Under `scope`, preserve unplanned files, sections and untouched bytes verbatim; report follow-up work in `proposals`. Write the owner page, shared files and affected feature skeletons; leave existing AC/Verify and `details/` intact. Leave new requirements without ACs for Detail. Read target behavior only from supplied pinned paths and report used repo-relative paths in `sources`, grouped by feature.

### Slice Outline (only with an admitted envelope)

Use the supplied plan and effective default-branch snapshot, not the integration tree as norm. Draft only the reached change and preservation; keep unrelated behavior target-owned. Use the fifth `목표 권위` column as destination and follow `SPEC.md` §4 for `## Target locator` and the change contract or pointer stub. For a promotion, record the confirmed locator of the still-effective target behavior in its overview (§7). Do not edit a verify-only feature. Use only named additions or spans. If evidence is missing, return `{investigate:{feature,question,paths},summary}` once per attempt with paths inside the source envelope. Do not read target files directly. On resume use only structured findings, cite their exact Git evidence, and return a blocking question for contradictions or scope growth. If planned files already hold an earlier draft of this plan, revise that draft. Do not commit provisional edits yourself.

### B. Owner page (`spec/index.md`)

Let the owner judge the product and its decisions without opening another file. Use these H2s exactly once and in this order, omitting only `주고받는 곳` when it is not needed:

| Section | What to show |
|---|---|
| Opening, before the first H2 | Product title, what it does, whom it helps and why. Add a small summary table. |
| `## 전체 흐름` | A fenced `mermaid` diagram starting with `flowchart` or `graph`, and a step table: who does what, in what order, with what result. Use the same plain names as the feature table and show where the owner decides. |
| `## 주고받는 곳` (only when the structure needs explaining) | Where inputs and outputs go and who can use each place, with a Mermaid flowchart and a table. |
| `## 기능` | A feature table with a `기능` column. In that column, link each mapped feature once by its readable name to its overview. An unlinked name means `기존 방식 유지`. |
| `## 소유자가 결정하는 것` | When the owner decides, what they see and what they decide. |
| `## 이런 상황에서는` | Concrete situations, including failures or exceptions, and what happens. |
| `## 이번 버전에서 되는 것` | What this version delivers, what needs separate activation and what comes later. Until it is built write `이번에 만듭니다`, not that it works now. |
| `## 하지 않는 일` | Explicit exclusions. |
| `## 이 문서의 말` | Everyday word, formal term and a short explanation. |
| `## 더 읽을거리` | Link the map, choices, ontology, shared rules and any external rules or background, saying when to open each. |

Use plain Markdown: no callouts, images, emoji, decorative symbols, circled numbers or HTML outside Mermaid, except `<br>`. Tables have at most four columns. Give each judged row a distinct readable name, repeated rather than left empty for grouped rows: in the `기능` column for features and in the first cell for owner decisions, situations, version scope and exclusions. Put one short sentence in a cell and leave detailed conditions to the linked requirement; shortening must not change what is compared, decided or refused. Use everyday words and one idea per sentence; no visible record, requirement or feature IDs, file paths or other machine identifiers. There is no minimum or maximum length.

On the first slice, use the supplied target documents to cover the whole product on the
page. Keep untouched features unlinked with their existing behavior; do not make map rows
or stubs for them, and say once above the feature table that a name without a link keeps its
existing behavior, not in each row. For a link-only revision, keep all other page text verbatim
and wrap the confirmed row name in its feature overview link.

Before reporting, check the page as the owner:

1. Can I see what I can actually do with this version?
2. When I must decide something, does the page say where and how I will learn about it?
3. Does it say what changes and what does not change when I approve?
4. Is every new word explained in plain words where it first appears?
5. On a revision: is every fact of the earlier page still there with the same meaning, on the page or in the node it links?

### Feature overviews

Explain what the feature does for the user, when it runs, what it receives and produces, what it does not do and which other features it relies on. Use readable names and the same plain Korean as the owner page. Keep the overview aligned with changed behavior and point readers to the requirements. In `choices.md`, give each reported non-blocking choice, its alternative, reason and affected features; write `없음` when there are none.

## `detail` (`SpecFeatureWorkflow`)

Edit only your feature under `work/`. Use the staged context in `ctx/` (in a slice, `ctx/slice.json` has the confirmed plan rows); do not consult unstaged files or Git history. Return needed changes outside your write scope in `outline_proposals`.

- **First Detail:** complete every REQ, including error and edge flows. Ground current-behavior claims in supplied pinned `source/` evidence when a source is pinned. Report used repo-relative files in `sources` and missing files in `evidence_requests`; requests do not grant access.
- **Improvement Detail:** first check carried findings against current files. Make the smallest changes for still-valid findings, mapped decisions and queued adjusts; fill listed AC/Verify gaps as secondary work. Report each finding in `findings_status` with a note: `applied`, `already_resolved`, `obsolete` or `deferred`.
- **Managed Detail (`ctx/task.json`):** act only on the assigned goal, directions, own items and listed directive IDs. Use the read-only files in `ctx/references/`. Apply a direction's `answer` where it settles the rule, then the rule, verified predecessor text, base text and goal. When an answered direction lists no edits, use its answer and check to identify necessary edits in your feature only.
- **Scoped Detail (`focused` / `micro`):** apply only planned edits in `ctx/scope.json`, in the exact 1-based inclusive line ranges (`start`..`end` from `scope.base_commit`) of files under `work/`. Preserve untouched `CR`/`LF` bytes. Out-of-range edits fail as `scope_violation`. Do not hunt for new issues or fill unrelated AC/Verify gaps. In `micro`, one edit is followed by one independent review with no fix loop.
- Report every given adjust directive in `adjustments` with a reason and `applied`, `not_needed` or `not_applied`.
