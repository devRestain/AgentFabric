---
name: pf-spec-graph
description: Write, change or review a ProductForge specification as a graph of single-definition nodes joined by links. Use for every specification writer, fixer and reviewer.
---
# Specification graph

A specification is a four-level graph where **one file is one node** (except external rules, which stay rows of one table in `외부-규칙.md`). Each decision is written once in the node that owns it; every other place links to that node without repeating it. Code reads the links to catch missing connections and choose what each turn reads. Links added to text that still repeats the value are worthless—remove the repetition first.

## Four-level layout and nodes

Every file under `<project>/spec/` uses NFC Hangul, ASCII letters, digits and hyphens, starts with YAML front matter carrying its layer tag, and opens its body with `# <제목>`.

| Level / Node | Path | Front matter & form |
|---|---|---|
| Outline (`개요.md`) | `개요.md` | `tags: [구조/계약]`. `## 기능` table (`기능 | 하는 일 | 위치`) and numbered chapters (`## 1. …`) naming features `기능 n`. Never links `REQ-*` or `기준-*`. |
| Feature | `기능/<n>-<이름>/<n>-<이름>.md` | `id: <kebab-case>`, `reqs: REQ-<lo>..REQ-<hi>`, optional `authority: specs|target`, `tags: [구조/기능]`. Links its `REQ-*` files. |
| Requirement | `기능/<n>-<이름>/REQ-<m>-<이름>.md` | `tags: [구조/요구사항]`. `# REQ-<m>: <제목>` inside its feature's `reqs` band, one intent sentence, `근거: 개요 <k>장` (and optional `결정-<nnn>`), `- AC-<m>-<k>: <기준>`, `  - Verify: <검증 방법>`, optional `## 세부`. |
| Rule (`기준`) | `기능/<n>-<이름>/기준/기준-<n>-<nn>-<이름>.md` | `tags: [구조/기준]`. `# 기준-<n>-<nn>: <제목>`, short rule statement or small table, optional `코드 이름:` line claiming backticked identifiers. |
| Terms | `용어.md` | `tags: [구조/계약]`. ≤ 5 KB, one table `쓰는 말 | 뜻 | 쓰지 않는 말 | 이어지는 말 | 코드` and `## 헷갈리기 쉬운 말`. |
| External rule | a row of `외부-규칙.md` | `tags: [구조/계약]`. Table row with `X-<n>`, pinned `contract-id/pointer`, rule summary and link to the acting node; one `위임: <contract-id>` line per contract for remaining rules. |
| Decision | valid `결정/결정-<nnn>-<제목>.md`, beside `spec/` and not inside it | `결정-<nnn>`; cite it in plain text (including on `근거:` lines). |

Keep the numbers, titles and file names of requirements and `기준` once written. Give a different meaning a new number; do not rename or renumber the old one.

The word check matches a `쓰지 않는 말` only at the start of an 어절, with nothing or a particle after it. It skips code, fenced text and quotations. Put words with multiple meanings in `## 헷갈리기 쉬운 말`, not in the forbidden column.

An AC belongs to its REQ and is not a separate node. Keep REQ, AC and 기준 IDs stable; do not reuse retired IDs. A single REQ file over **30 KB** is reported as a soft-limit note to split at the next Outline adjustment—never an automatic failure.

Use relative links with readable text: `[전체 대상 인계 표기](../3-경험-종합/기준/기준-3-04-전체-대상-인계-표기.md)`, `REQ-21-중단-복구.md`, `../../외부-규칙.md#x-1` (from a feature directory). Write `근거: 개요 <k>장` (or comma-separated `개요 <k>장, 결정-<nnn>`) in every REQ file.

**Temporary link.** When the `기준` you need belongs to another feature and its file is not staged in `ctx/`, link that feature's `<n>-<이름>.md` and say so in the result. Do not guess the path, copy the rule or ask the owner, and do not use `evidence_requests`, which only asks for target source files. A feature review accepts such a link. The integrated review asks for the exact link once the `기준` exists on the merged branch.

**The Outline is the one exception to single definition.** The owner approves values there, so `개요.md` states owner-chosen values in plain words while the owning node defines the exact contract. The two must agree; never put a number in `개요.md` that the owner did not choose.

## What becomes a `기준`

Create a `기준` file when **two or more REQs** (in the same feature or across features) depend on the same decision: a field and its allowed values, a state, a code, a limit, a period, an order, who may act, or what happens in a given situation.

- **One `기준` is one decision that can change alone.** If half of it could change without the other half, split it.
- **Name the decision, not the topic.** `거절 영수증의 내용` is a rule; `영수증 관련 규칙` is a folder.
- **Keep it short:** a few sentences or one small table.
- **The owner is the feature that would have to change its behaviour** if the decision changed. A consumer never owns it.
- **Users are REQ files that link to the `기준`.** Links from other `기준`, `외부-규칙.md`, or feature overviews do not count. A `기준` used by `< 2` REQs is reported as a note to fold back into its single REQ.
- **Used by one REQ only:** keep it inside that REQ (under `## 세부` if long).
- **Avoid hubs.** Put a rule where it is owned; link it only where a REQ relies on it.
- **`코드 이름:` claims code identifiers.** List comma-separated backticked code names. Every code name is unique across all `기준` `코드 이름:` lines and the `코드` column of `용어.md`. Elsewhere a backticked claimed code name needs a link to its `기준` in the same item, row or paragraph. If two features' REQs use the same backticked identifier, give it an owning `기준` unless it is a JSON literal, feature ID, or pinned external contract name. Drop the backticks instead of claiming an ordinary word or tool name (`status`, `pytest`).

## Writing a new specification

1. Ground every REQ in `근거: 개요 <k>장` (plus any valid `결정-<nnn>`). Every Outline chapter must be cited by at least one REQ. Report missing authority or coverage instead of inventing it.
2. Before writing any AC, walk each hand-off between requirements and features: what is passed, its values, its failure cases, and who owns it. Write shared rules as `기준` files first. Reuse existing `기준` from `ctx/outline.md`. When `defines` in `ctx/task.json` assigns a code name to your feature, define it via `코드 이름:` in a `기준` file under `work/기준/`.
3. Write each AC as one behaviour and one observation. Where it needs a shared value, list, code, order or exception, link the `기준` file in that sentence and do not repeat the value, even in Verify or an example. Give a command-checkable or observable Verify with an expected result. Only a leading code span starting with `$ ` runs, e.g. ``Verify: `$ python3 -m unittest tests.test_x` passes.`` The command after `$ ` must exit 0. Express expected failure inside it (`` `$ ! cmd` ``); chain checks with `&&` and avoid unguarded pipes (or start with `set -o pipefail;`). Describe boundaries relative to the `기준`: "한도까지는 받아들이고 한 번 더 요청하면 거절한다". When part of a Verify can only be shown with real accounts, services or devices, write everything the test environment can show first and start the rest with `**운영 승인 뒤 실제 환경:**`: BUILD judges the first part and leaves the second for the owner.
4. Read each supplied external contract rule by rule. Add an `외부-규칙.md` row for a rule the product states, narrows or departs from; write one `위임: <contract-id>` line per contract for all other rules.
5. When inputs leave a case open, choose the simplest behaviour that keeps `개요.md` true and report the choice with its reason. If the answer would change `개요.md`, return a question instead.
6. Read each node alone: a `기준` must make sense by itself; an AC must make sense with only the `기준` it links.

## Changing a specification

1. Find the owning node and change it there. A feature writer edits only its own `work/` directory (`<n>-<이름>.md`, `REQ-*.md`, `기준/기준-*.md`), reads `ctx/outline.md` and `ctx/nodes/` read-only, and returns changes elsewhere in `outline_proposals`. Do not write local variants.
2. Check staged users still hold. Fix any within scope and report affected users outside scope.
3. When a `기준` changes meaning, keep its ID only if it still answers the same question; otherwise retire the ID and create a new `기준`.
4. When two places disagree, do not merge them silently. Record both statements with their locations and what you wrote. Decide only what the task lets you decide; otherwise return a question.

### Shared repair in a Cycle

Use only the listed directions and structural errors as your task. Read the project `spec/`, supplied decision stories and supplied external references as needed; do not use other projects or Git history. Edit only `editable_files` (`spec/용어.md` and `spec/외부-규칙.md`). Do not edit `개요.md` or any feature file, and do not stage or commit. Leave feature edits to their writers. If you cannot make a listed repair, leave that text unchanged and explain the obstacle in one short Korean summary. On a corrective turn, fix the reported errors, including undoing any edits outside `editable_files`.

## Example

Repeated decision (wrong): both features state the value, and they already differ.

```markdown
<!-- REQ-42 -->
- AC-42-3: 전체 대상이면 `affected_operations`를 생략하거나 빈 배열로 둔다.
<!-- REQ-61 -->
- AC-61-7: 전체 대상 초안은 `affected_operations`가 생략되거나 `null`일 때만 받는다.
```

Single definition (right): one `기준` file decides, both REQs link to it.

```markdown
<!-- 기능/3-경험-종합/기준/기준-3-04-전체-대상-인계-표기.md -->
---
tags: [구조/기준]
---
# 기준-3-04: 전체 대상의 인계 표기

전체 대상이면 `affected_operations`를 생략하거나 빈 배열로 둔다. 다른 값은 범위 오류다.

코드 이름: `affected_operations`

<!-- 기능/3-경험-종합/REQ-42-개선안-인계.md -->
- AC-42-3: 전체 대상 개선안을 [전체 대상의 인계 표기](기준/기준-3-04-전체-대상-인계-표기.md)대로 넘긴다.
  - Verify: 전체 대상 개선안을 한 건 만들어 다음 단계에 전달된 표기가 기준을 따르는지 확인한다.

<!-- 기능/4-배포-검토/REQ-61-검토-목록.md -->
- AC-61-7: [전체 대상의 인계 표기](../3-경험-종합/기준/기준-3-04-전체-대상-인계-표기.md)에 맞는 초안만 검토 목록에 올린다.
  - Verify: 허용되는 표기마다 한 건씩과 범위 오류 한 건을 넣어, 허용된 것만 목록에 나오는지 확인한다.
```

## Reviewing

- Start with changed and deleted nodes, then their incoming and outgoing neighbours before and after the change. Use `outline.md` to spot conflicts with unlinked nodes; open one when you can name a concern.
- Report as findings: a decision stated in two places, a value repeated beside its link, a link whose text claims something the `기준` does not say, a missing link you can name, an external rule whose target does not act on it, an Outline value that differs from its node, and lost behaviour or an unreported merge after a rewrite.
- A new node has never been reviewed; read all of it. A passing structure check proves that links exist, not that the statements are true.

## Before you report

- Shared values, lists and code names are defined only in their owning `기준` (or `용어.md`); any Outline value agrees with its owning node.
- Each `기준` has one owner, one decision, and at least two REQ users.
- Each AC can be read with only the `기준` and external rules it links.
- The task result lists every merge of differing statements, every choice you made for an open case and every open question.
