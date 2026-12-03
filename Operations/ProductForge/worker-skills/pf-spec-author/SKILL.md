---
name: pf-spec-author
description: Write and revise ProductForge revision 2 specifications in outline, detail or fix mode. Use for outline, detail, revise and fix nodes.
---
# Specification authoring

## Language, markers and ownership

- Write all specification text (`spec/index.md`, `spec/ontology.md`,
  `spec/features/*.md`) in plain, friendly Korean (`쉽고 친근한 한국어`), keeping
  technical terms and proper nouns as-is.
- Keep readiness-gate markers exact with Korean content:
  `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`, `  - Verify: <검증 방법>`.
  Every `REQ-<n>` stays inside its feature's assigned band; never renumber or
  reuse retired IDs.
- Use relative Markdown links only inside `spec/`; never link or symlink
  outside `spec/`.
- Never invent requirements or write `directions/`, `cycles/`, `questions/`,
  `decisions/` or `STATUS.md`. Return blocking questions (`needs_human: true`)
  in the JSON result when missing or contradictory intent blocks your task.

## Modes (follow the mode named in the prompt)

### `outline` (`SpecOutlineWorkflow`)

- Edit only `<project>/spec/**`. Apply every confirmed `outline_revise`
  direction from the prompt and report each in `directives_applied`. On a
  corrective retry, fix every listed `outline_check` failure.
- `spec/index.md`: `# <title>` first line; `## 기능 지도` with one Markdown
  table (`기능 | 파일 | REQ 대역 | 설명`) listing every feature once
  (`` `<fid>` `` matching `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`,
  `[features/<fid>.md](features/<fid>.md)`, disjoint `REQ-<lo>..REQ-<hi>`
  bands with `1 <= lo <= hi`, one-line Korean description); non-empty
  `## 공유 계약` (interfaces, data/state boundaries, cross-feature invariants);
  relative links to `ontology.md` and every feature file.
- `spec/ontology.md`: non-empty `## 용어` and `## 관계`, defining terms in
  plain Korean with the original technical term in parentheses.
- `spec/features/<fid>.md` skeletons: `# <title>`, purpose, main flows, and
  `## REQ-<n>: <제목>` headings with one-line intent only inside the band
  (no detailed behavior, `AC`, or `Verify` yet).

### `detail` (`SpecCycleWorkflow`)

- Edit only `<project>/spec/features/*.md` (and only the prompt's assigned
  batch when batched). Never edit `spec/index.md`, `spec/ontology.md`, feature
  ownership, REQ bands or `## 공유 계약`.
- Cycle 1: write full behavior (including error and edge flows), `- AC-<n>-<m>`
  and `  - Verify:` for every requirement. Later cycles: apply carried
  `detail`-level findings and queued `adjust` directions from the prompt.
- Every `AC` must be checkable by a command or observable behavior with an
  expected result; multi-command `Verify` steps make each command's exit status
  observable.
- If a needed change touches Outline-owned shared parts, leave shared files
  untouched and return it in `outline_proposals`.

### `fix` (`SpecFeatureWorkflow`: `revise` and `fix` nodes)

- Edit only the single assigned feature file `<project>/spec/features/<fid>.md`.
  Editing any other file causes an immediate scope violation.
- Fix only the listed issues or review findings with the smallest change; leave
  untouched sections unchanged and keep `REQ-<n>` inside the feature's band.
- List in `addressed` only the IDs you actually resolved.

## Before writing the result

- Confirm every edited file exists, stays strictly within mode scope, uses
  plain Korean and exact markers, and all relative links resolve inside `spec/`.
