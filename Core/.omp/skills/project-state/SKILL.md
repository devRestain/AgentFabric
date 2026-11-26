---
name: project-state
description: Author, update and validate an Operation-root PROJECT_STATE.md under project_state_v1 — exact directive grammar, goal/acceptance/evidence/blocker/decision/scope/handoff rules, evidence classes (static vs runtime vs deployment vs device, unrun marked), completion requirements, source-provenance rule, what never to add (parallel ledgers) and the validation commands. Use when writing, editing or validating any Operation's PROJECT_STATE.md, recording evidence or a handoff, or when ledger validation fails.
---

# Project State

`Core/docs/OPERATION_STATE.md` and the catalog's `project_state_v1`
(`architecture_contract.documentation`) own the ledger contract, each
Operation's `AGENTS.md` owns its ledger duties, and `Core/tools/project_state.py`
implements the syntax check. This skill is the authoring and validation
procedure and grants no authority.

## Validate

From the repository root:

```sh
python3 Core/tools/project_state.py Operations/<OperationName>/PROJECT_STATE.md
python3 Core/tools/seed.py check <OperationName>   # ledger plus Core pins, Sites linkage
make check                                         # every Operation, at the root
```

`project_state.py` prints `VALID: <path>` or `INVALID: <reasons>` (exit 1);
`seed.py check` and `make check` run the same ledger check. An Operation may wrap
it: KnowledgeOS runs `make -C Operations/KnowledgeOS state-check`. Validate at
admission, goal completion and handoff, and whenever the Operation's own
`AGENTS.md` asks (KnowledgeOS: after every write). Core adds no per-edit
parsing or freshness gate. Syntax success proves neither that cited sources say
what is claimed nor that any effect happened.

## Document model

`Operations/<OperationName>/PROJECT_STATE.md` is the only authored coordination
ledger: current and next goals, coordination decisions, acceptance, evidence,
blockers, handoff. Evidence artifacts are optional files it references; a status
projection is generated, read-only and carries `source`, `source_revision`,
`observed_at`, `availability`. Specs define behavior, `AGENTS.md` instructs,
README and wiki explain, durable runtime State is a separate authority.

## Grammar

- UTF-8, LF only (CR is rejected), one directive per line, no blank lines, no
  prose or comments.
- A line is `/name key=value …`: keys `[a-z_]+`, unique, exactly the fields
  below (none missing, none extra), single-space separated. A value is an
  unquoted scalar `[A-Za-z0-9._:/_+-]+` or a double-quoted string whose only
  escapes are `\"` and `\\`.
- Header, in this order, as the first four lines: `/state`, `/project`,
  `/status`, `/checkpoint`. `/handoff` is the last line. Everything between
  (goals, supporting records) has no ordering rule.
- `action` and `observed` values are word lists: a first word of letters only
  (a base-form verb), then words separated by one space or hyphen, each
  starting with a letter or digit and containing only `[A-Za-z0-9._/-]`. No
  commas, colons, semicolons, parentheses, backticks, `<>` or double spaces:
  write `Run focused tests for Sites checks`, not `Tests: 214 pass`.
- Identifiers match `[A-Za-z0-9][A-Za-z0-9._-]*`; goal ids omit dots, so
  `GOAL.A1` can name an acceptance criterion of goal `GOAL`.

| Directive | Fields | Values and cardinality |
|---|---|---|
| `/state` | `version` | one; `1` |
| `/project` | `id` | one; the Operation id (equals `Sites/<id>`, see `operation-seed`) |
| `/status` | `value` | one; `planned` `active` `blocked` `complete` `unknown` |
| `/checkpoint` | `revision dirty updated` | one; revision observed or `UNKNOWN`; dirty `true` `false` `unknown`; `updated` RFC 3339 with zone, e.g. `2026-11-26T09:00:00Z` |
| `/goal` | `phase id state action` | exactly one `current`, at most one `next` (state `planned`), any `history` (state `complete` or `cancelled`); ids unique across phases; states `planned` `active` `blocked` `complete` `deferred` `cancelled` |
| `/accept` | `id state action evidence` | any number; id `<goal id>.<criterion>` of an existing goal; evidence is an existing `/evidence` id or `none` |
| `/evidence` | `id class result source observed` | any number |
| `/blocker` | `id state action source` | any number; `open` `resolved` |
| `/decision` | `id state action source` | any number; `accepted` `rejected` `pending`; coordination choices, not runtime decisions |
| `/scope` | `id state action` | any number; `in` `out` `pending` |
| `/handoff` | `state action` | one, last; `ready` `incomplete` `blocked` |

Acceptance states and evidence results: `pass` `fail` `blocked` `not_run`
`unconfigured` `unknown`.

## Evidence

- Pick the class by what was actually observed; classes are separate scopes:
  `static` (source, tests, build, `make check`), `semantic`, `runtime`,
  `artifact`, `deployment`, `external_service`, `device`. Never promote one to
  another: passing tests prove no runtime, deployment, external delivery or
  device behavior.
- Record `pass` only for an observation you made. Mark anything not run
  `not_run`, anything not set up `unconfigured`, anything unsure `unknown`, and
  keep the claim inside the observed scope.
- `source` says where the observation can be found. Entries are separated by
  `;`. An entry is a file when it has no whitespace and contains `/` or ends in
  `.md .py .js .json .yaml .yml .toml .sh .html .css .swift .txt .log .lock`;
  a `::selector` or `#anchor` suffix is ignored. Commands (`"make test"`),
  URLs, absolute or `~` paths and labels (`user_request`, `none`) are not
  checked.
- File entries are relative to the ledger's directory and, inside this
  repository, must exist, except under `States/`, `Vaults/`, `Runtimes/`
  (machine-owned, not checked). Anything under the repository's `Tmp/` is
  rejected in any letter case, including through a symlink: copy durable
  evidence into a tracked file instead of citing scratch.
- Preserve referenced historical evidence, active pins, unresolved decisions
  and unresolved effects; never delete owner history automatically or apply
  execution-record retention to the ledger.

## Completion

- A `complete` current goal needs at least one `/accept` of its own, all
  `pass`, each citing an `/evidence` whose result is `pass`. Resolve the cited
  sources before claiming it.
- A `blocked` current goal needs an open `/blocker`.
- A goal that stops being current moves to `phase=history` as `complete` or
  `cancelled`; keep only relevant, bounded traceability and never rewrite
  history's acceptance retroactively.
- Keep `/handoff` truthful: `incomplete` or `blocked` while acceptance is unrun,
  failing or blocked, with an `action` naming what the next agent does.
- A seeded ledger starts `planned` with `unconfigured` acceptance and
  `unconfigured` or `not_run` evidence; change a claim only with an observation
  (see `operation-seed`).

## Edit

1. Read the whole ledger and the Operation's `AGENTS.md`.
2. Edit directives in place; keep one directive per line and refresh
   `/checkpoint` (`revision`, `dirty`, `updated`).
3. Validate (above), fix every reported line, and report the command and result.

## Never

- Add PLAN, TASKS, STATUS, DECISIONS, VERIFICATION or HISTORY documents, child
  state files, new directives or fields, or a second status source; the wiki
  `status` page explains the ledger and never replaces it.
- Cite `Tmp/`, or a file that does not exist, as a source.
- Edit a generated status projection by hand.
