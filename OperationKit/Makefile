.PHONY: test test-graphrun

PYTHON ?= python3
TESTS ?= tests
TEST_PYTHONPATH := $(CURDIR)/src:$(CURDIR)/tests

UNITTEST_ARGS := $(if $(filter-out tests,$(strip $(TESTS))),-v $(TESTS),discover -v -s tests)
ifeq ($(strip $(TESTS)),)
UNITTEST_ARGS := discover -v -s tests
endif

test:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(TEST_PYTHONPATH)" $(PYTHON) -m unittest $(UNITTEST_ARGS)

test-graphrun:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(TEST_PYTHONPATH)" $(PYTHON) -m unittest discover -v -s tests/graphrun
