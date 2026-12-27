import json
import os
from pathlib import Path

import pytest

from productforge.config import repo_root
from productforge.spec_references import (
    CONFIG_PATH, MAX_ITEM_BYTES, graph_contracts, pin_contract_references, stage_contract_references,
)
from test_spec_v2_workflows import commit, git, put


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "AgentFabric"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test Author")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    put(repo, "README.md", "fixture\n")
    commit(repo, "README.md")
    return repo


def config(repo, items):
    put(repo, CONFIG_PATH, json.dumps({"demo": items}))
    return commit(repo, ".")


def test_absent_config_and_project(repository):
    assert pin_contract_references(repository, "demo") is None
    config(repository, [])
    assert pin_contract_references(repository, "other") is None


def test_pin_uses_main_and_stage_uses_the_admitted_commit(repository, tmp_path):
    repo = repository
    put(repo, "catalog.json", json.dumps({"a/b": {"~": [False, {"k": "정확"}]}, "unused": "x" * MAX_ITEM_BYTES}))
    put(repo, "docs/contracts.md", "# 계약\n")
    items = [{"id": "policy", "path": "catalog.json", "pointer": "/a~1b/~0/1"},
             {"id": "guide", "path": "docs/contracts.md"}]
    sha = config(repo, items)
    put(repo, "docs/contracts.md", "# 작업본\n")
    put(repo, CONFIG_PATH, "invalid worktree config")
    packet = pin_contract_references(repo, "demo")
    assert packet == {"commit": sha, "items": items}
    config(repo, [items[1]])  # main and its clean checkout advance after admission

    dest = tmp_path / "ctx"
    paths = stage_contract_references(repo, packet, dest)
    assert paths == {"policy": dest / "policy.json", "guide": dest / "guide.md"}
    assert json.loads(paths["policy"].read_bytes()) == {"k": "정확"}
    assert paths["guide"].read_bytes() == "# 계약\n".encode()
    assert all(path.stat().st_mode & 0o777 == 0o444 for path in paths.values())
    assert stage_contract_references(repo, packet, dest) == paths
    subset = {**packet, "items": [items[0]]}
    assert stage_contract_references(repo, subset, tmp_path / "subset").keys() == {"policy"}
    with pytest.raises(ValueError, match="pinned config"):
        stage_contract_references(repo, {**packet, "items": [{**items[0], "pointer": ""}]}, tmp_path / "bad")
    paths["guide"].chmod(0o644)
    with pytest.raises(ValueError, match="Unexpected.*guide.md"):
        stage_contract_references(repo, packet, dest)
    paths["guide"].write_bytes(b"tampered\n")
    paths["guide"].chmod(0o444)
    with pytest.raises(ValueError, match="Changed.*guide.md"):
        stage_contract_references(repo, packet, dest)
    alias = tmp_path / "alias"
    alias.symlink_to(dest, target_is_directory=True)
    with pytest.raises(ValueError, match="symlinks"):
        stage_contract_references(repo, packet, alias)


@pytest.mark.parametrize(("text", "pointer", "message"), [
    ('{"a": [0]}', '/a/01', 'does not resolve'),
    ('{"a": [0]}', '/a/-', 'does not resolve'),
    ('{"a": [0]}', '/a/1', 'does not resolve'),
    ('{"a": 0}', '/a/child', 'does not resolve'),
    ('{"a": 0}', '/~2', 'invalid JSON pointer'),
    ('{"a": 0, "a": 1}', '/a', 'duplicate JSON key'),
    ('{"a": NaN}', '/a', 'non-JSON value'),
    (json.dumps({'a': 'x' * MAX_ITEM_BYTES}), '/a', 'exceeds 262144 bytes'),
    ('x' * (MAX_ITEM_BYTES + 1), None, 'exceeds 262144 bytes'),
])
def test_pin_rejects_invalid_or_oversize_items(repository, text, pointer, message):
    item = {"id": "x", "path": "x.json"}
    put(repository, item["path"], text)
    if pointer is not None:
        item["pointer"] = pointer
    config(repository, [item])
    with pytest.raises(ValueError, match=message):
        pin_contract_references(repository, "demo")


def test_interrupted_publish_leaves_no_partial_reference(repository, tmp_path, monkeypatch):
    put(repository, "rules.md", "# Rules\n")
    config(repository, [{"id": "rules", "path": "rules.md"}])
    pin = pin_contract_references(repository, "demo")
    dest = tmp_path / "evidence"
    # Model a temp file left by a killed process and an interruption just before link.
    put(tmp_path, ".contract-pending-crashed", "partial")

    def interrupt(source, target):
        assert Path(source).read_bytes() == b"# Rules\n"
        assert Path(source).stat().st_mode & 0o777 == 0o444
        assert not Path(target).exists()
        raise OSError("interrupted")

    with monkeypatch.context() as m:
        m.setattr(os, "link", interrupt)
        with pytest.raises(ValueError, match="interrupted"):
            stage_contract_references(repository, pin, dest)
    assert not list(dest.iterdir())
    assert stage_contract_references(repository, pin, dest)["rules"].read_bytes() == b"# Rules\n"


def test_item_and_total_inclusive_limits(repository):
    put(repository, "exact.md", "x" * MAX_ITEM_BYTES)
    items = [{"id": f"file-{n}", "path": "exact.md"} for n in range(3)]
    config(repository, items[:2])
    assert pin_contract_references(repository, "demo")["items"] == items[:2]
    config(repository, items)
    with pytest.raises(ValueError, match="524288 total bytes"):
        pin_contract_references(repository, "demo")


def test_operation_documents_do_not_lend_their_names_to_the_spec(repository):
    put(repository, "Operations/Demo/SPEC.md", "# Demo\n\n## Run\n\nUse `job_run`.\n")
    put(repository, "Core/rules.md", "# Rules\n\nUse `trace_id`.\n")
    config(repository, [{"id": "own", "path": "Operations/Demo/SPEC.md"}, {"id": "core", "path": "Core/rules.md"}])
    resolved, names = graph_contracts(repository, "demo", pin_contract_references(repository, "demo"), {"own/run"})
    assert b"job_run" in resolved["own/run"]
    assert "trace_id" in names and "job_run" not in names


def test_missing_and_nonregular_blobs_fail_closed(repository, tmp_path):
    config(repository, [{"id": "x", "path": "x.md"}])
    with pytest.raises(ValueError, match="missing pinned path"):
        pin_contract_references(repository, "demo")
    (repository / "x.md").symlink_to(tmp_path / "other.md")
    commit(repository, "x.md")
    with pytest.raises(ValueError, match="regular blob"):
        pin_contract_references(repository, "demo")


def test_initial_lemnosisland_config_extracts_real_contracts(repository, tmp_path):
    root = repo_root()
    entries = json.loads((root / CONFIG_PATH).read_bytes())["lemnosisland"]
    for source in {CONFIG_PATH, *(item["path"] for item in entries)}:
        path = repository / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((root / source).read_bytes())
    sha = commit(repository, ".")
    pinned = pin_contract_references(repository, "lemnosisland")
    assert pinned == {"commit": sha, "items": entries}
    dest = tmp_path / "staged"
    staged = stage_contract_references(repository, pinned, dest)
    assert len(staged) == 5
    doc = json.loads((root / "Core/contracts/catalog.json").read_bytes())
    assert json.loads(staged["core-git-mailbox"].read_bytes()) == doc["interop_policy"]["bindings"]["git-mailbox"]
    assert json.loads(staged["core-experience-delivery-mailbox"].read_bytes()) == doc["interop_policy"]["experience_delivery_mailbox"]
    assert json.loads(staged["core-experience-mailbox"].read_bytes()) == doc["experience_policy"]["mailbox"]
    assert staged["operationkit-mailbox"].read_bytes() == (root / "OperationKit/docs/MAILBOX.md").read_bytes()
    assert staged["core-seed-adoption"].read_bytes() == (root / "Core/.agents/skills/operation-seed/SKILL.md").read_bytes()
