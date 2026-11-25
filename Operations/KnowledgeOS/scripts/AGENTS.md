# KnowledgeOS Scripts

- `trace_check.py` checks that `docs/CAPABILITY_TRACE.md` matches the acceptance IDs in `docs/CAPABILITIES.md`; run it through `make trace-check`.
- `PROJECT_STATE.md` validation lives in `Core/tools/project_state.py` at the repository root; run it through `make state-check`.
- KnowledgeOS wiki generation and checks live in `Sites/` (`make -C ../../Sites build OPERATION=knowledgeos`, `make -C ../../Sites check OPERATION=knowledgeos`).
- Keep maintained Operation command wrappers here; put one-off inspection and intermediate verification in `Tmp/`.
