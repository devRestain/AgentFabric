.PHONY: check core operations operationkit host sites

PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

# Host-only checks (Python 3.12+, no Docker). Operation suites run from their own directories.
check: core operations operationkit host sites

# Core contract identity, generated files, profile compatibility and the Core tools.
core:
	$(PYTHON) Core/tools/release.py
	$(PYTHON) Core/tools/release.py compat
	$(PYTHON) -m unittest discover -s Core/tools

# Seeded structure, Core profile adoption and PROJECT_STATE ledgers of every Operation.
operations:
	$(PYTHON) Core/tools/seed.py check

operationkit:
	$(MAKE) -C OperationKit test PYTHON=$(PYTHON)

host:
	$(MAKE) -C Host test PYTHON=$(PYTHON)

sites:
	$(MAKE) -C Sites test check PYTHON=$(PYTHON)
