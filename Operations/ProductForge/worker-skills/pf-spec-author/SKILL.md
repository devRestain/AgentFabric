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

Let the owner judge the product and its decisions without opening another file. Write from what the owner sees and does, flowing once from top to bottom without jumping ahead or repeating yourself.

| Part, in this order | What to show |
|---|---|
| Opening, before the first H2 | Product title, what it does, whom it helps and why, in plain words. Give one concrete, clearly imaginary example (`예를 들어`) in two or three sentences—names the owner knows, one everyday event, what the product does with it and what the owner sees and chooses—so the whole product is clear before the diagram. Show only what this version really does, call a participant by its role when no known name fits, and add no value or choice the specification does not have. Outline what the owner decides and how far this version goes in short sentences, without packing all items into one list or using terms explained later. Until built, write `만듭니다`, never that it works now. |
| `## 한눈에 보기` | One fenced `mermaid` diagram starting with `flowchart` or `graph`. Show only the main steps in chapter order, the owner decisions and what follows each answer, including no, using words clear at first glance. Leave out internal hand-offs. |
| `## 1. <장 제목>` ... | One chapter per stage, in the order things happen. Work done only while building or operating goes in a last chapter. |
| `## 이번 버전의 범위` | One table with the columns `이번에 만듭니다`, `소유자가 승인하면 켭니다`, `다음에 합니다`, `하지 않습니다`; omit an empty middle column. Each cell is one short item; rows need not match across. Under `하지 않습니다`, list only what the owner might otherwise expect and no chapter has already ruled out. |
| `## 다른 곳에서 만나는 이름` (optional) | A two-column table from a plain name on this page to the formal name in other documents, screens or messages. Omit proper nouns kept as-is. |
| `## 더 읽을거리` | Link the map, choices, ontology, shared rules and any external rules or background, saying when to open each. |

**Chapters.** Finish one stage in one chapter, written from the owner's view:

1. Explain in prose what happens, when, and what the owner sees or gets. Introduce a place or concept where first needed—never refer forward to a term explained later. Pick up the opening example by name only where it makes a choice easier to picture.
2. End the explanation with `자세한 내용: [<기능 이름>](features/<fid>/index.md), ...`, comma-separated, keeping map names. Each mapped feature appears once, in its chapter; an unlinked name means `기존 방식 유지`.
3. For each owner decision, add `### 소유자가 정하는 것: <이름>`: how the owner learns of it, what they see on screen (and why any split status matters), and what each choice does including declining. For three or more choices, use a list (`- **보류:** ...`), stating any shared non-approval outcome once outside the bullets.
4. For failures and exceptions, add `### 문제가 생기면` with one distinct failure per bullet (`- **받는 도중에 끊겼다면,** ...`), stating what the owner notices and whether they must act. Split a combined bullet even if its name is cited.

Order 3 and 4 as needed, and omit either when empty. Give every feature, decision, situation and scope item a distinct name. When you split or rename one, update every `근거:` line that cites it. In a narrow Outline, apply this style only to text the scope lets you change; if a needed rename or its `근거:` lines lie outside, keep the name and report it in `proposals`.

**Depth and negative guarantees.** The page is for deciding, not building. Shorten by leaving out what the owner cannot use for a decision, never by squeezing more into a sentence, and move internal enforcement (keys, signatures, locks, formats, internal parts, unseen states) to the linked feature. Never add claims the specification does not support.

- **Lead with what happens.** Prefer positive phrasing (`비공개 망에서만 엽니다`) over starting with what does not happen.
- **Limit "will not" guarantees.** Keep every real owner promise—including what approving changes and does not change, stated once where the owner decides—but state each "will not" boundary at most once on the page, only where the owner could reasonably expect the opposite.
- **Say each thing once.** Do not restate chapter lists or rules in the opening, another chapter, or the scope table. Point back in one short sentence when a later chapter shares a rule or choice set.

**Words (the friend-message check).** Use one name per thing and one verb per act across diagram, headings and prose.

- Keep proper nouns the owner already uses (`Discord`, `PR`, `Skill Markdown`, `Operation`); explain at first use only if needed.
- Check **every other word on the whole page**, not only headings: *would I type this in a message to a friend?* Rewrite stacked Sino-Korean nouns (`대여 확정 잠금`), stiff written words (`아울러`, `상시`, `전문`, `효력`) and ordinary-looking technical words (`복구 사유`, `확정`, `반영`, `대상`, `기준`, `처리 결과`, `이전`) into everyday words and verbs showing what happens.
- Never swap jargon for a vague, cryptic, or ambiguous label (such as `이전` for migration). Name decisions, situations and scope items as the owner would say them (`빌린 책을 더 오래 볼지`, not `대여 기간 연장 승인 여부`).

**Flow, sentences and layout.** Write short paragraphs and start a new one when the subject changes; use numbered lists for steps, plain lists for parallel points, and tables only to compare a few short-word attributes (at most four columns). Do not mention retired tools or past designs unless asked.

- Give each sentence one main job with commas at natural pauses. Use a connector only when it names a real cause, contrast, order, or example; otherwise order the sentences so none is needed, or join two small facts naturally.
- Ordinary Korean clause endings (`-고`, `-면`, `-지만`, `-어서`) are fine for two closely tied facts; ban only chains of three or more clauses, four-item list dumps, and nested modifiers. Unpack stacked nouns into verbs (`결과를 확인하지 못했다면, 자동으로 다시 보내지 않습니다`).
- Rewording must never change what is compared, decided, refused or promised. Check each reworded sentence against the feature documents.

Example:

```markdown
## 2. 책을 돌려받습니다

반납 예정일 전날 아침에 알림을 보냅니다. 예를 들어 내일이 반납일인 책이 두 권이면, 오늘 아침에 한 번만 묶어 알려 드립니다.

자세한 내용: [반납 알림](features/notice/index.md)

### 소유자가 정하는 것: 대여를 막을지

일주일이 지나도 돌아오지 않은 책이 있으면 검토 화면에 띄워 드립니다. 막기로 하면 새 대여만 멈추고, 막지 않으면 알림만 계속 보냅니다.

### 문제가 생기면

- **알림을 보내지 못했다면,** 다음 날 아침에 다시 보냅니다.
```

Use plain Markdown: no callouts, images, emoji, decorative symbols, circled numbers or HTML outside Mermaid (except `<br>`). Show no record, requirement or feature IDs, file paths or machine identifiers.

On the first slice, use the supplied target documents to cover the whole product on the page. Keep untouched features unlinked with their existing behavior; do not make map rows or stubs for them, and say once before the first chapter that a name without a link keeps its existing behavior, not in each item. For a link-only revision, keep all other page text verbatim and wrap the confirmed item name in its feature overview link.

Before reporting, read the page aloud as an owner who knows no other document:

1. Does the opening's concrete example make the product clear before the diagram, and is the page no longer than needed?
2. Would I actually say every word and connector aloud to a friend, with no term used before it is explained?
3. Does every failure bullet cover one problem, and does every decision speak from what the owner sees and does?
4. Is every real promise kept (with no unsupported additions), and is no negative guarantee or rule repeated twice?
5. On a revision: do all owner-approved decisions, limits, promises and `pf-spec-graph` links/headings hold (including the `근거:` lines of every split or renamed item)?

### Feature overviews

Explain what the feature does for the user, when it runs, what it receives and produces, what it does not do and which other features it relies on. Use readable names and the same plain Korean as the owner page. Keep the overview aligned with changed behavior and point readers to the requirements. In `choices.md`, give each reported non-blocking choice, its alternative, reason and affected features; write `없음` when there are none.

## `detail` (`SpecFeatureWorkflow`)

Edit only your feature under `work/`. Use the staged context in `ctx/` (in a slice, `ctx/slice.json` has the confirmed plan rows); do not consult unstaged files or Git history. Return needed changes outside your write scope in `outline_proposals`.

- In Verify, follow `pf-spec-graph`: mark only an intended command with a leading `` `$ command` ``. It must exit 0; write expected failure as `` `$ ! cmd` ``. Leave observable instructions unmarked.
- **First Detail:** complete every REQ, including error and edge flows. Ground current-behavior claims in supplied pinned `source/` evidence when a source is pinned. Report used repo-relative files in `sources` and missing files in `evidence_requests`; requests do not grant access.
- **Improvement Detail:** first check carried findings against current files. Make the smallest changes for still-valid findings, mapped decisions and queued adjusts; fill listed AC/Verify gaps as secondary work. Report each finding in `findings_status` with a note: `applied`, `already_resolved`, `obsolete` or `deferred`.
- **Managed Detail (`ctx/task.json`):** act only on the assigned goal, directions, own items and listed directive IDs. Use the read-only files in `ctx/references/`. Apply a direction's `answer` where it settles the rule, then the rule, verified predecessor text, base text and goal. When an answered direction lists no edits, use its answer and check to identify necessary edits in your feature only.
- **Scoped Detail (`focused` / `micro`):** apply only planned edits in `ctx/scope.json`, in the exact 1-based inclusive line ranges (`start`..`end` from `scope.base_commit`) of files under `work/`. Preserve untouched `CR`/`LF` bytes. Out-of-range edits fail as `scope_violation`. Do not hunt for new issues or fill unrelated AC/Verify gaps. In `micro`, one edit is followed by one independent review with no fix loop.
- Report every given adjust directive in `adjustments` with a reason and `applied`, `not_needed` or `not_applied`.
