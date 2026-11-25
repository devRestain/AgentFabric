.PHONY: build check test serve

PYTHON ?= python3
OPERATION ?=
PORT ?= 8766
TAILNET_HOST ?=
SCOPE = $(if $(OPERATION),--operation $(OPERATION),)

build:
	PYTHONPATH="$(CURDIR)/../OperationKit/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B build_sites.py $(SCOPE)

check:
	PYTHONPATH="$(CURDIR)/../OperationKit/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B build_sites.py --check $(SCOPE)

test:
	PYTHONPATH="$(CURDIR)/../OperationKit/src:$(CURDIR)" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B -m unittest -v test_sites

# Serve directly with stdlib-only OperationKit on host loopback; Tailscale Serve remains an explicit host action.
serve:
	PYTHONPATH="$(CURDIR)/../OperationKit/src" PYTHONDONTWRITEBYTECODE=1 \
		"$(PYTHON)" -B -m operationkit.sites --root "$(CURDIR)" --host 127.0.0.1 --port "$(PORT)" \
		$(if $(OPERATION),--owner "$(OPERATION)",) $(if $(TAILNET_HOST),--allowed-host "$(TAILNET_HOST)",)
