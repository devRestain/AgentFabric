.PHONY: check core operations operationkit host sites

PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

# Host-only checks (Python 3.12+, no Docker). Operation suites run from their own directories.
check: core operations operationkit host sites

# Core release manifest and the seed/release/ledger tools.
core:
	$(PYTHON) Core/tools/release.py
	$(PYTHON) -m unittest discover -s Core/tools

# Seeded structure, Core pins and PROJECT_STATE ledgers of every Operation.
operations:
	$(PYTHON) Core/tools/seed.py check

operationkit:
	$(MAKE) -C OperationKit test PYTHON=$(PYTHON)

host:
	$(MAKE) -C Host test PYTHON=$(PYTHON)

sites:
	$(MAKE) -C Sites test check PYTHON=$(PYTHON)
