.PHONY: test

PYTHON ?= python3
TESTS ?= tests

UNITTEST_ARGS := $(if $(filter-out tests,$(strip $(TESTS))),-v $(TESTS),discover -v -s tests)
ifeq ($(strip $(TESTS)),)
UNITTEST_ARGS := discover -v -s tests
endif

test:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(CURDIR)/src" $(PYTHON) -m unittest $(UNITTEST_ARGS)
