# Operation coordination documents

The normative definitions are `contracts/catalog.json:architecture_contract.documentation.state_documents` and `project_state_v1`. These roles apply to one declared Operation scope; they do not install a parser, migrate owner history, or make Markdown an execution database.

## Minimum document model

| Kind | Requirement and authority |
|---|---|
| Operation-root `PROJECT_STATE.md` | Required; the one authored coordination truth for this Operation: current/next goals, coordination decisions, acceptance, evidence, blockers and handoff |
| Evidence artifacts | Optional logs, test results and observations referenced by state; not independent status authority |
| Status projection | Optional generated/read-only view with `source`, `source_revision`, `observed_at` and `availability`; never another ledger |
| Specification | Defines adopted behavior and invariants; state points to it instead of restating requirements |
| `AGENTS.md` | Instructions, ownership, boundaries and verification duties; not progress or a plan |
| README and Sites wiki | Human explanation; wiki presentation source stays in `Sites/<operation_id>/_source`, not a second state authority |
| Durable runtime State | Separate owner domain/execution records, decisions, receipts, effects, unresolved outcomes and exact pins |

Do not require PLAN, TASKS, STATUS, DECISIONS, VERIFICATION or HISTORY documents. Existing `/goal`, `/decision`, `/scope`, `/accept`, `/evidence`, `/blocker` and `/handoff` already cover coordination. Optional longer rationale or evidence may be linked, but it must not duplicate current status. Repository-level coordination references an Operation's state rather than becoming another authored ledger for that Operation. No child-directory state files are required.

## Existing project_state_v1 syntax

Use UTF-8 with LF, one directive per nonempty line, without prose or blank lines. The ordered header is `/state`, `/project`, `/status`, `/checkpoint`; `/handoff` occurs exactly once and is final. The body contains goals and supporting records without an additional grouping or sorting requirement. Presenting goals before their supporting records is readable but not a new parser restriction.

Fields are space-separated `key=value` pairs with unique keys and exactly the fields below. Values are unquoted scalars or double-quoted strings; quoted strings escape only `\"` and `\\`. Identifiers use letters/digits and `._-`, beginning with a letter/digit; goal IDs omit dots so `GOAL.A1` can identify an acceptance criterion. Actions and observations retain the existing base-form-verb word/path syntax declared in the catalog; do not introduce new wrapping or punctuation conventions.

| Directive | Required fields | Values and cardinality |
|---|---|---|
| `/state` | `version` | Exactly one; `1` |
| `/project` | `id` | Exactly one; declared coordination-scope identifier |
| `/status` | `value` | Exactly one; `planned`, `active`, `blocked`, `complete`, `unknown` |
| `/checkpoint` | `revision dirty updated` | Exactly one; nonempty revision or `UNKNOWN`; dirty `true`, `false`, `unknown`; RFC3339 timestamp with timezone |
| `/goal` | `phase id state action` | Exactly one `current`, at most one `next`, optional bounded `history`; unique IDs; states `planned`, `active`, `blocked`, `complete`, `deferred`, `cancelled` |
| `/accept` | `id state action evidence` | Zero or more unique IDs prefixed by an existing goal ID and dot; evidence is one existing evidence ID or `none` |
| `/evidence` | `id class result source observed` | Zero or more unique IDs; bounded observation and a source reference |
| `/blocker` | `id state action source` | Zero or more; `open`, `resolved` |
| `/decision` | `id state action source` | Zero or more; `accepted`, `rejected`, `pending`; coordination choices, not runtime decision records |
| `/scope` | `id state action` | Zero or more; `in`, `out`, `pending` |
| `/handoff` | `state action` | Exactly one, final; `ready`, `incomplete`, `blocked` |

Acceptance states and evidence results are `pass`, `fail`, `blocked`, `not_run`, `unconfigured`, `unknown`. Evidence classes are separate observation scopes: `static`, `semantic`, `runtime`, `artifact`, `deployment`, `external_service`, `device`. A passing static check does not prove service deployment, external delivery or device behavior.

A next goal is `planned`. Historical goals are only `complete` or `cancelled`; keep only relevant bounded traceability, without retroactively rewriting historical acceptance. A blocked current goal needs an open blocker. A complete current goal needs at least one acceptance record, all current-goal criteria `pass`, and a referenced `pass` evidence record for each criterion. At completion/handoff, resolve the actual evidence sources and keep claims within their observed scope. Syntax success alone does not prove that sources exist or effects succeeded.

## Source provenance

A ledger in this repository must not cite scratch space, and must not cite files that do not exist in the checkout. `Core/tools/project_state.py` applies this to every `source` field:

- A value is a `;`-separated list. An entry names a file when it has no whitespace and either contains `/` or ends in a common source or document suffix (`.md`, `.py`, `.json`, `.log` and similar). A `::selector` or `#anchor` suffix is ignored.
- Commands such as `"make test"`, URLs, absolute paths and labels such as `user_request` or `none` are not checked.
- File entries are relative to the ledger's directory. Entries under the repository's `Tmp/` are rejected in any letter case, including paths that reach it through a symlink.
- An entry under machine-owned `States/`, `Vaults/` or `Runtimes/` is allowed without an existence check. Every other entry inside the repository must exist.
- A ledger outside the repository, and an entry leaving it, are not checked.

Passing this rule shows only that the cited files exist; it does not verify what they say.

## Example

```text
/state version=1
/project id=research
/status value=active
/checkpoint revision=UNKNOWN dirty=unknown updated=2026-11-22T00:00:00Z
/goal phase=current id=WIKI state=active action="Explain the current source flow"
/goal phase=next id=EXPORT state=planned action="Publish an approved wiki export"
/accept id=WIKI.A1 state=not_run action="Check source references" evidence=none
/evidence id=E_STATIC class=static result=not_run source=none observed="Leave source checks unclaimed until run"
/decision id=D_LAYOUT state=accepted action="Keep presentation source in Sites" source=../../Core/docs/OPERATION_AUTHORING.md
/scope id=S_RUNTIME state=out action="Leave runtime activation unchanged"
/handoff state=incomplete action="Write the wiki source and check references"
```

Use the Operation state template, materialized by `Core/tools/seed.py new`, for initial unconfigured claims. Check semantics at adoption/admission, goal completion and handoff. This contract does not mandate parsing, full-tree freshness or a new gate on every edit; existing applicable root validator instructions still apply. `Core/tools/project_state.py` checks this syntax and the source provenance rule above; it is not a Core-reading dependency.

Preserve referenced historical evidence, active pins, unresolved decisions and unresolved effects. Do not automatically delete owner history or apply execution-record latest-100/12-hour retention to coordination documents. Updating this documentation does not migrate runtime State or normalize an Operation's existing history.
