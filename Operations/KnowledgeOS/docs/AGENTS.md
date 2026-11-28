# KnowledgeOS Documentation Contract

- Treat `CAPABILITIES.md` as the top-level behavior and acceptance specification; its precedence and supplements are defined in `../AGENTS.md` (Specification).
- Treat `CAPABILITY_TRACE.md` as the source-to-test map for the acceptance IDs in `CAPABILITIES.md`, never a status, evidence or deployment report.
- Add a document here only when a slice needs maintained guidance that does not fit the three spec documents; never add status, history or evidence documents.
- Keep progress and evidence in `PROJECT_STATE.md` only.
- Keep the sole wiki explanation originals in `Sites/knowledgeos/_source/`, not in this Operation's documentation tree.
- Keep specification authority here and treat generated Sites status pages as views, never a second current-state ledger.

## Skills

- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): editing `CAPABILITIES.md` or `CAPABILITY_TRACE.md`; keeping spec, tests and trace together and running `make trace-check`.
