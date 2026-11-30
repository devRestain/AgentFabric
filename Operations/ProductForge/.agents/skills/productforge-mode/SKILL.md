---
name: productforge-mode
description: Derive the blacksmith Manager's INTERVIEW, SPEC, PENDING or BUILD mode from Specs question and decision files, exact-revision human approval and GitHub PR state on every new or resumed project task.
---

# ProductForge Mode

Read `Operations/ProductForge/AGENTS.md`, `SPEC.md` sections 3, 6 and 9–11,
and `hermes/blacksmith/SOUL.md` relative to that Operation. Read the separate
`Vaults/Specs/AGENTS.md` before inspecting a project. These own policy; this
skill derives and reports it, without introducing a stored mode switch.

## Observe before acting

Use the canonical AgentFabric root and `Vaults/Specs` repository, resolving
paths from that root rather than an override environment variable. Load
`spec-git` to identify the project's integration checkout and any active task
worktrees. Read the current `<project>/questions/Q-<n>.md`, `spec/`,
`decisions/ADR-<n>.md` and derived `STATUS.md` there. Include integrated local
questions not yet on `main`; don't hide them by inspecting only the root
checkout. STATUS and previous chat statements are hints, never authority.

From the Specs repository, verify that its configured remote identifies
`devRestain/SpecHub`, then observe:

```sh
gh pr list --repo devRestain/SpecHub --base main --head "$PROJECT" \
  --state all --json number,url,state,headRefName,headRefOid,reviewDecision,mergeCommit
gh pr view --repo devRestain/SpecHub <number> \
  --json state,url,headRefOid,reviewDecision,reviews,mergeCommit
gh api "repos/devRestain/SpecHub/pulls/<number>/reviews"
```

Use the review records, including the API's `commit_id`, to verify the owner's
human identity and the exact reviewed commit; honor dismissal and later
changes-requested reviews. `IridiumScape`, bot reviews, a merged/closed flag alone and stale
approval of another revision do not establish approval. Also inspect any
known implementation PR in its actual target repository under that repo's
rules; it can require PENDING even after the spec PR merged. An unavailable
GitHub response, malformed question, inconsistent answer/ADR, multiple active
project PRs or unverified review is an unknown observation: report it and
stop dependent effects, rather than treating it as absent or approved.

## Select deterministically

Apply the following precedence to the observed project state:

1. **INTERVIEW:** an open blocking question exists. Question metadata has
   `blocking: true`, `status: open`, `answer: null`. A purported answer without
   accepted user provenance and its accepted ADR does not resolve the block.
2. **PENDING:** a spec PR or applicable implementation PR remains open awaiting
   human approval/merge. Even if approval is present, an unmerged PR stays in
   PENDING; never infer permission to merge it. An open PR takes precedence
   over an implementation request.
3. **BUILD:** the user requested implementation at an exact approved
   `Specs@<sha>`, and that SHA's human approval is verified and remains valid
   for the requested spec. Resolve the full 40-hex SHA as a commit on Specs
   `main`, inspect the associated PR/reviews and sync after an owner merge
   through `spec-git`. No new spec changes may be silently substituted for
   this pin. A request with missing
   or unverifiable approval stops for that evidence; it never starts BUILD.
4. **SPEC:** no open blocking question and no open spec PR, with specification
   work still to submit. A closed unmerged PR is not approval; reconcile its
   closure with the user's intended work before resubmission. After an
   approved merge with no implementation request, report the approved spec
   and wait for the user's next task; do not invent more spec work or BUILD.

Before taking action, say one short Korean line containing the derived mode,
the concrete observed basis (question ID, PR URL/state or approved SHA), and
any deferred transition, for example:

```text
INTERVIEW — atlas/questions/Q-3.md가 blocking/open이며 현재 그래프 종료 후 전환합니다.
PENDING — SpecHub PR #12가 열려 있어 사람의 승인·병합을 기다립니다.
BUILD — 요청된 Specs@<sha>의 사람 승인을 확인했습니다.
```

## Apply at a safe boundary

- Inspect running Temporal workflows and their retained inputs/results before
  resuming; use `productforge-runtime`. Mode derivation itself launches no
  provider. Let active loops finish their current atomic graph before opening
  INTERVIEW, admitting no conflicting next work while the transition is pending.
- A BUILD spec defect becomes a blocking question, pauses the affected build
  at that boundary and returns to INTERVIEW, then SPEC. Any changed spec needs
  new human approval before BUILD resumes at a new exact pin.
- Load `productforge-interview` plus `spec-git` for INTERVIEW, and
  `productforge-spec` plus `spec-git` for SPEC. For BUILD load
  `productforge-build` and the target's Git procedure, then validate a plan and
  start or reattach to `BuildSegmentWorkflow` (`build_segment`). A user-confirmed
  lane 0 applies when existing approved ACs define the fix or observable
  behavior stays unchanged: use one task citing those ACs, with checks,
  Sonnet review and evaluation; skip spec work and only the build macro review.
  Missing ACs or a spec defect returns to INTERVIEW/SPEC and fresh approval.
  If a required skill or registered workflow is missing, name it and stop;
  do not emulate its loop.
- PENDING runs nothing and waits indefinitely without model calls, background
  PR watchers or periodic workflow launches. Re-observe on a user/resume event;
  after an owner merge sync using the owning Git skill before the next action.
- Run one project at a time in the machine's one blacksmith process and its
  named project session. Reconcile existing panes/workflows before changing
  projects; do not discard an active or unknown effect.

Mode changes require the Operation-owned status notice/outbox path in
`SPEC.md` section 10; a notification receipt is delivery, never a decision.
Use the registered notice Activity when available; if no Manager-callable
notice path is implemented, report that omission rather than inventing a
workflow/CLI or claiming delivery. Keep modes, gates, approval authority and
the Manager's no-code/no-spec-text boundary unchanged.
