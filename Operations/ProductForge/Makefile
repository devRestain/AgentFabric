.PHONY: lock sync test

REPO_ROOT := $(abspath $(CURDIR)/../..)
UV_PROJECT_ENVIRONMENT ?= $(REPO_ROOT)/Runtimes/productforge/.venv
UV ?= $(firstword $(shell command -v uv 2>/dev/null) $(wildcard $(HOME)/.local/share/mise/shims/uv) uv)
TESTS ?=
# The whole suite runs in parallel; a few named tests start faster in one process.
PYTEST_ARGS ?= $(if $(strip $(TESTS)),,-n auto --dist worksteal)

export UV_PROJECT_ENVIRONMENT
export PYTHONDONTWRITEBYTECODE = 1

lock:
	"$(UV)" lock --python 3.12

sync:
	"$(UV)" sync --frozen --python 3.12

test:
	"$(UV_PROJECT_ENVIRONMENT)/bin/pytest" $(PYTEST_ARGS) $(TESTS)
ifeq ($(strip $(TESTS)),)
	$(MAKE) -C ../../OperationKit test-graphrun PYTHON="$(abspath $(UV_PROJECT_ENVIRONMENT))/bin/python"
endif
