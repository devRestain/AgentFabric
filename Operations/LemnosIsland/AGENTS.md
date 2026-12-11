# LemnosIsland Operation

## Definition and ownership

- Treat this directory as the source and authoring boundary of Operation `lemnosisland`, the foundation Operation that replaces the retired HermesTrace.
- Follow Core `docs/OPERATION_RULES.md` for the common rules of every Operation and of each adopted profile; this file adds only what is specific to this Operation.
- Treat LemnosIsland as seeded only: documents and a kernel adoption, with no code, tests, Runtime, State, service, credentials, notice bot or Sites namespace. Leave every behavior below unclaimed until a working slice implements and tests it.
- Own two domains: the Experience authority (admission, review and promotion of candidates from other Operations) and the owner preference layer (lifting implicit preferences in owner decisions into explicit, owner-reviewed preference documents).
- Keep canonical State, including the preference store, under `States/Operations/lemnosisland/`; Runtime is rebuildable.

## Experience authority

- Admit only InterOps `experience_submission` (action `submit`, payload `experience.candidate`) under an explicit sender grant and LemnosIsland recipient policy, after envelope, range, schema, digest, size, classification, expiry and hop checks.
- Commit candidate identity, content digest and the correlated receipt atomically before acknowledging (`ReceiverStore` in Core `docs/COMMON_PORTS.md`); replay identical content, conflict on changed content, answer admission queries from the durable store and reject at capacity instead of evicting unreviewed candidates.
- Treat the KnowledgeOS C9 `admit` and `query_admission` requests as compatibility input, not as a Core contract.
- Record review as attributed `SemanticAssertion` and append-only `SemanticAssertionReview` records; admission establishes no truth, lesson or promotion. Publish or revoke a `CapabilityRelease` only by an explicit promotion decision under the Core `lemnosisland` promotion authority.
- Leave source records, evidence and outboxes with producers and adoption locks with consumers; never write another Operation's State or configuration.
- Accept no 0.25.0 records; frozen KnowledgeOS candidates become test data only after the Core `experience` extension for decision and preference sources.

## Preference layer

- Never adopt agent-generated skills or let an agent grow its own instructions; growth reaches AGENTS files, skills, orchestrator profiles or specification criteria only through owner review and a PR.
- Keep every preference claim traceable to owner decisions with supporting and opposing evidence; leave undecidable predictions as a normal result and turn said-versus-done conflicts into questions, never silent resolutions.
- Let no preference override policy or evidence duties.
- Preserve retired Hermes conversation records unchanged as L0 source copies with a digest manifest, classified confidential, excluding credentials and caches; keep any converted form derived and rebuildable from the copy.
- Treat the ladder, Dreaming cycles and store design in the GitHub issue #52 as a pending direction; the source scope, excerpt storage, taste-spec location and question frequency are owner decisions still open.
- Run Dreaming only inside this Operation, with model runs in an isolated configuration without shell or write tools; admit their output only after this Operation's format checks and record input digest, model, prompt version and cost per run.

## Verify

- Run `python3 Core/tools/seed.py check LemnosIsland`, root `make check` and `git diff --check` before handoff, and report every unrun check.

## Skills

- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before writing or validating `PROJECT_STATE.md`.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read to adapt seeded documents, change `config/core-adoption.json` or verify this Operation.
