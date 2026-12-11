# Operation coordination documents

The catalog's `architecture_contract.documentation` defines `state_documents` and `project_state_v1`. See [OPERATION_RULES.md](OPERATION_RULES.md) for the coordination boundary.

## Minimum document model

| Kind | Requirement and authority |
|---|---|
| Operation-root `PROJECT_STATE.md` | Required; the one authored coordination truth for this Operation: current/next goals, coordination decisions, acceptance, evidence, blockers and handoff |
| Evidence artifacts | Optional logs, test results and observations referenced by state; not independent status authority |
| Status projection | Optional generated/read-only view with `source`, `source_revision`, `observed_at` and `availability`; never another ledger |
| Specification | Defines adopted behavior and invariants; state points to it instead of restating requirements |
| `AGENTS.md` | Instructions, ownership, boundaries and verification duties; not progress or a plan |
| README | Human explanation, not a second state authority |
| Durable runtime State | Separate owner domain/execution records, decisions, receipts, effects, unresolved outcomes and exact pins |

Link longer rationale or evidence without duplicating current status. Repository-level coordination references the Operation ledger instead of keeping a second one.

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
- Commands such as `"make test"`, URLs, absolute and `~`-prefixed paths, and labels such as `user_request` or `none` are not checked.
- File entries are relative to the ledger's directory. Entries under the repository's `Tmp/` are rejected in any letter case, including paths that reach it through a symlink.
- An entry under machine-owned `States/`, `Vaults/` or `Runtimes/` is allowed without an existence check. Every other entry inside the repository must exist.
- A ledger outside the repository, and an entry leaving it, are not checked.

Passing this rule confirms existence only for file references subject to the check; it does not verify what they say.

## Example

```text
/state version=1
/project id=research
/status value=active
/checkpoint revision=UNKNOWN dirty=unknown updated=2026-11-22T00:00:00Z
/goal phase=current id=QUERY state=active action="Validate the local research query"
/accept id=QUERY.A1 state=not_run action="Check the result against a fixture" evidence=none
/scope id=S_RUNTIME state=out action="Leave runtime activation unchanged"
/handoff state=incomplete action="Run the local query check"
```

Use the template from `seed.py new` for initial unconfigured claims. Run `python3 Core/tools/project_state.py <PROJECT_STATE.md>` to check syntax and source provenance; check meaning and evidence at adoption/admission, completion and handoff. The contract adds no per-edit freshness gate. Do not apply runtime retention limits to this ledger.
