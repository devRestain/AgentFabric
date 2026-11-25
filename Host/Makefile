.PHONY: test plan

PYTHON ?= python3

test:
	$(PYTHON) -m unittest discover -s . -p 'test_*.py'

plan:
	$(PYTHON) provision.py --plan
