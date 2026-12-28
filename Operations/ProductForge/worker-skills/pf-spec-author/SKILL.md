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

Let the owner judge the product and its decisions without opening another file. Write it to be read once from top to bottom: each chapter follows from the previous one, and the reader never has to look elsewhere to finish a topic.

| Part, in this order | What to show |
|---|---|
| Opening, before the first H2 | Product title, what it does, whom it helps and why. Name the owner's decisions and say how far this version goes. Until it is built, write what this version will do (`만듭니다`), never that it works now. |
| `## 한눈에 보기` | One fenced `mermaid` diagram starting with `flowchart` or `graph`. Show only the main steps in chapter order, the owner decisions and what follows each answer, including no. Leave out hand-offs between internal parts. |
| `## 1. <장 제목>` ... | One chapter for each stage of the product's work, in the order things happen. Work done only while building or operating goes in a last chapter. |
| `## 이번 버전의 범위` | One table with the columns `이번에 만듭니다`, `소유자가 승인하면 켭니다`, `다음에 합니다`, `하지 않습니다`; omit an empty middle column. Each cell is one short item, and rows need not match across. Under `하지 않습니다`, list only what the owner might otherwise expect and no chapter has already ruled out. |
| `## 다른 곳에서 만나는 이름` (optional) | A two-column table from a name used on this page to the name the reader meets in other documents, screens or messages. |
| `## 더 읽을거리` | Link the map, choices, ontology, shared rules and any external rules or background, saying when to open each. |

**Chapters.** Finish one stage in one chapter:

1. Explain in prose what normally happens, when, and what comes out. Explain a place or a concept where the reader first needs it, not in a section of its own.
2. End the explanation with `자세한 내용: [<기능 이름>](features/<fid>/index.md), ...`, separating names with commas. Each mapped feature is linked in one such line, in the chapter that explains it. A name without a link means `기존 방식 유지`.
3. For each owner decision, add `### 소유자가 정하는 것: <이름>`: what the owner sees, every choice including declining, and what changes and does not change. Give three or more choices as a list, one line each: `- **보류:** 나중에 다시 봅니다.`
4. For failures and exceptions, add `### 문제가 생기면` with one list item each, starting with its name in bold: `- **받는 도중에 끊겼다면,** 다음 실행에서 남은 것부터 받습니다.`

Order 3 and 4 as the reader needs them, and omit them when there is nothing to say. Give every feature, decision, situation and scope item on the page a distinct name.

**Depth.** The page is for deciding, not for building, and it is not a summary of the requirements. `근거:` links already cover them, so a requirement needs no sentence here. Every sentence must answer one of the owner's questions:

- What will I get, and when does it happen?
- What do I have to decide, and what follows each answer?
- What will I notice when something goes wrong, and do I have to act?
- What might I wrongly expect it to do?

Everything else belongs to the linked feature, even when it is true and important: how a rule is enforced (signatures, keys, locks, formats, versions, identity checks), which internal part does the work, who stores what, and guarantees about internal states the owner never sees.

For example, instead of

> 알림은 Host의 기존 전송 경로로 보내며 봇 토큰은 Host만 관리합니다. 새 봇이나 상시 서버, 별도 예약 작업은 추가하지 않습니다. 기다리는 책이 없으면 보내지 않습니다. 제목, 본문, 대여자 정보는 넣지 않고 건수와 링크만 담습니다.

write

> 기다리는 책이 있으면 아침에 한 번 알려 드립니다. 메시지에는 건수와 링크만 있습니다.

Two to four short paragraphs usually explain a chapter, and one to three sentences a situation. After drafting, go through the page once only to delete: remove each sentence that answers none of the four questions. Do this before polishing sentences.

**Say each thing once.** State a fact in the chapter where it matters and do not restate it in the opening, another chapter or the scope table. If a later chapter shares a rule, say in one sentence that the same applies. When two decisions offer the same choices, list them once. The scope table names things; it does not explain them.

**Names.** Use one name for one thing throughout, in the diagram, headings and text alike.

- Keep proper nouns: products, tools, formats and project terms the owner already uses, such as `Discord`, `PR`, `Skill Markdown` or `Operation`. Do not invent a Korean name for them; add a few words of explanation at first use only if needed.
- Replace technical compounds, where nouns are stacked into a label (`대여 확정 잠금`, `연체 판정 유예 기간`, `검증용 단말`). Ask what it is or does for the owner and say that: `빌린 기록`, `늦어도 봐주는 기간`, `시험용 기기`. Often a sentence with a verb is better than any noun: `대여 승인 철회` becomes `빌려주기로 한 것을 취소합니다`.
- Replace ordinary-looking words used in a technical sense too, because the reader takes them literally: `소비자` for a program that receives something, `후보` for a record waiting for a check, `승격` for widening who gets it, `서명` for proving who sent it. Say what actually happens.
- Use one verb for one act. If the page says `적용합니다`, it does not also say `채택합니다` for the same thing.
- A replacement must be understood without its explanation. Swapping one label for another (`다이제스트` to `내용 지문`), or adding or dropping a word (`허브` to `허브 브랜치`), does not help.
- Name decisions, situations and scope items as the owner would say them: `빌린 책을 더 오래 볼지`, not `대여 기간 연장 승인 여부`.
- After drafting, list every noun in the diagram, headings, bold names and scope table. Mark each as a proper noun, an everyday word or a technical label, and rewrite every technical label throughout the page. Feature names in `자세한 내용:` keep the names in the map.

In `다른 곳에서 만나는 이름`, list the replaced compounds the owner will meet under their formal name elsewhere. Leave out proper nouns kept as they are.

**Current sources only.** Do not mention retired tools or past designs, even to exclude them, unless the owner asks.

**Paragraphs, lists and tables.** Explain in short paragraphs. Use a numbered list for steps and a plain list for parallel points. Use a table only when the reader compares the same few attributes across several entries and every cell is a few words. If a cell needs a sentence, write paragraphs instead. A table has at most four columns.

**Sentences.** There is no limit on sentences or length.

- Give each sentence one job. Put the condition, what happens and the result in separate sentences when one sentence would carry them all.
- Do not compress. Unpack stacked Sino-Korean nouns into verbs and particles: not `미확인 결과 자동 재제출 금지`, but `결과를 확인하지 못했다면, 자동으로 다시 제출하지 않습니다.`
- Put a comma where the reader should pause, and do not chain clauses with `-고` or `-며`.
- Leave detailed conditions to the linked requirement. Rewording must not change what is compared, decided or refused.

For example:

```markdown
## 2. 책을 돌려받습니다

반납 예정일 전날 아침에 알림을 보냅니다. 알림은 하루에 한 번만 갑니다.

자세한 내용: [반납 알림](features/notice/index.md)

### 소유자가 정하는 것: 대여를 막을지

일주일이 지나도 돌아오지 않은 책을 보여 드립니다. 막기로 하면 새 대여만 멈춥니다. 막지 않으면 알림만 계속 보냅니다.

### 문제가 생기면

- **알림을 보내지 못했다면,** 다음 날 아침에 다시 보냅니다.
```

Use everyday words. Use plain Markdown: no callouts, images, emoji, decorative symbols, circled numbers or HTML outside Mermaid, except `<br>`. Show no record, requirement or feature IDs, file paths or other machine identifiers.

On the first slice, use the supplied target documents to cover the whole product on the
page. Keep untouched features unlinked with their existing behavior; do not make map rows
or stubs for them, and say once before the first chapter that a name without a link keeps its
existing behavior, not in each item. For a link-only revision, keep all other page text verbatim
and wrap the confirmed item name in its feature overview link.

Before reporting, check the page as the owner:

1. Can I see what this version will let me do, and what does not exist yet?
2. When I must decide something, does the page say where and how I will learn about it, and what happens if I say no?
3. Does it say what changes and what does not change when I approve?
4. Would someone who has read no other document understand every name, including those in the diagram and headings?
5. Does every sentence answer one of the four questions under Depth?
6. Can I read from top to bottom without going back, and is nothing told twice?
7. On a revision: does every decision, limit and promise the owner approved keep its meaning? Detail may leave the page when a linked node holds it.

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
