.PHONY: check serve

PYTHON ?= python3
PORT ?= 8766
TAILNET_HOST ?=
export PYTHONPATH := $(CURDIR)/../OperationKit/src

check:
	"$(PYTHON)" -B -m unittest test_check_sites
	"$(PYTHON)" -B check_sites.py

serve:
	"$(PYTHON)" -B -m operationkit.sites --root "$(CURDIR)" --host 127.0.0.1 --port "$(PORT)" \
		$(if $(TAILNET_HOST),--allowed-host "$(TAILNET_HOST)",)
