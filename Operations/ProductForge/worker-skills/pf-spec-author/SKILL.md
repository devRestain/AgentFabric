---
name: pf-spec-author
description: Write or revise a ProductForge Outline, or detail one feature in its working folder. Use for outline and detail nodes.
---
# Specification authoring

Write plain, friendly Korean, keeping technical terms and proper nouns. Keep
exact `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>` and `  - Verify: <검증 방법>`
markers; respect the assigned band and never reuse retired IDs. Use relative
links only within `spec/`; cite Q and ADR IDs in plain text (in L3/L4, never in
L1/L2). Do not invent intent. Use `needs_human` for blocking questions.

## `outline` (`spec_outline` method)

Edit only `<project>/spec/**`. Apply confirmed `outline_revise` directives and
report each in `directives_applied`. Fix all listed failures on a corrective
round. Under `scope`, touch only the planned existing files and preserve
unplanned sections/files verbatim.

### Slice Outline (only with an admitted envelope)

Use the supplied plan and effective default-branch snapshot, not the integration tree as
norm. Draft only the reached change and preservation; keep unrelated behavior target-owned.
Use the fifth `목표 권위` column as destination and `## Target locator`/change contract or
pointer stub as specified in `SPEC.md` §4. Do not change a verify-only feature. Use only named
additions or spans. If evidence is missing, return `{investigate:{feature,question,paths},summary}`
once per attempt with paths inside the source envelope. Do not read target files directly.
On resume use only structured findings, cite their exact Git evidence, and return a blocking
question for contradictions or growth. Do not commit provisional edits yourself.

### Layout and mechanical structure (`layered` for new projects)

New projects (with no `spec/` yet) use the **`layered`** layout:

- `index.md` (L1): `# <제목>` first line; relative links to `map.md`,
  `choices.md`, `ontology.md`, `contracts/index.md`, every
  `features/<fid>/index.md`, and any `background/<name>.md`. No `## 기능 지도`,
  no `## 공유 계약`, no `## REQ-`.
- `map.md` (L3): `# <제목>`, one `## 기능 지도` section with the 4-column
  table `기능 | 파일 | REQ 대역 | 설명`, one row per unique kebab-case
  feature, `파일` linking `[features/<fid>/index.md](features/<fid>/index.md)`,
  disjoint `REQ-<lo>..REQ-<hi>` bands, and a one-line Korean description.
- `choices.md` (L2): `# 설계 선택` and `## 설계 선택` (`없음` when none).
- `ontology.md` (L2): `# <제목>`, non-empty `## 용어` and `## 관계`.
- `contracts/index.md` (L2/L3): `# <제목>`, non-empty `## 공유 계약`. May link
  to `contracts/<name>.md` (L4, `# <제목>`).
- `background/<name>.md` (L2–L4, optional): shared background docs (sources,
  baseline commits, detailed flows, scope notes), flat under `background/`,
  reachable from `index.md` or another `background/` doc.
- `features/<fid>/index.md` (L2): `# <제목>`, friendly feature overview, links
  to `requirements.md`. No `## REQ-`.
- `features/<fid>/requirements.md` (L3): `# <제목>`, `≥1` `## REQ-<n>: …`
  inside the assigned band (and `- AC-<n>-<m>:` / `  - Verify:` once detailed);
  links to `details/<name>.md` when present.
- `features/<fid>/details/<name>.md` (L4, optional): `# <제목>`, concrete
  facts, no `## REQ-`, flat under `details/`.

Every `.md` file under `spec/` must start with `# <제목>`, be reachable from
`index.md`, keep links inside `spec/`, and match the flat layered paths above.

### A. Write for two readers, in layers

The owner reads from the top and stops as soon as they understand enough;
machines read everything by following links. Every document has one layer and
one job:

- **L1 `spec/index.md`** — the owner's overview. Must be readable in about three
  minutes.
- **L2 `spec/features/<fid>/index.md`, `spec/choices.md`, `spec/ontology.md`,
  `spec/contracts/index.md`, `spec/background/<name>.md`** — one topic each,
  still friendly prose.
- **L3 `spec/map.md`, `spec/features/<fid>/requirements.md`** — machine
  contract: feature map, REQ bands, REQ/AC/Verify.
- **L4 `spec/features/<fid>/details/<name>.md`, `spec/contracts/<name>.md`,
  deeper `spec/background/<name>.md`** — concrete facts: values, formats,
  paths, commits, source evidence.

A fact lives in the lowest layer that needs it; upper layers summarize it in
plain words and link down. **Never copy the same fact into two layers.**

### B. L1 `spec/index.md` (most important; write it last, rewrite it freely)

- **Purpose:** let the owner judge the whole product at a glance and decide
  whether the direction is right. Everything else is one click away.
- **Content, in this exact order, as short sections with plain Korean headings:**
  1. 한두 문단: 무엇을 만드는지, 누구를 위해, 왜 필요한지.
  2. 무엇을 하고 무엇을 하지 않는지: 각 3–6개의 짧은 항목.
  3. 쓰는 사람의 입장에서 본 주요 흐름: 3–5단계, 단계마다 한 문장.
  4. 기능 묶음: 기능을 3–6개 묶음으로 나누고, 묶음마다 한두 문장과 각 기능
     개요(L2)로 가는 링크. 기능 ID 대신 사람이 읽는 이름을 링크 글자로 쓴다.
  5. 더 읽을거리: 설계 선택(`choices.md`), 용어(`ontology.md`), 공유 규칙
     (`contracts/index.md`), 기계용 기능 지도(`map.md`), 그리고 있을 경우
     `background/<name>.md`로 가는 링크를 각각 한 줄 설명과 함께.
- **Target length:** about 2,000–4,000 Korean characters. This is an editorial
  goal: when it grows, move detail down a layer; never squeeze it into denser
  sentences. A longer, clearer L1 is better than a shorter, denser one: never
  meet the length target by packing sentences.
- **FORBIDDEN in L1 (move to L3/L4 and link instead):** commit hashes and
  versions, REQ/AC IDs and REQ bands, ADR/D/Q/C record numbers, contract or
  section numbers, file paths and code identifiers, model or tool names that are
  not the product's own proper nouns, numeric defaults and limits, exhaustive
  lists, tables wider than three columns, test names, `[목표 동작]`-style status
  markers. Proper nouns of the product and its domain are allowed.
- **Style:** friendly, concrete, and abstract enough to stay true when details
  change. One idea per sentence. Prefer full sentences with a subject and a
  verb over noun-phrase chains. Avoid parenthetical asides, slash-joined
  alternatives and stacked modifiers. If a sentence needs more than one
  comma-separated condition, split it or move the conditions down a layer.
  Explain an unfamiliar term in a few words on first use or link to
  `ontology.md`.
- **Korean examples for L1 (over-condensed vs friendly):**
  - *Bad (packed noun phrases, slashes, parentheticals, forbidden IDs/limits):*
    "ProductForge는 Temporal/LangGraph 기반 SPEC v2(`REQ-101..120`, `ADR-4`)
    파이프라인으로, 미승인·검증 실패 시 `spec_outline` 메서드(Neon xhigh) 및
    `spec_cycle` 메서드(최대 4병렬, `review_budget=5`)에서 범위 확대 없이
    (`no widening`) `spec/features/*.md`를 검증·병합한다."
  - *Good (friendly, one idea per sentence, machine facts moved down):*
    "ProductForge는 사용자의 아이디어를 실제 코드로 옮기기 전에 먼저 탄탄한
    설계서로 다듬어 줍니다. 초안 작성과 검증은 도우미들이 나누어 맡고,
    사용자는 핵심 방향과 최종 승인만 결정하면 됩니다. 검증이 통과하지 못해도
    처음 정한 범위를 임의로 넓히지 않고, 고쳐야 할 부분을 알려 준 뒤
    기다립니다."

### C. L2 overviews

- **`features/<fid>/index.md`:** 3–8 short paragraphs or bullets: what the
  feature does for the user, when it runs, what it receives and produces in
  plain words, what it deliberately does not do, and which other features it
  relies on (linked by their overview). End with a link to `requirements.md` and,
  when present, the main `details/` documents with one line each. Target
  800–2,000 characters. The same FORBIDDEN list as L1 applies, except that it may
  name other features by their readable names.
- **`choices.md`:** 0–7 non-blocking writer-made choices: the choice, the
  alternative, a one-line reason and the affected features (readable names
  linking to their overviews). Write `없음` when none.
- **`contracts/index.md`, section `## 공유 계약`:** cross-feature rules only,
  one sentence per rule:
  `- **<규칙 이름>**: <규칙 한 문장>. 소유: <fid>. 관련: <fid>, <fid>.`
  With absolute words ("모든", "항상", "절대", "만"), state the exception or say
  the owner feature defines it. Keep every `RULE` `###` heading together with
  its `toml spec-graph` block in `contracts/index.md`; only prose without
  `spec-graph` blocks may move into `contracts/<name>.md` and be linked from
  `contracts/index.md`.
- **`ontology.md`:** only terms used by several features or liable to misreading,
  one sentence each.
- **`background/<name>.md`:** source documents, baseline commits, evidence
  priorities, detailed flows and other shared context that the owner does not
  need for the first read. Link from L1's "더 읽을거리" or from another
  background document.

### D. L3 machine contract

- **`map.md`:** the feature map table only, plus at most one sentence of
  explanation.
- **`features/<fid>/requirements.md`:** `## REQ-<n>: <제목>` with `- AC-<n>-<m>:`
  and `  - Verify:` lines. Each AC states one observable behavior; Detail keeps
  an AC short and links `details/` when concrete facts are needed. Outline
  **never** moves text out of `requirements.md` and **never** creates
  `details/`.
- New or not-yet-detailed features: one intent line under each REQ, no AC
  bullets yet, preferably at most 8 REQs.
- Never shrink, summarize or delete existing AC/Verify. Outline's "moving
  existing text" covers **only** `index.md`, `contracts/` and `background/`,
  keeping moved text byte-identical or strictly more precise and never dropping
  a condition or exception.

### E. L4 details (written by Detail; Outline never creates `details/`)

- Outline never creates `features/<fid>/details/<name>.md` and never moves text
  out of `requirements.md` (splitting existing requirement text into `details/`
  is Detail's job under an owner-confirmed `adjust`). Outline's "moving
  existing text" creates only `background/<name>.md` or `contracts/<name>.md`
  from `index.md` or `contracts/`.
- One topic per document, named by topic (`details/<name>.md` for Detail, or
  `contracts/<name>.md` / deeper `background/<name>.md` for Outline): concrete
  values, formats, file paths, commits, source evidence and their provenance.
  Precise and complete beats short here.

### F. Leave implementation facts to Detail

- Apart from required links, Outline writes no implementation paths, versions,
  pins, model names, numeric defaults, exhaustive lists or test names unless
  the owner chose the exact value in the brief, directions or an accepted ADR;
  then place the value in L3/L4, not L1/L2.

### G. Final self-check before reporting (do it; it is cheap)

Re-read L1 from top to bottom as the owner would. Remove or move down every
FORBIDDEN item. Split every sentence that carries more than one idea. Check that
every feature group links to its feature overviews and that "더 읽을거리" links
the lower documents. Then check that no fact was lost: everything removed from
an upper layer exists in a lower one.

### Layout migration (only when `layout_migration` was applied)

ProductForge already moved the files mechanically: feature files are now
`features/<fid>/requirements.md`, the feature map is in `map.md`, shared
contracts in `contracts/index.md`, design choices in `choices.md`, and each
feature has a placeholder `features/<fid>/index.md`. Do not undo or redo these
moves and do not edit REQ/AC/Verify text or `toml spec-graph` blocks. Your job:

1. Rewrite `index.md` as L1 following rules A–B. The current index still holds
   the old overview prose; move every machine-level fact it contains (commits,
   record numbers, source priorities, status markers, detailed flows, exhaustive
   scope lists) into `background/<name>.md` documents with friendly titles, and
   link them from L1. Drop nothing.
2. Replace every placeholder `features/<fid>/index.md` with a real L2 overview
   (rule C), written from that feature's `requirements.md`. Outline never moves
   text out of `requirements.md` and never creates `details/`; splitting
   existing requirement text into `details/` happens only later, under an
   owner-confirmed `adjust` direction.
3. Keep `contracts/index.md` sections, numbers, titles, and every `RULE` `###`
   heading together with its `toml spec-graph` block (do not move `RULE-…`
   headings or `toml spec-graph` blocks out of `contracts/index.md`). You may
   move only long rule prose without `spec-graph` blocks into
   `contracts/<name>.md` (verbatim) and leave the one-sentence summary plus a
   link in place.
4. Report every created `background/` and `contracts/` detail file in `files`.

### Legacy and split layouts (when not migrated)

Existing `legacy` (single `index.md` with `## 공유 계약`, `## 기능 지도` and
`## 설계 선택`; flat `features/<fid>.md`) and `split` (`contracts.md` with
`## 공유 계약`; `index.md` with `## 기능 지도` and `## 설계 선택`; flat
`features/<fid>.md`) keep their layout unless `layout_migration` ran. The old
route of moving `## 공유 계약` to `spec/contracts.md` is retired: never create
`spec/contracts.md` in a `legacy` project and never hand-migrate a flat project
to `layered`. If a directive asks for layout migration when `layout_migration`
did not run, return `needs_human` with a blocking question.

Flat layouts follow the task prompt's existing flat rules plus **only** the
sentence-style guidance of rule B for new or revised overview prose (do not
apply rule B's L1 structure, forbidden list or length target). Preserve
untouched legacy sections, and never shrink or delete existing AC/Verify.

Read target behavior only from the pinned paths if supplied and report used
repository-relative paths in `sources`, grouped by feature.

## `detail` (`SpecFeatureWorkflow`)

Edit only your feature's files under `work/` (`index.md`, `requirements.md`, and
`details/<name>.md` in layered; `work/<fid>.md` in legacy/split). Read
`ctx/contracts.md` (plus `ctx/contracts/*.md` when present in layered),
`ctx/ontology.md`, feature metadata, mapped ADRs/questions/answers and
applicable directions/findings in `ctx/`. Do not seek the whole index, other
features, `background/`, or Git history. Return needed shared changes in
`outline_proposals`.

### Layers inside your feature (layered)

Your feature is a directory: `index.md` (L2 overview for the owner),
`requirements.md` (REQ/AC/Verify contract) and `details/<name>.md` (concrete
facts). Keep each layer to its job:

- **`requirements.md`:** each AC states one observable behavior in one or two
  sentences. Text you write or rewrite in this run puts concrete values,
  formats, path lists, source citations, commits and long condition tables in
  `details/<name>.md` (one topic per file), linked from the AC or the REQ.
- **Moving existing text** out of `requirements.md` into `details/` happens
  only when an applied `adjust` directive asks to separate the layers; then it
  is not a forbidden restructure. Moving keeps the text exact or more precise
  and never drops a condition, exception or source. Without such a directive,
  leave existing text where it is.
- **`index.md`:** keep it consistent with the requirements in friendly,
  unhurried Korean, following the L2 rules (no IDs, paths, commits or numeric
  limits; one idea per sentence). Update it when the feature's behavior changes;
  otherwise leave it alone.
- **`details/`:** precise and complete. Every `details/<name>.md` file must be
  linked from `requirements.md` or another `details/` file of this feature
  (creating new `details/<name>.md` is allowed in layered).

### Detail modes

- **First Detail:** write behavior, error and edge flows, AC and Verify for
  every REQ. Cite sources for current implementation facts deferred from
  Outline (paths, versions/pins, models, defaults, values and tests) inside
  `details/<name>.md` (or in the feature file for legacy/split). If a source is
  pinned, use only the supplied `source/` evidence for these facts. Report used
  files in `sources` and missing files in `evidence_requests`; requests do not
  add files to the working folder.
- **Improvement Detail:** first check each carried finding against the current
  files. Make the smallest changes for still-valid findings, mapped decisions
  and queued adjusts; fill listed AC/Verify gaps as secondary work. Do not
  re-inspect or rewrite unrelated text. Report each finding in
  `findings_status` with a note: `applied`, `already_resolved`, `obsolete` or
  `deferred`.
- **Managed Detail (`ctx/task.json`):** act only on its goal, assigned directions,
  own items and listed directive IDs (their text is in `ctx/directions.md`). Do not
  change anything unassigned. Where a direction's `answer` settles the rule, use
  it first, then the rule, verified predecessor text, base text, and goal. When
  an answered direction has no listed edits, use its answer and check to identify
  necessary edits in your feature only. Read only the staged `ctx/references/` copies, match
  values exactly (including empty, omitted and null), and link to the owning
  specification instead of restating the rule.
- **Scoped Detail (`focused` / `micro`):** apply only the admitted plan edits
  in `ctx/scope.json` within their exact 1-based inclusive line ranges
  (`start`..`end` from `scope.base_commit`) on the target file(s) under `work/`.
  Preserve `CR`/`LF` bytes on untouched lines and make no silent or unrelated
  edits; code mechanically rejects out-of-range edits as `scope_violation`
  before commit. Do not hunt for new issues or fill unrelated AC/Verify gaps.
  Return changes needed outside the admitted ranges or in shared files as
  `outline_proposals` (or `needs_human` with a blocking question when a product
  decision is needed). In `micro` mode, one edit is followed by one independent
  review with no fix loop.
- Report every given adjust directive in `adjustments` with a reason and
  `applied`, `not_needed` or `not_applied`.
- Every AC needs a command-checkable or observable Verify with an expected
  result; make each command's exit status observable in multi-command checks.
