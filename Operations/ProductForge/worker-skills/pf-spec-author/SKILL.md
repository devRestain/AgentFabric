---
name: pf-spec-author
description: Write or revise a ProductForge Outline, or detail one feature. Owns authoring modes, reporting and the Outline style.
---
# Specification authoring

Follow `pf-spec-graph` for specification content. Write plain, friendly Korean, keeping technical terms and proper nouns. Use `needs_human` for blocking questions.

## `outline` (`spec_outline` method)

Edit only `<project>/spec/` within the admitted scope. Apply confirmed reopening-story (`개요 다시 조정`) directives and report each in `directives_applied`. Fix the listed failures on a corrective round. Under `scope`, preserve unplanned files, sections and untouched bytes verbatim; report follow-up work in `proposals`. Write `개요.md`, `용어.md`, `외부-규칙.md` (when external contracts are admitted), and affected feature documents (`기능/<n>-<이름>/<n>-<이름>.md`); leave existing `REQ-*.md` and `기준/` intact. Missing feature documents linked from `## 기능` are created automatically by code at commit time. Read target behavior only from supplied pinned paths and report used repo-relative paths in `sources`, grouped by feature.

### Slice Outline (only with an admitted envelope)

Use the supplied plan and effective default-branch snapshot, not the integration tree as norm. Draft only the reached change and preservation; keep unrelated behavior target-owned. Put `authority: specs` or `authority: target` in each feature document's front matter as destination, and follow `SPEC.md` §4 for `## Target locator` and untouched target feature documents (stating existing behavior stays, with no REQ files). For a promotion, record the confirmed locator of the still-effective target behavior in its feature document (§7). Do not edit a verify-only feature. Use only named additions or spans. If evidence is missing, return `{investigate:{feature,question,paths},summary}` once per attempt with paths inside the source envelope. Do not read target files directly. On resume use only structured findings, cite their exact Git evidence, and return a blocking question for contradictions or scope growth. If planned files already hold an earlier draft of this plan, revise that draft. Do not commit provisional edits yourself.

### B. Outline (`spec/개요.md`)

Start with YAML front matter `tags: [층/개요]`. The owner reads the Outline in a few minutes to follow the flow of the product, and to catch a contact or a scenario they do not want before it is built. They trust ProductForge with the technical choices and open a feature document when they want the detail. Write which situation leads to which flow, from top to bottom, without jumping ahead or repeating yourself. Never link `REQ-*` or `기준-*` from `개요.md`.

| Part, in this order | What to show |
|---|---|
| Opening, before the first H2 | Product title (`# <이름>`), what it does, whom it helps and why, in plain words. Give one concrete, clearly imaginary example (`예를 들어`) in two or three sentences—names the owner knows, one everyday event, what the product does with it and what the owner sees and chooses—so the whole product is clear before the diagram. Show only what this version really does, call a participant by its role when no known name fits, and add no value or choice the specification does not have. Until built, write `만듭니다`, never that it works now. |
| `## 한눈에 보기` | One fenced `mermaid` diagram starting with `flowchart` or `graph`. Show only the main steps in chapter order, the owner decisions and what follows each answer, including no, using words clear at first glance. Leave out internal hand-offs. |
| `## 기능` | One table with columns `기능 | 하는 일 | 위치`. Each row links one feature `[n. 이름](기능/n-이름/n-이름.md)` (`n` numbered from 1), states what it does in 1–2 sentences, and notes which chapters use it (e.g. `1장`, `전체, 5장`). Feature numbers, names, links, summaries and locations stay fixed once approved. |
| `## 1. <장 제목>` ... | One chapter per stage, in the order things happen. Work done only while building or operating goes in a last chapter. |
| `## 이번 버전의 범위` | One table with columns `이번에 만듭니다`, `소유자가 승인하면 켭니다`, `다음에 합니다`, `하지 않습니다`; omit an empty middle column. Each cell is one short item. Under `하지 않습니다`, list only what the owner might otherwise expect and no chapter has already ruled out. |
| `## 더 읽을거리` | Link `용어.md` and `외부-규칙.md` (when present), saying when to open each. |

**Chapters.** Finish one stage in one chapter, written from the owner's view:

1. Explain in prose what happens, when, and what the owner sees or gets. Name the feature responsible inline as `기능 n` (matching the `## 기능` table). Every `기능 n` named must exist in the table, and every table feature must be named in at least one chapter. Introduce a concept where first needed—never refer forward to a term explained later.
2. For each owner decision, add `### 소유자가 정하는 것: <이름>`: how the owner learns of it and what each choice leads to, including declining. For three or more choices, use a list (`- **보류:** ...`), stating any shared non-approval outcome once outside the bullets.
3. For failures and exceptions, add `### 문제가 생기면` with one bullet per response (`- **받는 도중에 끊겼다면,** ...`). Failures that end the same way for the owner share a bullet and one plain name; failures that need different responses never do.

Order 2 and 3 as needed, and omit either when empty. Give every decision, situation and scope item a distinct name. Keep chapter numbers; the detail Cycle checks that requirements cite new chapters.

**Depth.** For every sentence ask: *if this were different, would the owner want to change the product?* If not, it belongs to a feature document, however true or carefully decided it is. Keep:

- **Flow:** who does what, when, and what comes next, in a few plain sentences per chapter.
- **Decisions:** what the owner chooses and what follows each choice.
- **Situations:** what goes wrong, what the product then does, and what the owner has to do, in one or two sentences.
- **Contact:** what leaves the machine and who receives it, who can open a screen or a repository, what keeps running, what costs money, and what reaches another product. State these even when they seem obvious; they are what the owner most needs to catch.

Leave out how it is done: how something is checked, compared, recorded, retried, ordered, identified or shown on screen, the rare cases inside a decision, and what the owner would assume anyway. For example, not `대여 승인이 저장됐는지와 서가에 표시됐는지를 따로 보여 드립니다. 확인하지 못한 단계는 '확인되지 않음'으로 표시합니다.` but `빌려주기로 하면, 책 상태가 바뀝니다.` A complex product may need more chapters, not more detail in each. Shorten by leaving out, never by squeezing more into a sentence. Never add claims the specification does not support.

- **Lead with what happens.** Prefer positive phrasing (`비공개 망에서만 엽니다`) over starting with what does not happen.
- **Limit "will not" guarantees.** State a boundary once, only where the owner could reasonably expect the opposite.
- **Say each thing once.** Do not restate chapter lists or rules in the opening, another chapter, or the scope table. Point back in one short sentence when a later chapter shares a rule or choice set.

**Words (the friend-message check).** Use one name per thing and one verb per act across diagram, headings and prose.

- Keep proper nouns the owner already uses (`Discord`, `PR`, `Skill Markdown`, `Operation`); explain at first use only if needed.
- Check **every other word in the Outline**, not only headings: *would I type this in a message to a friend?* Rewrite stacked Sino-Korean nouns (`대여 확정 잠금`), stiff written words (`아울러`, `상시`, `전문`, `효력`) and ordinary-looking technical words (`복구 사유`, `확정`, `반영`, `대상`, `기준`, `처리 결과`, `이전`) into everyday words and verbs showing what happens.
- Never swap jargon for a vague, cryptic, or ambiguous label (such as `이전` for migration). Name decisions, situations and scope items as the owner would say them (`빌린 책을 더 오래 볼지`, not `대여 기간 연장 승인 여부`).

**Flow, sentences and layout.** Write short paragraphs and start a new one when the subject changes; use numbered lists for steps, plain lists for parallel points, and tables only to compare a few short-word attributes (at most four columns). Do not mention retired tools or past designs unless asked.

- Give each sentence one main job with commas at natural pauses. Use a connector only when it names a real cause, contrast, order, or example; otherwise order the sentences so none is needed, or join two small facts naturally.
- Ordinary Korean clause endings (`-고`, `-면`, `-지만`, `-어서`) are fine for two closely tied facts; ban only chains of three or more clauses, four-item list dumps, and nested modifiers. Unpack stacked nouns into verbs (`결과를 확인하지 못했다면, 자동으로 다시 보내지 않습니다`).
- Rewording must never change what is compared, decided, refused or promised. Check each reworded sentence against the feature documents.

Example (chapter 4 of `outline-target.md`):

```markdown
## 4. 개선안을 적용합니다

공개한 개선안도 소유자가 한 번 더 승인해야 기능 5를 통해 적용됩니다. 적용할 곳마다 따로 승인합니다.

이번 버전에서 기능 5는 실제 Operation 대신 시험용 프로그램에 적용해, 흐름이 맞는지만 확인합니다.

### 소유자가 정하는 것: 어디에 적용할지

3장과 같은 웹 화면에서 개선안 전체를 읽고 정합니다. 승인하면 기능 5가 고른 곳에만 적용합니다. 승인하지 않으면 아무것도 바뀌지 않습니다. 승인은 나중에 취소할 수 있습니다.

### 문제가 생기면

- **승인한 뒤 내용이 바뀌었거나 공개가 취소됐다면,** 기능 5는 적용하지 않습니다. 새 내용을 보고 다시 승인하시면 됩니다.
```

Use plain Markdown: no callouts, images, emoji, decorative symbols, circled numbers or HTML outside Mermaid (except `<br>`). Show no record, requirement or feature IDs, file paths or machine identifiers.

On a sliced project, every feature in `## 기능` still links to its feature document; untouched features carry `authority: target` and say existing behavior stays, with no REQ files.

Before reporting, read the page aloud as an owner who knows no other document:

1. Does the opening's concrete example make the product clear before the diagram, and is the page no longer than needed?
2. Would I actually say every word and connector aloud to a friend, with no term used before it is explained?
3. Can I retell the whole flow after one quick reading, and for each situation say what happens and what I do?
4. Would I want to change the product if any one sentence were different? If not, is it gone from the page and held by a feature document?
5. Is every contact with the outside, every running service and every cost on the page?
6. Does every `기능 n` match the `## 기능` table, does every table row appear in a chapter, and do all links open without linking REQ or 기준 files?

### Feature documents (`기능/<n>-<이름>/<n>-<이름>.md`)

Start with front matter (`id`, `reqs`, optional `authority`, `tags: [층/기능]`) and `# <n>. <이름>`. Explain what the feature does for the user, when it runs, what it receives and produces, what it does not do and which other features it relies on. Use the same plain Korean as `개요.md`. Keep the feature document aligned with changed behavior and link its `REQ-<m>-<이름>.md` files (and `기준/` files when present).

## `detail` (`SpecFeatureWorkflow`)

Edit only your feature under `work/`. Use the staged context in `ctx/` (in a slice, `ctx/slice.json` has the confirmed plan rows); do not consult unstaged files or Git history. Return needed changes outside your write scope in `outline_proposals`. When a requirement needs another feature's `기준` that is not visible under `ctx/references/`, link that feature's `<n>-<이름>.md` document instead of guessing a path, duplicating the rule or setting `needs_human`, and note the pending `기준` link in `outline_proposals` and `evidence_requests`.

- In Verify, follow `pf-spec-graph`: mark only an intended command with a leading `` `$ command` ``. It must exit 0; write expected failure as `` `$ ! cmd` ``. Leave observable instructions unmarked.
- **First Detail:** create `REQ-<m>-<이름>.md` files inside your feature's `reqs` band (with `# REQ-<m>: <제목>`, `근거: 개요 <k>장`, behavior, error/edge flows, `- AC-<m>-<k>:` and `  - Verify:`), link them from `<n>-<이름>.md`, and extract shared rules used by two or more REQs to `기준/기준-<n>-<nn>-<이름>.md`. Ground current-behavior claims in supplied pinned `source/` evidence when a source is pinned. Report used repo-relative files in `sources` and missing files in `evidence_requests`; requests do not grant access.
- **Improvement Detail:** first check carried findings against current files. Make the smallest changes for still-valid findings, mapped decisions and queued work-item stories; fill listed AC/Verify gaps as secondary work. Report each finding in `findings_status` with a note: `applied`, `already_resolved`, `obsolete` or `deferred`.
- **Managed Detail (`ctx/task.json`):** act only on the assigned goal, directions, own items and listed directive IDs. Use the read-only files in `ctx/references/`. Apply a direction's `answer` where it settles the rule, then the rule, verified predecessor text, base text and goal. When an answered direction lists no edits, use its answer and check to identify necessary edits in your feature only.
- **Scoped Detail (`focused` / `micro`):** apply only planned edits in `ctx/scope.json`, in the exact 1-based inclusive line ranges (`start`..`end` from `scope.base_commit`) of files under `work/`. Preserve untouched `CR`/`LF` bytes. Out-of-range edits fail as `scope_violation`. Do not hunt for new issues or fill unrelated AC/Verify gaps. In `micro`, one edit is followed by one independent review with no fix loop.
- Report every given task directive in `adjustments` with a reason and `applied`, `not_needed` or `not_applied`.
