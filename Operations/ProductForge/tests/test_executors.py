"""Tests for the executor registry: harnesses, role assignments and skill binding."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from operationkit import models

from productforge import executors as ex
from productforge.config import operation_root


def test_owner_assignment_is_registered() -> None:
    reg = ex.load_registry()
    expected = {
        "spec_draft_full": ["antigravity:helium:high"],
        "spec_feature_fixer": ["pi:gpt-6.2-sol:high"],
        "spec_issue_review": ["claude:sonnet-5.6:high"],
        "spec_macro_review": ["claude:opus-5.6:high"],
        "spec_manager": ["pi:gpt-6.2-sol:high"],
        "build_implement": ["pi:gpt-6.2-sol:high", "claude:opus-5.6:medium", "pi:gpt-6.2-sol:xhigh"],
        "build_manager": ["pi:gpt-6.2-sol:high"],
        "build_integrate": ["pi:gpt-6.2-sol:high"],
        "build_review": ["antigravity:helium:high", "antigravity:helium:xhigh"],
        "build_eval": ["antigravity:neon:xhigh"],
    }
    assert {name: [e.ref for e in role.executors] for name, role in reg.roles.items()} == expected
    assert "dialogue" not in reg.roles
    assert "spec_draft_detail" not in reg.roles and "spec_issue_finder" not in reg.roles
    assert not (reg.skills_root / "pf-dialogue").exists()
    assert not (reg.skills_root / "pf-worker").exists()
    assert all("pf-dialogue" not in role.use and "pf-dialogue" not in role.deny for role in reg.roles.values())
    system1 = ex.api_role("system1", reg)
    assert (system1.api, system1.model, system1.credential) == (
        "typesafe", "jev-1.14.0", "States/Operations/productforge/typesafe.json")


def test_composite_role_has_no_pane_or_brief() -> None:
    reg = ex.load_registry()
    role = reg.composite_roles["spec_feature_loop"]
    assert role.ref == "productforge:spec-feature-loop:v1"
    assert role.internal_roles == ("spec_draft_full", "spec_feature_fixer", "spec_issue_review")
    assert "spec_feature_loop" not in reg.roles
    assert not {"souls", "skills"} & reg.role_entries["spec_feature_loop"].keys()
    with pytest.raises(RuntimeError, match="composite and has no interactive command"):
        ex.resolve("spec_feature_loop", registry=reg)
    assert all(launch.role != "spec_feature_loop" for launch in ex._all_launches(reg))


def test_argv_per_harness(tmp_path: Path) -> None:
    pi = ex.resolve("spec_feature_fixer", root=tmp_path)
    assert pi.argv == (
        "pi", "--agent-dir", str(tmp_path / "Runtimes/productforge/harness/pi"), "--no-skills",
        "--no-prompt-templates", "--no-extensions", "--no-context-files", "--append-system-prompt",
        str(tmp_path / "Runtimes/productforge/harness/briefs/spec_feature_fixer.md"),
        "--model", "openai-codex/gpt-6.2-sol", "--thinking", "high",
    )
    review = ex.resolve("spec_issue_review", root=tmp_path)
    assert review.argv[-4:] == ("--model", "claude-sonnet-5-6", "--effort", "high")
    assert "--strict-mcp-config" in review.argv and "Bash,Read,Edit,Write,Glob,Grep" in review.argv
    agy = ex.resolve("build_review", "antigravity", root=tmp_path)
    assert agy.argv == ("agy", "--model", "gemini-helium-high", "--agent", "pf-build-review",
                        "--dangerously-skip-permissions")
    assert ex.resolve("build_implement", "claude", root=tmp_path).executor == "claude:opus-5.6:medium"
    assert ex.resolve("build_implement", "pi", root=tmp_path).executor == "pi:gpt-6.2-sol:high"
    assert ex.resolve("build_implement", executor_ref="pi:gpt-6.2-sol:xhigh", root=tmp_path).argv[-3:] == (
        "openai-codex/gpt-6.2-sol", "--thinking", "xhigh")
    claude = ex.resolve("spec_macro_review", root=tmp_path)
    assert claude.argv[:3] == ("claude", "--dangerously-skip-permissions", "--disable-slash-commands")
    assert claude.argv[claude.argv.index("--append-system-prompt-file") + 1].endswith("briefs/spec_macro_review.md")
    assert claude.argv[-4:] == ("--model", "claude-opus-5-6", "--effort", "high")
    with pytest.raises(KeyError, match="no 'claude' executor"):
        ex.resolve("build_manager", "claude", root=tmp_path)
    with pytest.raises(RuntimeError, match="uses an API"):
        ex.resolve("system1", root=tmp_path)
    with pytest.raises(KeyError):
        ex.resolve("unknown_role", root=tmp_path)


def test_brief_binds_used_skills_and_lists_denied_ones() -> None:
    reg = ex.load_registry()
    brief = ex.render_brief(reg, "build_implement")
    assert "## Skill `pf-build-implement`" in brief
    assert "name: pf-build-implement" not in brief  # frontmatter stripped
    denied = brief.split("## Prohibited skills", 1)[1]
    for name in ("`branch-flow`", "`productforge-*`", "`herdr-core`", "`pf-build-review`", "`pf-spec-*`"):
        assert name in denied
    assert "pf-spec-author" not in brief.split("## Prohibited")[0]
    author_brief = ex.render_brief(reg, "spec_draft_full")
    assert "## Skill `pf-spec-author`" in author_brief
    assert "### Specification authoring" in author_brief  # skill headings demoted under the role
    for token in ("outline", "detail", "fix", "REQ-<m>", "AC-<m>-<k>", "Verify:", "outline_proposals"):
        assert token in author_brief
    assert "pf-dialogue" not in author_brief
    macro_brief = ex.render_brief(reg, "spec_macro_review")
    assert "level" in macro_brief and "feature" in macro_brief and "pf-dialogue" not in macro_brief


@pytest.mark.parametrize("role,soul,skills", [
    ("spec_draft_full", None, ("pf-spec-author", "pf-spec-graph")),
    ("spec_feature_fixer", None, ("pf-spec-issues", "pf-spec-graph")),
    ("spec_issue_review", None, ("pf-spec-review", "pf-spec-graph")),
    ("spec_macro_review", None, ("pf-spec-macro-review", "pf-spec-graph")),
    ("spec_manager", "spec-manager", ()),
    ("build_implement", "build-implementer", ("pf-build-implement",)),
    ("build_manager", "build-manager", ()),
    ("build_integrate", "build-integrator", ("pf-build-implement",)),
    ("build_review", "build-reviewer", ("pf-build-review",)),
    ("build_eval", "build-evaluator", ()),
])
def test_worker_soul_precedes_the_skill_brief_for_every_role(tmp_path: Path, role, soul, skills) -> None:
    reg = ex.load_registry()
    config = reg.roles[role]
    assert config.use == skills and "pf-worker" not in config.deny
    assert config.souls == ("souls/worker.md",) + ((f"souls/{soul}.md",) if soul else ())
    expected = [(reg.op_root / path).read_text(encoding="utf-8").rstrip("\n") for path in config.souls]
    for executor in config.executors:
        launch = ex.resolve(role, executor_ref=executor.ref, registry=reg, root=tmp_path)
        assert launch.executor == executor.ref
        brief_path, brief, _ = launch.files[0]
        assert brief.startswith("\n\n".join([*expected, f"# ProductForge role `{role}`"]))
        assert brief.count(expected[0]) == 1 and "pf-worker" not in brief
        if launch.harness == "antigravity":
            assert brief.rstrip("\n") in launch.files[1][1]
        else:
            assert str(brief_path) in launch.argv


def test_exact_review_executor_can_select_either_helium_effort(tmp_path: Path) -> None:
    high = ex.resolve("build_review", "antigravity", root=tmp_path)
    assert high.executor == "antigravity:helium:high"
    xhigh = ex.resolve("build_review", executor_ref="antigravity:helium:xhigh", root=tmp_path)
    assert xhigh.executor == "antigravity:helium:xhigh"
    assert xhigh.argv[xhigh.argv.index("--model") + 1] == "gemini-helium-xhigh"
    with pytest.raises(KeyError, match="no matching executor"):
        ex.resolve("build_review", executor_ref="antigravity:neon:xhigh", root=tmp_path)


def test_resolve_admitted_checks_role_membership() -> None:
    ref = "claude:opus-5.6:high"
    bindings = {"build_eval": [ref], "build_review": ["claude:sonnet-5.6:high"]}
    assert ex.resolve_admitted("build_eval", ref, role_bindings=bindings).executor == ref
    with pytest.raises(ex.RegistryError, match="build_review.*no matching executor"):
        ex.resolve_admitted("build_review", ref, role_bindings=bindings)


def test_harness_files_are_rendered_and_materialized(tmp_path: Path) -> None:
    reg = ex.load_registry()
    launch = ex.resolve("build_review", "antigravity", registry=reg, root=tmp_path)
    paths = [path for path, _, _ in launch.files]
    assert paths[0] == tmp_path / "Runtimes/productforge/harness/briefs/build_review.md"
    agent_path, agent_text, _ = launch.files[1]
    assert agent_path == Path.home() / ".gemini/config/agents/pf-build-review.md"
    assert agent_text.startswith("---\nname: pf-build-review\n")
    assert "excludeDefaultComponents: true" in agent_text
    assert "# ProductForge role `build_review`" in agent_text

    pi = ex.resolve("spec_feature_fixer", registry=reg, root=tmp_path)
    target = tmp_path / "auth.json"
    target.write_text("{}")
    pi = ex.Launch(pi.role, pi.executor, pi.argv, pi.files, ((pi.links[0][0], target),))
    assert ex.drift(pi)
    changed = ex.materialize(pi)
    assert set(changed) == {path for path, _, _ in pi.files} | {pi.links[0][0]}
    settings = json.loads((tmp_path / "Runtimes/productforge/harness/pi/settings.json").read_text())
    assert settings["defaultProjectTrust"] == "never"
    trust = json.loads((tmp_path / "Runtimes/productforge/harness/pi/trust.json").read_text())
    assert trust == {str(tmp_path): True, str(tmp_path / "Tmp/worktrees/External"): False}
    assert (tmp_path / "Runtimes/productforge/harness/pi/auth.json").resolve() == target
    assert ex.drift(pi) == [] and ex.materialize(pi) == []

    # pi records its own keys in settings.json; only the template's keys are owned.
    settings_path = tmp_path / "Runtimes/productforge/harness/pi/settings.json"
    settings_path.write_text(json.dumps({**settings, "lastChangelogVersion": "9.9.9", "quietStartup": False}))
    assert ex.drift(pi) == [f"stale {settings_path}"]
    assert ex.materialize(pi) == [settings_path]
    merged = json.loads(settings_path.read_text())
    assert merged["lastChangelogVersion"] == "9.9.9" and merged["quietStartup"] == "header"
    settings_path.write_text(json.dumps({**merged, "lastChangelogVersion": "10.0.0"}))
    assert ex.drift(pi) == [] and ex.materialize(pi) == []

    link = pi.links[0][0]
    link.unlink()
    link.write_text("{}")
    with pytest.raises(RuntimeError, match="refusing to replace"):
        ex.materialize(pi)


def test_agy_launch_folder_is_trusted_by_exact_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    agy = ex.resolve("build_review", "antigravity", root=tmp_path)
    folder = tmp_path / "runs/작업 1"
    folder.mkdir(parents=True)
    settings = tmp_path / ".gemini/antigravity-cli/settings.json"
    assert not ex.trust_workspace(agy, folder) and not settings.parent.exists()

    settings.parent.mkdir(parents=True)
    for unusable in ("not JSON", "[]", '{"trustedWorkspaces": "all"}'):
        settings.write_text(unusable)
        assert not ex.trust_workspace(agy, folder) and settings.read_text() == unusable

    original = {"model": "owner choice", "trustedWorkspaces": [str(tmp_path)]}
    settings.write_text(json.dumps(original))
    assert not ex.trust_workspace(ex.resolve("spec_issue_review", root=tmp_path), folder)
    assert json.loads(settings.read_text()) == original
    assert ex.trust_workspace(agy, folder)
    assert json.loads(settings.read_text()) == {**original, "trustedWorkspaces": [str(tmp_path), str(folder)]}
    assert settings.stat().st_mode & 0o777 == 0o600
    assert not ex.trust_workspace(agy, folder)
    assert list(settings.parent.iterdir()) == [settings]


def _copy_registry(tmp_path: Path) -> tuple[Path, dict]:
    op = tmp_path / "op"
    shutil.copytree(operation_root() / "config", op / "config")
    shutil.copytree(operation_root() / "worker-skills", op / "worker-skills")
    shutil.copytree(operation_root() / "souls", op / "souls")
    return op, json.loads((op / "config/executors.json").read_text())


def _write(op: Path, raw: dict) -> None:
    (op / "config/executors.json").write_text(json.dumps(raw))


def test_new_model_and_harness_are_config_only(tmp_path: Path) -> None:
    op, raw = _copy_registry(tmp_path)
    raw["harnesses"]["pi"]["models"]["gpt-6.3-sol"] = "openai-codex/gpt-6.3-sol"
    raw["harnesses"]["newcli"] = {
        "argv": ["newcli", "--model", "{model}", "--reasoning", "{effort}", "--system", "{brief}"],
        "models": {"nova": "nova-2"}, "efforts": ["high"],
    }
    _write(op, raw)
    path = op / ex.BINDINGS_FILE
    bindings = json.loads(path.read_text())
    bindings["roles"]["build_implement"] = ["pi:gpt-6.3-sol:high", "newcli:nova:high"]
    path.write_text(json.dumps(bindings))
    reg = ex.load_registry(op_root=op)
    assert ex.resolve("build_implement", registry=reg, root=tmp_path).argv[-3:] == (
        "openai-codex/gpt-6.3-sol", "--thinking", "high")
    argv = ex.resolve("build_implement", "newcli", registry=reg, root=tmp_path).argv
    assert argv[:5] == ("newcli", "--model", "nova-2", "--reasoning", "high")


@pytest.mark.parametrize("mutate,message", [
    (lambda r: r["roles"]["build_implement"].update(executors=["antigravity:neon:high"]), "belong in config/role-bindings.json"),
    (lambda r: r["roles"]["build_implement"].update(souls="souls/worker.md"), "list of paths"),
    (lambda r: r["roles"]["build_implement"].update(souls=["souls/missing.md"]), "missing souls/missing.md"),
    (lambda r: r["roles"]["build_implement"].update(souls=["../AGENTS.md"]), "Operation-relative path"),
    (lambda r: r["roles"]["spec_draft_full"].pop("souls"), "must appear exactly once, first"),
    (lambda r: r["roles"]["build_implement"]["souls"].reverse(), "must appear exactly once, first"),
    (lambda r: r["roles"]["spec_draft_full"]["souls"].append("souls/worker.md"), "must appear exactly once, first"),
    (lambda r: r["roles"]["system1"].update(souls=["souls/worker.md"]), "API roles have no executors, skills or SOULs"),
    (lambda r: r["roles"]["build_implement"]["skills"].update(use=["pf-missing"]), "missing worker-skills/pf-missing"),
    (lambda r: r["roles"]["build_implement"]["skills"].update(deny=["pf-build-*"]), "both used and denied"),
    (lambda r: r["roles"]["build_implement"]["skills"].update(deny=["@nogroup"]), "unknown group"),
    (lambda r: r["harnesses"]["pi"]["argv"].append("{secret}"), "unknown placeholder"),
    (lambda r: r["harnesses"]["pi"]["files"][0].update(template="config/harness/none.json"), "missing"),
    (lambda r: r["roles"]["system1"].update(credential="/tmp/key.json"), "repository-relative"),
    (lambda r: r["roles"]["system1"].update(model=None), "need model and credential"),
    (lambda r: r["roles"]["spec_feature_loop"].update(executors=["pi:gpt-6.2-sol:high"]), "local executor key"),
    (lambda r: r["roles"]["spec_method"].update(executors=["productforge:spec-feature-loop:v1"]), "duplicate local executor key"),
    (lambda r: r["roles"]["spec_method"].update(internal_roles=["spec_draft_full"]), "a local role binds only an executor"),
    (lambda r: r["roles"]["spec_feature_loop"].update(internal_roles=["spec_draft_full"] * 2), "distinct interactive"),
    (lambda r: r["roles"]["spec_feature_loop"].update(internal_roles=["system1"]), "not an interactive role"),
    (lambda r: r["roles"]["spec_feature_loop"].update(internal_roles=["spec_feature_loop"]), "not an interactive role"),
    (lambda r: r["roles"]["spec_feature_loop"].update(souls=[]), "not skills or SOULs"),
])
def test_invalid_registries_are_refused(tmp_path: Path, mutate, message: str) -> None:
    op, raw = _copy_registry(tmp_path)
    mutate(raw)
    _write(op, raw)
    with pytest.raises(ex.RegistryError, match=message):
        ex.load_registry(op_root=op)


@pytest.mark.parametrize("refs,message", [
    (["antigravity:neon"], "invalid executor key"),
    (["nocli:neon:high"], "not admitted"),
    (["antigravity:argon:high"], "not admitted"),
    (["antigravity:neon:max"], "not admitted"),
    (["claude:sonnet-5.6:high"] * 2, "duplicate executor"),
])
def test_invalid_model_bindings_are_refused(tmp_path, refs, message):
    op, _ = _copy_registry(tmp_path)
    path = op / ex.BINDINGS_FILE
    bindings = json.loads(path.read_text())
    bindings["roles"]["build_implement"] = refs
    path.write_text(json.dumps(bindings))
    with pytest.raises(ex.RegistryError, match=message):
        ex.load_registry(op_root=op)


def test_cli_bindings_check_and_atomic_multi_role_set(tmp_path, monkeypatch, capsys):
    op, raw = _copy_registry(tmp_path)
    monkeypatch.setattr(ex, "operation_root", lambda: op)
    path = op / ex.BINDINGS_FILE
    bindings = json.loads(path.read_text())
    bindings["roles"]["build_implement"].remove("claude:opus-5.6:medium")  # BUILD stays on an alias that is not removed
    path.write_text(json.dumps(bindings))
    guide = op / "config/model-guide.md"
    guide.write_text("".join(line for line in guide.read_text().splitlines(keepends=True) if "claude:opus-5.6:medium" not in line))
    before = models.load_bindings(path)
    assert ex.main(["bindings", "check"]) == 0
    assert capsys.readouterr().out.strip() == before.digest

    del raw["harnesses"]["claude"]["models"]["opus-5.6"]
    raw["harnesses"]["claude"]["models"]["new-opus"] = "new-opus"
    _write(op, raw)
    ref = "claude:new-opus:high"
    assert ex.main(["bindings", "set", "build_eval", ref]) == 1
    assert "not admitted" in capsys.readouterr().err
    assert models.load_bindings(path) == before
    assert ex.main(["bindings", "set", "build_eval", ref, "--and", "spec_macro_review", ref,
                    "--and", "spec_draft_full", "claude:new-opus:medium"]) == 0
    after = models.load_bindings(path)
    assert capsys.readouterr().out.strip() == f"{before.digest} -> {after.digest}"
    assert after.roles == {**before.roles, "build_eval": (ref,), "spec_macro_review": (ref,),
                           "spec_draft_full": ("claude:new-opus:medium",)}
    assert ex.main(["bindings", "check"]) == 0


@pytest.mark.parametrize("args,message", [
    (["build_manager", "pi:gpt-6.2-sol:high", "pi:gpt-6.2-sol:xhigh"], "exactly one executor"),
    (["spec_macro_review", "claude:opus-5.6:high", "claude:opus-5.6:xhigh"], "exactly one executor"),
    (["build_eval", "pi:gpt-6.2-sol:high"], "evaluator executors must be disjoint"),
    (["spec_macro_review", "pi:gpt-6.2-sol:high"], "disjoint.*internal roles"),
    (["build_review", "claude:opus-5.6:xhigh"], "not profiled in the guide"),
    (["system1", "pi:gpt-6.2-sol:high"], "unknown model role"),
])
def test_cli_bindings_set_rejects_invalid_policy_without_writing(tmp_path, monkeypatch, capsys, args, message):
    op, _ = _copy_registry(tmp_path)
    monkeypatch.setattr(ex, "operation_root", lambda: op)
    path = op / ex.BINDINGS_FILE
    before = path.read_bytes()
    assert ex.main(["bindings", "set", *args]) == 1
    assert path.read_bytes() == before
    assert re.search(message, capsys.readouterr().err)


def test_cli_check_reports_roles(capsys) -> None:
    code = ex.main(["check"])
    out = capsys.readouterr().out
    assert "build_implement: pi:gpt-6.2-sol:high, claude:opus-5.6:medium, pi:gpt-6.2-sol:xhigh |" in out
    assert "spec_draft_full: antigravity:helium:high | use pf-spec-author, pf-spec-graph" in out
    assert "spec_macro_review: claude:opus-5.6:high | use pf-spec-macro-review, pf-spec-graph" in out
    assert "pf-worker" not in out
    assert "dialogue" not in out
    assert "system1: typesafe jev-1.14.0" in out
    assert code in (0, 1)  # 1 only reports drift of installed files on this host


def test_provider_slots_are_registered() -> None:
    reg = ex.load_registry()
    assert {name: h.max_panes for name, h in reg.harnesses.items()} == {"antigravity": 4, "pi": 8, "claude": 8}
    assert "--no-context-files" in reg.harnesses["pi"].argv
    assert reg.roles["build_implement"].executors[0].ref == "pi:gpt-6.2-sol:high"
    assert reg.roles["spec_feature_fixer"].use == ("pf-spec-issues", "pf-spec-graph")
    assert reg.roles["spec_draft_full"].executors[0].ref == "antigravity:helium:high"


def test_every_launch_uses_the_plain_harness_files_and_links(tmp_path: Path) -> None:
    """Spec and BUILD roles resolve alike: usual home, brief under Runtimes, no extra files."""
    plain = ex.resolve("spec_issue_review", root=tmp_path)
    assert plain.harness == "claude" and plain.max_panes == 8
    assert {path for path, _, _ in plain.files} == {tmp_path / "Runtimes/productforge/harness/briefs/spec_issue_review.md"}
    assert plain.links == ()
    pi = ex.resolve("spec_feature_fixer", root=tmp_path)
    assert pi.argv[pi.argv.index("--agent-dir") + 1] == str(tmp_path / "Runtimes/productforge/harness/pi")
    assert pi.links and pi.links[0][1] == Path.home() / ".pi/agent/auth.json"
    agy = ex.resolve("build_review", "antigravity", root=tmp_path)
    assert {path for path, _, _ in agy.files} == {
        tmp_path / "Runtimes/productforge/harness/briefs/build_review.md",
        Path.home() / ".gemini/config/agents/pf-build-review.md",
    }


@pytest.mark.parametrize("mutate,message", [
    (lambda r: r["harnesses"]["pi"].update(max_panes=-1), "max_panes"),
    (lambda r: r["harnesses"]["pi"].update(max_panes="8"), "max_panes"),
])
def test_invalid_slot_limits_are_refused(tmp_path: Path, mutate, message: str) -> None:
    op, raw = _copy_registry(tmp_path)
    mutate(raw)
    _write(op, raw)
    with pytest.raises(ex.RegistryError, match=message):
        ex.load_registry(op_root=op)
