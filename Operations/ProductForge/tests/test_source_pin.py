"""Tests for the pinned target source (#38 change 4) using throw-away Git repositories."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from productforge import source_pin as sp
from productforge.config import state_root

GATEWAY_V1 = "def gateway():\n    return 'v1'\n"
GATEWAY_V2 = "def gateway():\n    return 'v2'\n"
FAKE_SUBMODULE_ID = "1" * 40


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         "-C", str(repo), *args],
        check=True, capture_output=True, text=True, env=env,
    )
    return proc.stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> dict:
    """A repo with two commits; ``first`` is the pinned one and HEAD (``second``) differs."""
    path = tmp_path / "target"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _write(path, "Operations/KnowledgeOS/src/gateway.py", GATEWAY_V1)
    _write(path, "Operations/KnowledgeOS/README.md", "# KnowledgeOS\n")
    _write(path, "Operations/KnowledgeOS/tool.sh", "#!/bin/sh\n")
    (path / "Operations/KnowledgeOS/tool.sh").chmod(0o755)
    _write(path, "OperationKit/lib.py", "LIB = 1\n")
    _write(path, "Other/secret.py", "SECRET = 1\n")
    _write(path, "Makefile", "all:\n")
    os.symlink("src/gateway.py", path / "Operations/KnowledgeOS/link.py")
    _git(path, "add", "-A")
    _git(path, "update-index", "--add", "--cacheinfo", f"160000,{FAKE_SUBMODULE_ID},Operations/KnowledgeOS/sub")
    _git(path, "commit", "-q", "-m", "first")
    first = _git(path, "rev-parse", "HEAD")
    _write(path, "Operations/KnowledgeOS/src/gateway.py", GATEWAY_V2)
    _write(path, "Operations/KnowledgeOS/src/added_later.py", "LATE = 1\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "second")
    second = _git(path, "rev-parse", "HEAD")
    return {"path": path, "first": first, "second": second}


def _source(repo: dict, commit: str | None = None, paths: list[str] | None = None) -> dict:
    return {
        "repo": str(repo["path"]),
        "commit": commit or repo["first"],
        "paths": paths if paths is not None else ["Operations/KnowledgeOS", "OperationKit"],
    }


# ------------------------------------------------------------------ validate_source


def test_validate_source_empty_stays_empty() -> None:
    assert sp.validate_source({}) == {}
    assert sp.validate_source(None) == {}


def test_validate_source_normalizes_a_valid_source(repo) -> None:
    result = sp.validate_source(
        _source(repo, paths=["./Operations/KnowledgeOS/", "OperationKit", "OperationKit"])
        | {"commit": repo["first"].upper()}
    )
    assert result == {
        "repo": str(repo["path"]),
        "commit": repo["first"],
        "paths": ["Operations/KnowledgeOS", "OperationKit"],
    }


@pytest.mark.parametrize(
    "change, message",
    [
        ({"commit": "0" * 40}, "does not exist as a commit"),
        ({"commit": "abc1234"}, "40-hex"),
        ({"commit": "main"}, "40-hex"),
        ({"commit": ""}, "40-hex"),
        ({"commit": None}, "40-hex"),
        ({"repo": "target"}, "absolute"),
        ({"repo": ""}, "non-empty"),
        ({"paths": ["Operations/Missing"]}, "does not exist at commit"),
        ({"paths": ["Operations/KnowledgeOS/src/added_later.py"]}, "does not exist at commit"),
        ({"paths": []}, "non-empty list"),
        ({"paths": "OperationKit"}, "non-empty list"),
        ({"paths": ["../etc"]}, "clean repo-relative"),
        ({"paths": ["/etc/passwd"]}, "clean repo-relative"),
        ({"paths": ["a/../b"]}, "clean repo-relative"),
        ({"paths": [""]}, "clean repo-relative"),
        ({"paths": [7]}, "clean repo-relative"),
        ({"extra": 1}, "unknown keys"),
    ],
)
def test_validate_source_rejects(repo, change, message) -> None:
    with pytest.raises(ValueError, match=message):
        sp.validate_source({**_source(repo), **change})


def test_validate_source_rejects_missing_keys_and_non_repositories(repo, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="source.repo"):
        sp.validate_source({"commit": repo["first"], "paths": ["OperationKit"]})
    with pytest.raises(ValueError, match="40-hex"):
        sp.validate_source({"repo": str(repo["path"]), "paths": ["OperationKit"]})
    with pytest.raises(ValueError, match="non-empty list"):
        sp.validate_source({"repo": str(repo["path"]), "commit": repo["first"]})
    with pytest.raises(ValueError, match="not a directory"):
        sp.validate_source({**_source(repo), "repo": str(tmp_path / "absent")})
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match="does not exist as a commit"):
        sp.validate_source({**_source(repo), "repo": str(plain)})
    with pytest.raises(ValueError, match="must be an object"):
        sp.validate_source(["not", "a", "mapping"])  # type: ignore[arg-type]


def test_validate_source_ignores_ambient_git_environment(repo, monkeypatch, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert sp.validate_source(_source(repo))["commit"] == repo["first"]


# ------------------------------------------------------------------ snapshot


def test_snapshot_creates_a_detached_worktree_at_the_pinned_commit(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)

    assert path == root / "Tmp" / "worktrees" / "pf-source" / f"knowledgeos-{repo['first'][:12]}"
    assert (path / "Operations/KnowledgeOS/src/gateway.py").read_text() == GATEWAY_V1
    assert not (path / "Operations/KnowledgeOS/src/added_later.py").exists()
    assert _git(path, "rev-parse", "HEAD") == repo["first"]
    assert _git(path, "status", "--porcelain") == ""
    assert subprocess.run(["git", "-C", str(path), "symbolic-ref", "-q", "HEAD"]).returncode != 0
    # The target repo's own branch and work tree are untouched.
    assert _git(repo["path"], "rev-parse", "HEAD") == repo["second"]
    assert _git(repo["path"], "status", "--porcelain") == ""


def test_snapshot_is_reused_at_the_same_commit(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    first = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    marker = first / ".marker-must-not-exist"
    again = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    assert again == first and not marker.exists()
    assert _git(repo["path"], "worktree", "list", "--porcelain").count("worktree ") == 2


def test_snapshots_of_other_commits_and_projects_are_separate(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    one = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    two = sp.ensure_source_snapshot(_source(repo, repo["second"]), project="knowledgeos", root=root)
    three = sp.ensure_source_snapshot(_source(repo), project="other", root=root)
    assert len({one, two, three}) == 3
    assert (two / "Operations/KnowledgeOS/src/added_later.py").is_file()


def test_snapshot_refuses_a_dirty_worktree_and_leaves_it_alone(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    for dirty in ("modify", "untracked", "staged"):
        if dirty == "modify":
            (path / "OperationKit/lib.py").write_text("LIB = 2\n")
        elif dirty == "untracked":
            _git(path, "checkout", "--", "OperationKit/lib.py")
            (path / "stray.txt").write_text("x")
        else:
            _git(path, "add", "stray.txt")
        with pytest.raises(sp.SourceSnapshotError, match="local changes"):
            sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    assert (path / "stray.txt").read_text() == "x"


def test_snapshot_refuses_the_wrong_commit_and_never_moves_it(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    _git(path, "checkout", "-q", "--detach", repo["second"])
    with pytest.raises(sp.SourceSnapshotError, match="expected " + repo["first"][:12]):
        sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    assert _git(path, "rev-parse", "HEAD") == repo["second"]


def test_snapshot_refuses_a_branch_checkout(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    _git(path, "checkout", "-q", "-b", "side")
    with pytest.raises(sp.SourceSnapshotError, match="detached"):
        sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)


def test_snapshot_refuses_a_plain_directory_symlink_or_foreign_worktree(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    target = sp.snapshot_path(_source(repo), project="knowledgeos", root=root)
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("mine")
    with pytest.raises(sp.SourceSnapshotError, match="not a linked Git worktree"):
        sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    assert (target / "keep.txt").read_text() == "mine"

    (target / "keep.txt").unlink()
    target.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target.symlink_to(elsewhere)
    with pytest.raises(sp.SourceSnapshotError, match="symlink"):
        sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)
    target.unlink()

    # A worktree of a different repository at the same path is refused too.
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    _git(foreign, "init", "-q", "-b", "main")
    _write(foreign, "f.txt", "f")
    _git(foreign, "add", "-A")
    _git(foreign, "commit", "-q", "-m", "f")
    _git(foreign, "worktree", "add", "--detach", str(target), "HEAD")
    with pytest.raises(sp.SourceSnapshotError, match="different repository|expected"):
        sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root)


def test_snapshot_uses_an_empty_directory_and_validates_first(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    target = sp.snapshot_path(_source(repo), project="knowledgeos", root=root)
    target.mkdir(parents=True)
    assert sp.ensure_source_snapshot(_source(repo), project="knowledgeos", root=root) == target
    assert _git(target, "rev-parse", "HEAD") == repo["first"]
    with pytest.raises(ValueError, match="does not exist at commit"):
        sp.ensure_source_snapshot(_source(repo, paths=["Nope"]), project="knowledgeos", root=root)
    with pytest.raises(ValueError, match="Invalid project id"):
        sp.ensure_source_snapshot(_source(repo), project="Bad Project", root=root)
    with pytest.raises(ValueError, match="empty"):
        sp.ensure_source_snapshot({}, project="knowledgeos", root=root)


# ------------------------------------------------------------------ cited_source_paths


def test_cited_paths_find_backticked_and_plain_repo_relative_paths(repo) -> None:
    text = (
        "REQ-1 refers to `Operations/KnowledgeOS/src/gateway.py:12` and also OperationKit/lib.py, "
        "plus `Operations/KnowledgeOS/README.md`. See Operations/KnowledgeOS/tool.sh.\n"
        "Cited twice: Operations/KnowledgeOS/src/gateway.py (L3)."
    )
    assert sp.cited_source_paths(text, _source(repo)) == [
        "Operations/KnowledgeOS/src/gateway.py",
        "OperationKit/lib.py",
        "Operations/KnowledgeOS/README.md",
        "Operations/KnowledgeOS/tool.sh",
    ]


def test_cited_paths_keep_only_existing_regular_files_under_source_paths(repo) -> None:
    text = (
        "`Other/secret.py` is outside; `Operations/KnowledgeOS/src/added_later.py` is not at the commit; "
        "`Operations/KnowledgeOS/link.py` is a symlink; `Operations/KnowledgeOS/sub` a submodule; "
        "`Operations/KnowledgeOS/src` a directory; `../target/OperationKit/lib.py` escapes; "
        "`/abs/OperationKit/lib.py` is absolute; `Makefile` is outside; Operations/KnowledgeOS/nothing.py."
    )
    assert sp.cited_source_paths(text, _source(repo)) == []
    assert sp.cited_source_paths(text, _source(repo, paths=["Other", "Makefile"])) == ["Other/secret.py", "Makefile"]


def test_cited_paths_plain_words_need_a_slash_or_dot_but_backticks_do_not(repo) -> None:
    source = _source(repo, paths=["Makefile", "OperationKit"])
    assert sp.cited_source_paths("run Makefile now", source) == []
    assert sp.cited_source_paths("run `Makefile` now", source) == ["Makefile"]
    assert sp.cited_source_paths("see OperationKit/lib.py.", source) == ["OperationKit/lib.py"]
    assert sp.cited_source_paths("anything", {}) == []
    assert sp.cited_source_paths("", _source(repo)) == []


# ------------------------------------------------------------------ source map


def _map_file(root: Path, project: str, fid: str) -> Path:
    return state_root(root) / "source-maps" / project / f"{fid}.json"


def test_update_source_map_filters_paths_and_writes_atomically(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    record = sp.update_source_map(
        "knowledgeos", "gateway", _source(repo),
        [
            "Operations/KnowledgeOS/src/gateway.py",
            "Other/secret.py",                          # outside source.paths
            "Operations/KnowledgeOS/src/added_later.py",  # not at the commit
            "Operations/KnowledgeOS/link.py",           # symlink
            "../escape.py", "/etc/passwd", "Operations/KnowledgeOS",  # unsafe / directory
            "OperationKit/lib.py",
            "Operations/KnowledgeOS/src/gateway.py",    # duplicate
        ],
        updated_by="wf-1:detail", root=root,
    )
    path = _map_file(root, "knowledgeos", "gateway")
    assert record["paths"] == ["Operations/KnowledgeOS/src/gateway.py", "OperationKit/lib.py"]
    assert json.loads(path.read_text()) == record
    assert record["repo"] == str(repo["path"]) and record["commit"] == repo["first"]
    assert record["updated_by"] == "wf-1:detail" and record["updated_at"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["gateway.json"]
    assert sp.load_source_map("knowledgeos", "gateway", root=root) == record


def test_update_source_map_orders_by_recency_and_caps(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    source = _source(repo, repo["second"], ["Operations/KnowledgeOS", "OperationKit"])
    many = []
    for n in range(35):
        rel = f"OperationKit/f{n:02d}.py"
        _write(repo["path"], rel, f"N = {n}\n")
        many.append(rel)
    _git(repo["path"], "add", "-A")
    _git(repo["path"], "commit", "-q", "-m", "many")
    source["commit"] = _git(repo["path"], "rev-parse", "HEAD")

    sp.update_source_map("knowledgeos", "gateway", source, many[:20], updated_by="a", root=root)
    record = sp.update_source_map("knowledgeos", "gateway", source, many[20:] + [many[0]], updated_by="b", root=root)
    # Newest first (this round's 16), then the previous round's survivors; the oldest 5 fall off.
    assert record["paths"] == [*many[20:], many[0], *many[1:15]]
    assert len(record["paths"]) == 30
    selected = sp.allowed_evidence("knowledgeos", "gateway", source, feature_text="", root=root)
    assert selected == record["paths"]
    # A cited file outside the map displaces a low-priority file at the selection cap.
    cited = sp.allowed_evidence("knowledgeos", "gateway", source, feature_text=f"`{many[19]}`", root=root)
    assert cited == [many[19], *selected[:-1]]
    smaller = sp.update_source_map("knowledgeos", "gateway", source, many[:3], updated_by="c", root=root, limit=5)
    assert smaller["paths"][:3] == many[:3] and len(smaller["paths"]) == 5


def test_update_source_map_discards_the_old_map_when_the_commit_changes(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sp.update_source_map("knowledgeos", "gateway", _source(repo), ["OperationKit/lib.py"], updated_by="a", root=root)
    moved = sp.update_source_map(
        "knowledgeos", "gateway", _source(repo, repo["second"]),
        ["Operations/KnowledgeOS/src/added_later.py"], updated_by="b", root=root,
    )
    assert moved["commit"] == repo["second"]
    assert moved["paths"] == ["Operations/KnowledgeOS/src/added_later.py"]
    cleared = sp.update_source_map("knowledgeos", "gateway", _source(repo), [], updated_by="c", root=root)
    assert cleared["commit"] == repo["first"] and cleared["paths"] == []


def test_update_source_map_drops_old_entries_now_outside_source_paths(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sp.update_source_map("knowledgeos", "gateway", _source(repo), ["OperationKit/lib.py", "Operations/KnowledgeOS/README.md"],
                         updated_by="a", root=root)
    narrowed = sp.update_source_map(
        "knowledgeos", "gateway", _source(repo, paths=["Operations/KnowledgeOS"]), [], updated_by="b", root=root,
    )
    assert narrowed["paths"] == ["Operations/KnowledgeOS/README.md"]


def test_source_maps_are_one_file_per_feature_and_ids_are_validated(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sp.update_source_map("knowledgeos", "a", _source(repo), ["OperationKit/lib.py"], updated_by="x", root=root)
    sp.update_source_map("knowledgeos", "b", _source(repo), ["Operations/KnowledgeOS/README.md"], updated_by="y", root=root)
    assert sorted(p.name for p in _map_file(root, "knowledgeos", "a").parent.iterdir()) == ["a.json", "b.json"]
    assert sp.load_source_map("knowledgeos", "a", root=root)["paths"] == ["OperationKit/lib.py"]
    for fid in ("../a", "A", "a/b", ""):
        with pytest.raises(ValueError, match="feature id"):
            sp.load_source_map("knowledgeos", fid, root=root)
    with pytest.raises(ValueError, match="Invalid project id"):
        sp.load_source_map("../x", "a", root=root)


@pytest.mark.parametrize("contents", ["{broken", "[]", '{"repo": 1}', '{"repo": "r", "commit": "c"}'])
def test_load_source_map_treats_a_missing_or_malformed_map_as_empty(tmp_path: Path, contents) -> None:
    root = tmp_path / "root"
    assert sp.load_source_map("knowledgeos", "gateway", root=root) == {}
    path = _map_file(root, "knowledgeos", "gateway")
    path.parent.mkdir(parents=True)
    path.write_text(contents, encoding="utf-8")
    assert sp.load_source_map("knowledgeos", "gateway", root=root) == {}


def test_update_source_map_recovers_from_a_malformed_map(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = _map_file(root, "knowledgeos", "gateway")
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")
    record = sp.update_source_map("knowledgeos", "gateway", _source(repo), ["OperationKit/lib.py"], updated_by="a", root=root)
    assert json.loads(path.read_text())["paths"] == record["paths"] == ["OperationKit/lib.py"]


# ------------------------------------------------------------------ allowed_evidence


def test_allowed_evidence_prefers_cited_then_carried_then_map(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    source = _source(repo)
    sp.update_source_map(
        "knowledgeos", "gateway", source,
        ["Operations/KnowledgeOS/tool.sh", "Operations/KnowledgeOS/README.md", "OperationKit/lib.py"],
        updated_by="a", root=root,
    )
    carried = [
        {"feature": "gateway", "evidence": "OperationKit/lib.py:3"},
        {"feature": "other-feature", "evidence": ["Operations/KnowledgeOS/src/gateway.py:1"]},
        {"evidence": ["Other/secret.py:9", "Operations/KnowledgeOS/README.md:2-5", "missing/x.py:1", "../up.py:1"]},
        "not a finding",
    ]
    result = sp.allowed_evidence(
        "knowledgeos", "gateway", source,
        feature_text="Behaviour is in `Operations/KnowledgeOS/src/gateway.py` (see Operations/KnowledgeOS/tool.sh).",
        carried_findings=carried, root=root,
    )
    assert result == [
        "Operations/KnowledgeOS/src/gateway.py",   # cited
        "Operations/KnowledgeOS/tool.sh",          # cited (also in map)
        "OperationKit/lib.py",                     # carried
        "Operations/KnowledgeOS/README.md",        # carried
    ]


def test_allowed_evidence_caps_by_priority(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    for n in range(8):
        _write(repo["path"], f"OperationKit/f{n}.py", "x = 1\n")
    _git(repo["path"], "add", "-A")
    _git(repo["path"], "commit", "-q", "-m", "more")
    source = {**_source(repo), "commit": _git(repo["path"], "rev-parse", "HEAD")}
    sp.update_source_map("knowledgeos", "gateway", source, [f"OperationKit/f{n}.py" for n in (7, 6, 5, 4, 3)],
                         updated_by="a", root=root)
    result = sp.allowed_evidence(
        "knowledgeos", "gateway", source,
        feature_text="`OperationKit/f0.py` and `OperationKit/f1.py`",
        carried_findings=[{"feature": "gateway", "evidence": "OperationKit/f2.py:1"}],
        root=root, limit=4,
    )
    assert result == ["OperationKit/f0.py", "OperationKit/f1.py", "OperationKit/f2.py", "OperationKit/f7.py"]


def test_allowed_evidence_ignores_a_map_of_another_commit_and_empty_source(repo, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sp.update_source_map("knowledgeos", "gateway", _source(repo, repo["second"]),
                         ["Operations/KnowledgeOS/src/added_later.py"], updated_by="a", root=root)
    assert sp.allowed_evidence("knowledgeos", "gateway", _source(repo), feature_text="", root=root) == []
    assert sp.allowed_evidence("knowledgeos", "gateway", {}, feature_text="`OperationKit/lib.py`", root=root) == []


# ------------------------------------------------------------------ materialize_evidence


def test_materialize_writes_blobs_at_the_pinned_commit_not_the_working_tree(repo, tmp_path: Path) -> None:
    (repo["path"] / "Operations/KnowledgeOS/src/gateway.py").write_text("DIRTY WORKING TREE\n")
    dest = tmp_path / "workspace" / "source"
    written = sp.materialize_evidence(
        _source(repo), ["Operations/KnowledgeOS/src/gateway.py", "OperationKit/lib.py", "Operations/KnowledgeOS/tool.sh"], dest,
    )
    assert written == ["Operations/KnowledgeOS/src/gateway.py", "OperationKit/lib.py", "Operations/KnowledgeOS/tool.sh"]
    assert (dest / "Operations/KnowledgeOS/src/gateway.py").read_text() == GATEWAY_V1
    assert (dest / "OperationKit/lib.py").read_text() == "LIB = 1\n"
    assert sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()) == sorted(written)


def test_materialize_pins_the_commit_even_when_head_has_moved_on(repo, tmp_path: Path) -> None:
    dest = tmp_path / "source"
    sp.materialize_evidence(_source(repo, repo["second"]), ["Operations/KnowledgeOS/src/gateway.py"], dest)
    assert (dest / "Operations/KnowledgeOS/src/gateway.py").read_text() == GATEWAY_V2
    other = tmp_path / "source1"
    sp.materialize_evidence(_source(repo), ["Operations/KnowledgeOS/src/gateway.py"], other)
    assert (other / "Operations/KnowledgeOS/src/gateway.py").read_text() == GATEWAY_V1


def test_materialize_skips_symlinks_submodules_directories_and_absent_files(repo, tmp_path: Path) -> None:
    dest = tmp_path / "source"
    written = sp.materialize_evidence(
        _source(repo),
        [
            "Operations/KnowledgeOS/link.py",            # symlink at the commit
            "Operations/KnowledgeOS/sub",                # submodule gitlink
            "Operations/KnowledgeOS/src",                # directory
            "Operations/KnowledgeOS/src/added_later.py", # not at the commit
            "Operations/KnowledgeOS/README.md",
        ],
        dest,
    )
    assert written == ["Operations/KnowledgeOS/README.md"]
    assert sorted(p.name for p in dest.rglob("*")) == ["KnowledgeOS", "Operations", "README.md"]


@pytest.mark.parametrize(
    "bad",
    ["../target/OperationKit/lib.py", "OperationKit/../Other/secret.py", "/etc/passwd", "", "OperationKit\\lib.py",
     "Other/secret.py", "Makefile"],
)
def test_materialize_refuses_unsafe_or_out_of_scope_paths_without_writing(repo, tmp_path: Path, bad) -> None:
    dest = tmp_path / "source"
    with pytest.raises(ValueError, match="unsafe evidence path|outside source.paths"):
        sp.materialize_evidence(_source(repo), ["OperationKit/lib.py", bad], dest)
    assert not dest.exists() or not any(dest.rglob("*"))


def test_materialize_never_writes_through_a_symlink_in_the_destination(repo, tmp_path: Path) -> None:
    dest = tmp_path / "source"
    outside = tmp_path / "outside"
    outside.mkdir()
    dest.mkdir()
    (dest / "OperationKit").symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        sp.materialize_evidence(_source(repo), ["OperationKit/lib.py"], dest)
    assert list(outside.iterdir()) == []

    clean = tmp_path / "clean"
    (clean / "OperationKit").mkdir(parents=True)
    (clean / "OperationKit" / "lib.py").symlink_to(outside / "target.txt")
    with pytest.raises(OSError):
        sp.materialize_evidence(_source(repo), ["OperationKit/lib.py"], clean)
    assert not (outside / "target.txt").exists()


def test_materialize_of_nothing_creates_an_empty_destination(repo, tmp_path: Path) -> None:
    dest = tmp_path / "source"
    assert sp.materialize_evidence(_source(repo), [], dest) == []
    assert dest.is_dir() and not any(dest.iterdir())
