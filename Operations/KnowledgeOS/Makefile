.PHONY: image-build image-id lock test test-real-pi state-check trace-check

KNOWLEDGEOS_DEV_IMAGE ?= agentfabric-knowledgeos-dev:py3.12.8-uv0.8.14
REPO_ROOT := $(abspath $(CURDIR)/../..)
VAULT_SYSTEM_DIR := $(REPO_ROOT)/Vaults/KnowledgeHub/99_System
ifneq ($(wildcard $(VAULT_SYSTEM_DIR)/.),)
VAULT_SYSTEM_ARGS := --env KNOWLEDGEOS_VAULT_SYSTEM=/workspace/vault-system --mount "type=bind,src=$(VAULT_SYSTEM_DIR),dst=/workspace/vault-system,readonly"
else
VAULT_SYSTEM_ARGS :=
endif
# Space-separated pytest node IDs or paths; empty runs the whole suite.
TESTS ?=
REAL_PI_PYTHON ?= .venv/bin/python
KOS_TEST_PI_NODE ?= $(shell command -v node)
KOS_TEST_PI_CLI ?= $(HOME)/.pi/agent/install/releases/1.10.0/node_modules/.bin/pi

RUN_TEST_CONTAINER = docker run --rm --network none --read-only --cap-drop ALL \
	--security-opt no-new-privileges --user "$$(id -u):$$(id -g)" \
	--tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777 \
	--env USER="$$(id -un)" \
	--env PYTHONPATH=/workspace/Operations/KnowledgeOS/src:/workspace/OperationKit/src \
	--mount "type=bind,src=$(REPO_ROOT)/Operations/KnowledgeOS,dst=/workspace/Operations/KnowledgeOS,readonly" \
	--mount "type=bind,src=$(REPO_ROOT)/OperationKit,dst=/workspace/OperationKit,readonly" \
	--mount "type=bind,src=$(REPO_ROOT)/Core,dst=/workspace/Core,readonly" \
	--mount "type=bind,src=$(REPO_ROOT)/Host/notify,dst=/workspace/Host/notify,readonly" \
	$(VAULT_SYSTEM_ARGS) \
	--workdir /workspace/Operations/KnowledgeOS "$(KNOWLEDGEOS_DEV_IMAGE)"

image-build:
	COPYFILE_DISABLE=1 tar --no-xattrs --exclude='__pycache__' --exclude='*.py[cod]' --exclude='.pytest_cache' --exclude='.ruff_cache' --exclude='.mypy_cache' \
		-C "$(REPO_ROOT)" -cf - \
		Operations/KnowledgeOS/Dockerfile \
		Operations/KnowledgeOS/pyproject.toml \
		Operations/KnowledgeOS/uv.lock \
		OperationKit \
		| docker build --tag "$(KNOWLEDGEOS_DEV_IMAGE)" -f Operations/KnowledgeOS/Dockerfile -

image-id:
	@docker image inspect --format '{{.Id}}' "$(KNOWLEDGEOS_DEV_IMAGE)"

lock:
	docker run --rm --mount "type=bind,src=$(REPO_ROOT)/Operations/KnowledgeOS,dst=/workspace/Operations/KnowledgeOS" \
		--mount "type=bind,src=$(REPO_ROOT)/OperationKit,dst=/workspace/OperationKit,readonly" \
		--workdir /workspace/Operations/KnowledgeOS ghcr.io/astral-sh/uv:0.8.14-python3.12-bookworm-slim uv lock

test:
	$(RUN_TEST_CONTAINER) python -m pytest -n auto $(TESTS)

test-real-pi:
	@test -x "$(KOS_TEST_PI_NODE)" && test -f "$(KOS_TEST_PI_CLI)" || \
		{ echo 'Set KOS_TEST_PI_NODE and KOS_TEST_PI_CLI to the absolute Node and pinned pi 1.10.0 entrypoint paths.' >&2; exit 1; }
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(CURDIR)/src:$(REPO_ROOT)/OperationKit/src" \
		KOS_TEST_PI_NODE="$(KOS_TEST_PI_NODE)" KOS_TEST_PI_CLI="$(KOS_TEST_PI_CLI)" \
		"$(REAL_PI_PYTHON)" -m pytest -m real_pi tests/test_pi_roles.py

trace-check:
	$(RUN_TEST_CONTAINER) python scripts/trace_check.py

state-check:
	python3 "$(REPO_ROOT)/Core/tools/project_state.py" PROJECT_STATE.md
