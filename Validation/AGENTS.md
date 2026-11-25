# Validation Contract

- Hold maintained development verifiers and generators that Core requires to live outside its static seed, plus validators of Core contracts shared by several components.
- `core_release.py`: verify `Core/release/manifest.json` against the release payload; `--write` freezes the manifest for the catalog's Core version.
- `project_state.py`: validate any `PROJECT_STATE.md` against Core's `project_state_v1` protocol; the KnowledgeOS Sites adapter also imports its parser for wiki state/acceptance directives.
- Keep every tool Python 3.12+ standard-library-only, runnable from any directory, and resolve components relative to the repository root.
- Put component-internal tests in the component; add a tool here only when it checks a Core contract or spans components.
- Register each new tool in this file and in the root `make check` when it is a host-only check.
