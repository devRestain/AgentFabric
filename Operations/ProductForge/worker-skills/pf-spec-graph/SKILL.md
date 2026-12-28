---
name: pf-spec-graph
description: Write, change or review a ProductForge specification as a graph of single-definition nodes joined by links. Use for every specification writer, fixer and reviewer.
---
# Specification graph

A specification is a set of small nodes. Each decision is written once, in the node that owns it. Every other place links to that node and
does not repeat it. The links are the graph: code reads them to find missing connections and to choose what a review must read. Links added
to text that still repeats the value are worthless, so remove the repetition first.

## Nodes

| Node | Where | Form |
|---|---|---|
| Owner item | features, decisions, situations and scope cells on `index.md`, in the forms `pf-spec-author` defines | `page:<key>`; no visible ID. A feature's key is its linked feature ID or unlinked name; other items use the name without markup, and a situation also drops a closing comma, period or colon. A feature also depends on the text of its chapter. Names must be nonempty and unambiguous. |
| Requirement | `features/<fid>/requirements.md` | `## REQ-<n>: <제목>` within its band, one intent sentence, `근거:` lines, then `- AC-<n>-<m>: <기준>` with `  - Verify: <검증 방법>` |
| Fact | `features/<fid>/facts.md`, or `contracts/index.md` when no feature owns it | `### F-<n>`, then `**<이름>.** <한 문장>`, optional short prose or one table, optional `별명:` line |
| External rule | a row of `external.md` | `X-<n>` in the first cell, pinned `contract-id/pointer` in the second, then the rule and a link to the node that acts on it |
| Section | remaining Markdown under `spec/` | `path#heading` for each other `##` section; the opening text is also a node |
| Decision | accepted ADR | `ADR-<n>`; cite it in plain text |

An AC belongs to its REQ and is not a node. Keep REQ/AC IDs stable; do not reuse retired IDs. `details/<name>.md` holds long content needed by one REQ. F numbers are unique only in their file; IDs are `<fid>/F-<n>` or `shared/F-<n>`. A feature with no facts needs no `facts.md`.

Use relative links with readable text and short ID anchors: `[현재 반납 예정일](../loan/facts.md#f-2)`, `requirements.md#req-21`, `../../external.md#x-1` (from a feature directory). Write one plain `근거: <이름>` line per owner item, using the exact displayed name as in the table above.

**The owner page is the one exception to single definition.** The owner approves values there, so an item states the value the owner chose in
plain words and links the node that owns it. The two must agree; changing such a value changes the page and needs the owner. Never put a
number on the page that the owner did not choose.

## What becomes a fact

Make a fact when two or more requirements, or another feature, depend on the same decision: a field and its allowed values, a state, a code,
a limit, a period, an order, who may act, or what happens to an item in a given situation.

- **One fact is one decision that can change alone.** If half of it could change without the other half, split it.
- **Name the decision, not the topic.** `거절 영수증의 내용` is a fact; `영수증 관련 규칙` is a folder.
- **Keep it short:** about 400 characters or one small table. A longer one is usually several facts.
- **The owner is the feature that would have to change its behaviour** if the decision changed. A consumer never owns it.
- **Users are requirements that link to the fact.** Links from other facts, `external.md` or the owner page do not count. A hand-off between two
  features always counts as two users, even when only one requirement reads it.
- **Used by one requirement only:** leave it in that requirement or its `details/`, also when the owner page shows the value.
- **Avoid hubs.** A general principle that every feature would link to belongs once in `contracts/index.md`; link it only where a requirement tests
  it. Every change to a hub sends all its users back to review.
- **`별명:` claims names.** List comma-separated aliases, with code identifiers in backticks. Names and aliases belong to one fact only. Elsewhere a backticked alias needs the link to its fact in the same list item, table row or paragraph. If REQs or details of two features use the same backticked identifier, give it an owning fact unless it is a JSON literal, feature ID or pinned external name. Drop the backticks instead of claiming an ordinary word or tool name, such as `status` or `pytest`.

## Writing a new specification

1. Ground every REQ in the owner items it serves. Cover every linked feature with a REQ in its feature. Without slices, also cover every decision and situation item. Other uncovered items are for review, not automatic failures. Report missing authority or coverage instead of inventing it.
2. Before writing any AC, walk each hand-off between requirements and features: what is passed, its values, its failure cases, and who owns
   it. Write those decisions as facts first. When the task supplies an outline of existing facts, search it and reuse one that already
   decides the matter. When the task says who defines a name, follow it. Otherwise define a shared name in your own `facts.md` unless an
   earlier feature or a shared file already defines it, and report the choice in your result. Unclear ownership of a name is not an Outline proposal; code reports duplicate definitions.
3. Write each AC as one behaviour and one observation. Where it needs a shared value, list, code, order or exception, link the fact in that
   sentence and do not repeat the value, even in Verify or in an example. Give a command-checkable or observable Verify with an expected result. Only a leading code span starting with `$ ` runs, e.g. ``Verify: `$ python3 -m unittest tests.test_x` passes.`` The command after `$ ` must exit 0. Express expected failure inside it (`` `$ ! cmd` ``); chain checks with `&&` so a failure cannot be masked, and avoid pipes, which hide it, or start with `set -o pipefail;`. All other spans are prose. Describe boundaries relative to the fact: "한도까지는 받아들이고 한 번 더 요청하면 거절한다".
4. Read each supplied external contract rule by rule. Add an `external.md` row for a rule the product states, narrows or departs from; that row is
   the only place the specification defines that rule. The node includes the row and the text resolved at the pinned commit. Write one `위임:` line per contract for all other rules. If an unstated case needs product behavior, handle it under step 5.
5. When the inputs leave a case open, choose the simplest behaviour that keeps the owner page true and report the choice with its reason. If
   the answer would change the owner page, do not choose; return the question.
6. Read your nodes alone, without the neighbours. A fact must make sense by itself; an AC must make sense with only the facts it links.

## Changing a specification

1. Find the owning node and change it there. A feature writer defines facts only in their own `facts.md`, uses the staged outline and linked nodes as read-only context and returns changes elsewhere in `outline_proposals`. Do not write local variants.
2. Check the staged users still hold. Fix any within scope and repeat from each node you change; report affected users outside scope.
3. When a fact changes meaning, keep the ID only if it still answers the same question. Otherwise retire the ID and create a new node.
4. When two places disagree, do not merge them silently. Record both statements with their locations and what you wrote. Decide only what the
   task lets you decide; otherwise return the question.

### Shared repair in a Cycle

Use only the listed directions and structural errors as your task. Read the project `spec/`,
`brief.md`, accepted decisions and supplied external references as needed; do not use other projects
or Git history. Read the approved page and relevant decisions before changing a shared rule.
Edit only `editable_files`. Do not edit the owner page, feature list or any feature file, and do not
stage or commit. Keep every existing REQ in its band; only change bands for features named by that
map direction. Work on the owning node, keep its citations accurate, and leave feature edits to their
writers. If you cannot make a listed repair, leave that text unchanged and explain the obstacle in
one short Korean summary. On a corrective turn, fix the reported errors, including undoing any
of your own edits outside `editable_files`.

## Example

Repeated decision (wrong): both features state the value, and they already differ.

```markdown
<!-- experience-synthesis -->
- AC-42-3: 전체 대상이면 `affected_operations`를 생략하거나 빈 배열로 둔다.
<!-- release-review -->
- AC-61-7: 전체 대상 초안은 `affected_operations`가 생략되거나 `null`일 때만 받는다.
```

Single definition (right): one node decides, both requirements link to it.

```markdown
<!-- experience-synthesis/facts.md -->
### F-4
**전체 대상의 인계 표기.** 전체 대상이면 `affected_operations`를 생략하거나 빈 배열로 둔다. 다른 값은 범위 오류다.
별명: `affected_operations`

<!-- experience-synthesis/requirements.md -->
- AC-42-3: 전체 대상 개선안을 [인계 표기](facts.md#f-4)대로 넘긴다.
  - Verify: 전체 대상 개선안을 한 건 만들어 다음 단계에 전달된 표기가 규칙을 따르는지 확인한다.
<!-- release-review/requirements.md -->
- AC-61-7: [인계 표기](../experience-synthesis/facts.md#f-4)에 맞는 초안만 검토 목록에 올린다.
  - Verify: 허용되는 표기마다 한 건씩과 범위 오류 한 건을 넣어, 허용된 것만 목록에 나오는지 확인한다.
```

## Reviewing

- In a change review, start with the changed and deleted nodes, then their incoming and outgoing neighbours before and after the change. Use the outline to spot possible conflicts with unlinked nodes. Open one when you can name a concern, and check the neighbours of any node that also needs a change.
- Report as findings: a decision stated in two places, a value repeated beside its link, a link whose text claims something the fact does not
  say, a missing link you can name, an external rule whose target does not act on it, a page value that differs from its node, and lost behaviour or
  an unreported merge after a rewrite.
- A new node has never been reviewed. Read all of it, including its details.
- A passing structure check proves that links exist, not that the statements are true.

## Before you report

- Shared values, lists and codes are defined only in their owning nodes; any owner-page value agrees with its link.
- Each fact has one owner, one decision, and at least two users or a user in another feature.
- Each AC can be read with only the facts it links.
- The task result lists every merge of differing statements, every choice you made for an open case and every open question. The specification
  itself holds only the current decision.
