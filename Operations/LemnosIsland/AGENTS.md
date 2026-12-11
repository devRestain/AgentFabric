# LemnosIsland Operation

## Definition and ownership

- Treat this directory as the source and authoring boundary of Operation `lemnosisland`, the foundation Operation that replaces the retired HermesTrace.
- Follow Core `docs/OPERATION_RULES.md` for the common rules of every Operation and of each adopted profile; this file adds only what is specific to this Operation.
- Treat LemnosIsland as seeded only: documents and a kernel adoption, with no code, tests, Runtime, State, service, credentials, notice bot or Sites namespace. Leave every behavior below unclaimed until a working slice implements and tests it.
- Own one domain, growth from work records, with two responsibilities: the Experience authority (admission, review and promotion of candidates from other Operations) and the owner preference layer (lifting implicit preferences in owner decisions into explicit, owner-reviewed preference documents).

## Experience authority

- Implement the receiver only after Core plan step P3 (record and envelope profile version marking, negotiation and previous-major receipt) is in `main`.
- Admit only InterOps `experience_submission` (action `submit`, payload `experience.candidate`) under an explicit sender grant and LemnosIsland recipient policy, after envelope, profile range, semantic pin, schema, digest, size, classification, expiry and hop checks.
- Treat the KnowledgeOS C9 `admit` and `query_admission` requests as compatibility input, not as a Core contract.
- Resolve producer evidence only through the producer's owner export path.
- Record review as attributed `SemanticAssertion` and append-only `SemanticAssertionReview` records; admission establishes no truth, lesson or promotion. Publish or revoke a `CapabilityRelease` only by an explicit promotion decision under the Core `lemnosisland` promotion authority.
- Define no Experience record or wire field outside Core; when a contract is missing, change Core first (`contract-change`).
- Guarantee no 0.25.0 compatibility; use frozen KnowledgeOS candidates only as test data, restructured after the Core `experience` extension for decision and preference sources.

## Preference layer

- Never adopt agent-generated skills or let an agent grow its own instructions.
- Let no preference override policy or evidence duties.
- Read no user material that no Operation owns, such as session folders, until the owner permits it; the Hermes records below are already permitted.
- Preserve Hermes conversation records unchanged as L0 source copies with a digest manifest, classified confidential, excluding credentials and caches, and reuse them as sources; keep any converted form derived and rebuildable from the copy.
- Treat the preference ladder, Dreaming cycles, store design and stages in the GitHub issue #52 as a pending direction, not as rules, until the owner confirms them.

## Verify

- Run `python3 Core/tools/seed.py check LemnosIsland`, root `make check` and `git diff --check` before handoff, and report every unrun check.

## Skills

- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before writing or validating `PROJECT_STATE.md`.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read to adapt seeded documents, change `config/core-adoption.json` or verify this Operation.
- `Core/.agents/skills/contract-change/SKILL.md` (`contract-change`): read when a needed Experience contract is missing from Core.
