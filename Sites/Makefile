.PHONY: build check test serve require-fabric require-operationkit

PYTHON ?= python3
AGENTFABRIC_ROOT ?=
OPERATIONKIT_ROOT ?= $(if $(AGENTFABRIC_ROOT),$(AGENTFABRIC_ROOT)/OperationKit,$(abspath $(CURDIR)/../OperationKit))
OPERATION ?=
REQUIRE_SOURCES ?=
PORT ?= 8766
TAILNET_HOST ?=
SCOPE = $(if $(OPERATION),--operation $(OPERATION),)
SOURCE_FLAGS = $(if $(AGENTFABRIC_ROOT),--fabric-root "$(AGENTFABRIC_ROOT)",) $(if $(REQUIRE_SOURCES),--require-sources,)

require-operationkit:
	@test -d "$(OPERATIONKIT_ROOT)/src/operationkit" || { echo 'Set OPERATIONKIT_ROOT (or AGENTFABRIC_ROOT) to an OperationKit checkout.' >&2; exit 2; }

require-fabric: require-operationkit
	@test -n "$(AGENTFABRIC_ROOT)" || { echo 'Set AGENTFABRIC_ROOT to the owner AgentFabric checkout.' >&2; exit 2; }

build: require-fabric
	PYTHONPATH="$(OPERATIONKIT_ROOT)/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B build_sites.py --fabric-root "$(AGENTFABRIC_ROOT)" $(SCOPE)

check: require-operationkit
	PYTHONPATH="$(OPERATIONKIT_ROOT)/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B build_sites.py --check $(SOURCE_FLAGS) $(SCOPE)

test: require-operationkit
	PYTHONPATH="$(OPERATIONKIT_ROOT)/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B -m unittest -v test_sites

# Serve directly with stdlib-only OperationKit on host loopback; Tailscale Serve remains an explicit host action.
serve: require-operationkit
	PYTHONPATH="$(OPERATIONKIT_ROOT)/src" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B -m operationkit.sites --root "$(CURDIR)" --host 127.0.0.1 --port "$(PORT)" \
		$(if $(OPERATION),--owner "$(OPERATION)",) $(if $(TAILNET_HOST),--allowed-host "$(TAILNET_HOST)",)
