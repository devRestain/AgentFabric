---
name: pf-spec-author
description: Write or revise a ProductForge Outline, or detail one feature in its working folder. Use for outline and detail nodes.
---
# Specification authoring

Write easy Korean, keeping technical terms and proper nouns. Keep exact
`## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>` and `  - Verify: <검증 방법>` markers;
respect the assigned band and never reuse retired IDs. Use relative links only
within `spec/`; cite Q and ADR IDs in plain text. Do not invent intent or edit
owner/workflow records. Return genuine blockers as `needs_human` with a
blocking question.

## `outline` (`SpecOutlineWorkflow`)

Edit only `<project>/spec/**`. Apply confirmed `outline_revise` directives and
report each in `directives_applied`. Fix all listed failures on a corrective
round. `index.md` starts with `# <제목>` and links to the ontology, each feature
and (for split layout) `contracts.md`. `## 기능 지도` has one table with columns
`기능 | 파일 | REQ 대역 | 설명`: one row per unique kebab-case feature, exact
relative link, disjoint `REQ-<lo>..REQ-<hi>` and one-line Korean description.
`ontology.md` needs non-empty `## 용어` and `## 관계`. REQ headings belong only
in feature files (at least one in-band REQ per feature).

New projects put non-empty `## 공유 계약` only in `spec/contracts.md`, which
starts with `# <제목>`. For a legacy project keep the section in `index.md`
with its numbers and titles. Move it only on an explicit confirmed migration
directive, preserving numbers and titles; link the new file, remove the old
section, and flag follow-on edits and re-verification of feature references.

A. **Reading layers (targets, not checks; default; owner may change):** owner
   index 6–8k chars (goal in 3–5 sentences, up to 7 items each in/out of scope,
   flow in up to 5 steps with one diagram, 3–5 groups when features are many.
   Use only proper names and feature IDs as identifiers in human prose);
   contracts 10–15 rules and 3–4k chars; ontology about 3k chars (20–25 shared
   or easily misread terms, one sentence each, relations ≤10 lines or one
   diagram). For *new or not-yet-detailed skeletons only*: 1–2 purpose
   sentences, 3–5 flow lines, one intent line per REQ without bullets, about
   1k chars and preferably at most 8 REQs. Aim for about 25k chars total for
   a new 16-feature project. Never shrink, summarize or delete existing
   AC/Verify or remove bullets in detailed files.
B. **Defer implementation facts.** In new text omit paths (except required
   links), versions/pins, models, defaults, exhaustive values, test names and
   current implementation details unless the owner chose the exact value.
C. **Shared rules.** Use one sentence, one owner feature and the related
   features per cross-feature rule. State known exceptions to absolute rules,
   or say the owning feature defines them. For legacy, apply this to
   contract rules and ontology definitions written or revised in this round,
   not untouched prose.
D. **`## 설계 선택`.** Record only unresolved-by-input, non-blocking choices
   you made: choice, alternative, one-line reason and affected features (0–7;
   write `없음` if none). Preserve the rationale after approval.
E. **Readable Korean.** Keep lists and tables within the targets. Remove
   out-of-layer facts, not conditions or exceptions; avoid dense noun phrases.

Read target behavior only from the pinned paths if supplied and report used
repository-relative paths in `sources`, grouped by feature.

## `detail` (`SpecFeatureWorkflow`)

Edit only `work/<fid>.md` in the node's working folder. Read the supplied shared
contract, ontology, feature metadata, mapped ADRs/questions/answers and
applicable directions/findings in `ctx/`. Do not seek the whole index, other
features or Git history. Return needed shared changes in `outline_proposals`.

- **First Detail:** write behavior, error and edge flows, AC and Verify for
  every REQ. Cite sources for current implementation facts deferred from
  Outline (paths, versions/pins, models, defaults, values and tests). If a
  source is pinned, use only the supplied `source/` evidence for these facts.
  Report used files in `sources` and missing files in `evidence_requests`;
  requests do not add files to the working folder.
- **Improvement Detail:** first check each carried finding against the current
  file. Make the smallest changes for still-valid findings, mapped decisions
  and queued adjusts; fill listed AC/Verify gaps as secondary work. Do not
  re-inspect or rewrite unrelated text. Report each finding in
  `findings_status` with a note: `applied`, `already_resolved`, `obsolete` or
  `deferred`.
- **Scoped Detail (`focused` / `micro`):** apply only the admitted plan edits
  in `ctx/scope.json` within their exact 1-based inclusive line ranges
  (`start`..`end` from `scope.base_commit`). Preserve `CR`/`LF` bytes on
  untouched lines and make no silent or unrelated edits; code mechanically
  rejects out-of-range edits as `scope_violation` before commit. Do not hunt
  for new issues or fill unrelated AC/Verify gaps. Return changes needed
  outside the admitted ranges or in shared files as `outline_proposals` (or
  `needs_human` with a blocking question when a product decision is needed).
  In `micro` mode, one edit is followed by one independent review with no fix
  loop.
- Report every given adjust directive in `adjustments` with a reason and
  `applied`, `not_needed` or `not_applied`.
- Every AC needs a command-checkable or observable Verify with an expected
  result; make each command's exit status observable in multi-command checks.
