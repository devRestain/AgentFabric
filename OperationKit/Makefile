.PHONY: test

KNOWLEDGEOS_DEV_IMAGE ?= agentfabric-knowledgeos-dev:py3.12.8-uv0.8.14
TESTS ?= tests

test:
	docker run --rm --network none --read-only --cap-drop ALL \
		--security-opt no-new-privileges --user "$$(id -u):$$(id -g)" \
		--tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777 \
		--env PYTHONPATH=/workspace/OperationKit/src --env PYTHONDONTWRITEBYTECODE=1 \
		--mount "type=bind,src=$(CURDIR),dst=/workspace/OperationKit,readonly" \
		--workdir /workspace/OperationKit "$(KNOWLEDGEOS_DEV_IMAGE)" \
		python -m pytest $(TESTS)
