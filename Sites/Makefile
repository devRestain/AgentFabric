.PHONY: build check test serve require-fabric

KNOWLEDGEOS_DEV_IMAGE ?= agentfabric-knowledgeos-dev:py3.12.8-uv0.8.14
PYTHON ?= python3
# Required explicitly so an independent Sites worktree never guesses its sibling sources.
AGENTFABRIC_ROOT ?=
OPERATIONKIT_ROOT ?= $(AGENTFABRIC_ROOT)/OperationKit
OPERATION ?=
PORT ?= 8766
TAILNET_HOST ?=
SCOPE = $(if $(OPERATION),--operation $(OPERATION),)

require-fabric:
	@test -n "$(AGENTFABRIC_ROOT)" || { echo 'Set AGENTFABRIC_ROOT to the owner AgentFabric checkout.' >&2; exit 2; }

RUN_BUILD = docker run --rm --network none --read-only --cap-drop ALL \
	--security-opt no-new-privileges --user "$$(id -u):$$(id -g)" \
	--tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
	--env PYTHONPATH=/workspace/OperationKit/src --env PYTHONDONTWRITEBYTECODE=1 \
	--mount "type=bind,src=$(CURDIR),dst=/workspace/Sites" \
	--mount "type=bind,src=$(OPERATIONKIT_ROOT),dst=/workspace/OperationKit,readonly" \
	--mount "type=bind,src=$(AGENTFABRIC_ROOT)/Operations/KnowledgeOS,dst=/workspace/Operations/KnowledgeOS,readonly" \
	--mount "type=bind,src=$(AGENTFABRIC_ROOT)/Operations/HermesTrace,dst=/workspace/Operations/HermesTrace,readonly" \
	--workdir /workspace/Sites "$(KNOWLEDGEOS_DEV_IMAGE)"

build: require-fabric
	$(RUN_BUILD) python -B build_sites.py --fabric-root /workspace $(SCOPE)

check: require-fabric
	$(RUN_BUILD) python -B build_sites.py --fabric-root /workspace $(SCOPE) --check

test: require-fabric
	$(RUN_BUILD) python -B -m unittest test_sites

# Serve directly with stdlib-only OperationKit on host loopback; Tailscale Serve remains an explicit host action.
serve: require-fabric
	PYTHONPATH="$(OPERATIONKIT_ROOT)/src" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B -m operationkit.sites --root "$(CURDIR)" --host 127.0.0.1 --port "$(PORT)" \
		$(if $(OPERATION),--owner "$(OPERATION)",) $(if $(TAILNET_HOST),--allowed-host "$(TAILNET_HOST)",)
