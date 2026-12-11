# KnowledgeOS Scripts

- `trace_check.py` checks that `docs/CAPABILITY_TRACE.md` matches the acceptance IDs in `docs/CAPABILITIES.md`.
- `PROJECT_STATE.md` validation lives in `Core/tools/project_state.py` at the repository root; do not duplicate it here.
- Keep maintained Operation command wrappers here; put one-off inspection and intermediate verification in `Tmp/`.

## Skills

- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): how to run the trace and ledger checks (`make trace-check`, `make state-check`) and what they verify.
