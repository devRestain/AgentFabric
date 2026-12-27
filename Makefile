.PHONY: check core operations operationkit host sites skills

PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

# Host-only checks (Python 3.12+, no Docker). Operation suites run from their own directories.
check: core operations operationkit host sites skills

# Core contract identity, generated files, profile compatibility and the Core tools.
core:
	$(PYTHON) Core/tools/release.py
	$(PYTHON) Core/tools/release.py compat
	$(PYTHON) -m unittest discover -s Core/tools

# Seeded structure, Core profile adoption and PROJECT_STATE ledgers of every Operation.
operations:
	$(PYTHON) Core/tools/seed.py check

# Run all host Kit tests for check, including when TESTS is inherited.
operationkit:
	$(MAKE) -C OperationKit test PYTHON=$(PYTHON) \
		$(if $(filter check,$(or $(MAKECMDGOALS),$(.DEFAULT_GOAL))),TESTS=tests)

host:
	$(MAKE) -C Host test PYTHON=$(PYTHON)

sites:
	$(MAKE) -C Sites check PYTHON=$(PYTHON)

# Scripts shipped with the repository-wide skills.
skills:
	$(PYTHON) -m unittest discover -s .agents/skills/investigation-window/scripts
