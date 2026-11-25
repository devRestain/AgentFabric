.PHONY: check core-release project-state operationkit sites

PYTHON ?= python3
STATE_LEDGERS := $(wildcard Operations/*/PROJECT_STATE.md)

# Host-only checks (Python 3.12+, no Docker). Operation suites run from their own directories.
check: core-release project-state operationkit sites

core-release:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) Validation/core_release.py

project-state:
	@set -e; for ledger in $(STATE_LEDGERS); do \
		echo "$$ledger"; PYTHONDONTWRITEBYTECODE=1 $(PYTHON) Validation/project_state.py "$$ledger"; \
	done

operationkit:
	$(MAKE) -C OperationKit test PYTHON=$(PYTHON)

sites:
	$(MAKE) -C Sites test check PYTHON=$(PYTHON)
