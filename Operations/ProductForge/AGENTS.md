# ProductForge Operation Contract

## Definition and ownership boundary

- `productforge` turns specifications into verified, integrated software for AgentFabric Operations and external programs. This directory is its source and authoring boundary. Follow [Core's common Operation rules](../../Core/docs/OPERATION_RULES.md) and the adopted roles in `config/core-adoption.json`.
- Related locations, and the only writer of each. Listing one grants no permission.

  | Location | Holds | Written by |
  |---|---|---|
  | `Operations/ProductForge/` | Source | Reviewed changes through `branch-flow` |
  | `States/Operations/productforge/` | Runs, Work records, credentials, investigation notes | The running ProductForge and its tools |
  | `Runtimes/productforge/` | Virtual environment and harness files | `productforge-runtime` and `blacksmith-profile` procedures |
  | `Vaults/Specs/` | Specifications of every project, a separate Git repository | SPEC Work and owner records through `spec-git` |

- ProductForge also owns its outbound notices and its Experience sender. Host owns the shared Temporal service and notice transport. LemnosIsland owns the Experience hub and admission. The target owner retains authority over target source, State and releases.

## Document ownership

Put each rule in its owner below; link to it instead of restating it.

| Owner | Responsibility |
|---|---|
| `SPEC.md` | Normative behavior: modes and priority, input classes, change levels, scope, readiness, workflows, records, notices, Experience export and role duties. State code-enforced workflow caps, budgets and thresholds here once. |
| `docs/experience-mailbox.md` | Private Experience binding, activation, observation, backup and recovery procedure. |
| `src/productforge/experience.py`, `src/productforge/experience_sources.py` | Compose the common sender and supply its notice callback; capture and prove a known retained Work and check the disclosure, respectively. OperationKit owns the journal and delivery. |
| `config/experience-redaction.json` | Exact project allowlist, redaction vocabulary, templates and extraction versions. |
| `src/productforge/` | Executable behavior; `admission.py` owns Work admission, `spec_admission.py` the SPEC draft checks, `work.py` the Director CLI, `work_workflow.py` the `operationkit.graphrun` consumer and effect adapter, and `work_records.py` Core record persistence. |
| `src/productforge/work_method.py`, `work_methods.py` | Method interface and closed dispatch table, respectively. |
| `src/productforge/build_plan.py`, `build_plan_method.py` | BUILD plan checks, go-ahead, advance and progress; and its planning method, respectively. |
| `src/productforge/build_method.py`, `spec_outline_method.py`, `spec_cycle_method.py` | Method-specific graph instantiation, dispatch handlers, evaluation and post-step. |
| `src/productforge/spec_manager.py`, `integration_plan.py`, `integrated_review.py` | Cycle allocation invocation, plan and direction invariants, and independent integrated review, respectively. |
| `AGENTS.md` | Definitions, document ownership and development invariants. |
| `README.md` | Korean human orientation and links. |
| `PROJECT_STATE.md` | Goals, acceptance, evidence, decisions and handoff. |
| `director/blacksmith/SOUL.md` | Director identity, authority, boundaries and conduct. |
| `director/blacksmith/{blacksmith,config.json,guard.ts}` | Director launch, harness settings and guard, respectively. |
| `souls/*.md` | Unattended role identity and stance; `souls/worker.md` owns shared worker limits. |
| `.agents/skills/productforge-mode/` | Mode derivation, routing, change-level intake, park/resume, and the sole wake option A and restart-reconciliation procedure. |
| `.agents/skills/productforge-interview/` | Exploration with the owner and the owner-conversation records procedure. |
| Root `investigation-window` skill | Opening, checking and closing investigation windows; ProductForge owns only where they live and how a conclusion is adopted (`SPEC.md` §4). |
| `.agents/skills/productforge-spec/` | SPEC draft and Admission, WorkRun start/collection, and Specs PR publication sequence. |
| `.agents/skills/productforge-build/` | BUILD draft, Admission, run start/collection, implementation PR and returned questions. |
| `.agents/skills/productforge-runtime/` | Temporal, Worker, executor files and TypeSafe key operations. |
| `.agents/skills/spec-git/` | Git procedure in `Vaults/Specs`. |
| `.agents/skills/blacksmith-profile/` | Director setup installation and verification. |
| `.agents/skills/typesafe-ai/` | Vendored TypeSafe integration guidance for typed decisions. |
| `worker-skills/` | Unattended role procedures. |
| `config/executors.json` | Harnesses and admitted executor keys, role SOULs and skills, and local and API role bindings. |
| `config/role-bindings.json` | Ordered model executor selections for roles. |
| `config/harness/` | Harness-specific launch configuration and role adapters used by the executor registry. |
| `config/mermaid/` | Locked Node dependency and syntax-only stdin checker for Outline diagrams. |
| `config/runtime-binding.json` | Temporal endpoint, namespace, task queue, engine and runtime version pins. |
| `config/core-adoption.json` | Adopted Core profile roles, version ranges and listeners. |
| `config/registry.json` | Teams: fixed and per-method Managers, candidates, evaluators, caps, methods and continuation. |
| `config/spec-references.json` | Project-to-contract selectors for admission; `src/productforge/spec_references.py` owns pinning and staging. |
| `config/spec-review.json` | Graph packet size for integrated and final review. |
| `config/slice.json` | Slice feature cap, independent of the Team digest. |
| `src/productforge/slice_plan.py` | Pinned SlicePlan grammar, selection and cap accounting. |
| `src/productforge/spec_layout.py` | Single authority for four-level specification paths, feature metadata, day-1 feature skeletons and legacy cycle path mapping. |
| `src/productforge/terms.py` | Grammar of a project's terms, their reading at a pin and the check of added words. |
| `src/productforge/records.py` | Decision story and approval table grammar, writes, state changes, authored digests and old number resolution. |
| `src/productforge/status.py` | Generated owner view and review PR body. |
| `src/productforge/outline_change.py` | Showing and applying an owner-confirmed sentence change of an approved Outline. |
| `config/model-guide.md` | Model traits and executor fit. |
| `src/productforge/usage_policy.py` | Usage policy, including reserve and unmetered providers. |
| `config/notice-templates.ko.json` | Notice wording. |
| `hc --skill` | `hc` usage. |

## Development invariants

- Read `PROJECT_STATE.md` and the applicable Core contracts before substantive work. Run live workflows only from the primary checkout, using `Runtimes/productforge/.venv`; use an isolated test environment and State in task worktrees, never the live State.
- Invoke Experience only in the Work CLI hooks, using the supplied outbound notice adapter. No Worker, workflow, provider or ingress integration. Keep the binding, credentials and journal private; source verification never uses live State or transport.
- Keep the TypeSafe key only in `States/Operations/productforge/typesafe.json` (0600 in a private directory); `productforge-runtime` owns entry and rotation. Host owns the outbound bot credential at `States/System/Notify/bots/productforge.json`; follow `host-provision` for its setup. Keep credentials out of tracked files, env files, logs and reports.
- A BUILD for an AgentFabric Operation may also write that Operation's own pages in `Sites/<operation_id>/`, following `Sites/AGENTS.md`: ProductForge owns their function and correct display. Shared Sites files and other Operations' pages stay out of scope, and a slice BUILD covers only its component. Use `branch-flow` on `dev/productforge` for source work, not for `Vaults/Specs` or external targets.
- Before handoff run root `make check`, `make -C Operations/ProductForge test`, `git diff --check` and applicable skill checks. Report unrun checks; earlier runs are not evidence for changes.
- Update the vendored official `typesafe-ai` skill only by replacing the entire directory.

## Skills for developers

- Root `branch-flow` for source Git; Core `operation-seed` for conformance/adoption declarations, `contract-change` for profile-major adoption and `project-state` for ledger work.
- Use the ProductForge skills from the ownership table when working on their procedures. Read `typesafe-ai` for TypeSafe integration and `hc --skill` before driving panes.
