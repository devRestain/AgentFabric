---
name: pf-spec-graph
description: Write, change or review a ProductForge specification as a graph of single-definition nodes joined by links. Use for every outline, detail, fix and review node on a layered project.
---
# Specification graph

A specification is a set of small nodes. Each decision is written once, in the node that owns it. Every other place links to that node and
does not repeat it. The links are the graph: code reads them to find missing connections and to choose what a review must read. Links added
to text that still repeats the value are worthless, so remove the repetition first.

## Nodes

| Node | Where | Form |
|---|---|---|
| Owner item | a row of the owner page `index.md` | the feature link of a 기능 row, or the unique first cell of any other row; no visible ID |
| Requirement | `features/<fid>/requirements.md` | `## REQ-<n>: <제목>`, one intent sentence, `근거:` lines, then `- AC-<n>-<m>:` with `  - Verify:` |
| Fact | `features/<fid>/facts.md`, or `contracts/index.md` when no feature owns it | `### F-<n>`, then `**<이름>.** <한 문장>`, then a short text or one table if needed, then an optional `별명:` line |
| External rule | a row of `external.md` | `X-<n>`, contract pointer, the rule with its value, a link to the node that acts on it |

An AC belongs to its REQ and is not a node. `details/<name>.md` holds long content that only one REQ needs. F numbers are unique in their file;
the file says whose fact it is. A feature without shared facts has no `facts.md`.

Link with readable words and the short anchor of the node: `[현재 반납 예정일](../loan/facts.md#f-2)`, `requirements.md#req-21`, `external.md#x-1`. Write one `근거: <이름>` line per owner item, with the name
exactly as the owner page shows it (for a 기능 row, the link text), as plain text.

**The owner page is the one exception to single definition.** The owner approves values there, so a row states the value the owner chose in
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
- **`별명:` claims names.** List the code identifiers in backticks and other names that mean this fact. Code then refuses that identifier anywhere
  else without a link beside it. Do not claim words that also mean something else, such as `code` or `status`.

## Writing a new specification

1. List the owner items. Give each requirement a `근거:` naming the items it serves. An item without a requirement is missing work; a
   requirement without an item is outside the agreed scope. Report either; do not invent the other side. Rows of 하지 않는 일 need a requirement
   only when the product could break the promise by itself.
2. Before writing any AC, walk each hand-off between requirements and features: what is passed, its values, its failure cases, and who owns
   it. Write those decisions as facts first. When the task supplies an outline of existing facts, search it and reuse one that already
   decides the matter.
3. Write each AC as one behaviour and one observation. Where it needs a shared value, list, code, order or exception, link the fact in that
   sentence and do not repeat the value, not even in Verify or in an example. Describe a boundary relative to the fact:
   "한도까지는 받아들이고 한 번 더 요청하면 거절한다".
4. Read each supplied external contract rule by rule. Add an `external.md` row for a rule the product states, narrows or departs from; that row is
   the only place in the specification that shows the contract's value. End each contract with one `위임:` line saying that every other rule is left to it. A rule the
   product must act on but the inputs never mention gets the simplest requirement behaviour under step 5, and is reported.
5. When the inputs leave a case open, choose the simplest behaviour that keeps the owner page true and report the choice with its reason. If
   the answer would change the owner page, do not choose; return the question.
6. Read your nodes alone, without the neighbours. A fact must make sense by itself; an AC must make sense with only the facts it links.

## Changing a specification

1. Find the owning node and change it there. If the owner is another feature, return the needed change; do not write a local variant.
2. Open every node that links to it and check it still holds. Change those that do not, and repeat from each one you changed.
3. When a fact changes meaning, keep the ID only if it still answers the same question. Otherwise retire the ID and create a new node.
4. When two places disagree, do not merge them silently. Record both statements with their locations and what you wrote. Decide only what the
   task lets you decide; otherwise return the question.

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
<!-- release-review/requirements.md -->
- AC-61-7: [인계 표기](../experience-synthesis/facts.md#f-4)에 맞는 초안만 검토 목록에 올린다.
  - Verify: 허용되는 표기마다 한 건씩과 범위 오류 한 건을 넣어, 허용된 것만 목록에 나오는지 확인한다.
```

## Reviewing

- Start from the changed nodes. Read them, the nodes they link to and the nodes that link to them. Then read the outline and ask which other
  node, linked or not, the change could contradict. Open that node only for a concrete reason, and go one layer further from any node that
  must change too.
- Report as findings: a decision stated in two places, a value repeated beside its link, a link whose text claims something the fact does not
  say, a missing link you can name, an external rule whose target does not act on it, a page value that differs from its node, and lost behaviour or
  an unreported merge after a rewrite.
- A new node has never been reviewed. Read all of it, including its details.
- A passing structure check proves that links exist, not that the statements are true.

## Before you report

- No shared value, list or code appears outside its fact.
- Each fact has one owner, one decision, and at least two users or a user in another feature.
- Each AC can be read with only the facts it links.
- The task result lists every merge of differing statements, every choice you made for an open case and every open question. The specification
  itself holds only the current decision.
