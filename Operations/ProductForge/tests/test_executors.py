"""Tests for the executor registry: harnesses, role assignments and skill binding."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from productforge import executors as ex
from productforge.config import operation_root


def test_owner_assignment_is_registered() -> None:
    reg = ex.load_registry()
    expected = {
        "spec_draft_full": ["antigravity:neon:xhigh"],
        "spec_feature_fixer": ["pi:gpt-6.2-sol:high"],
        "spec_issue_review": ["claude:sonnet-5.5:high"],
        "spec_macro_review": ["claude:opus-5.5:high"],
        "build_light": ["antigravity:hydrogen:high"],
        "build_standard": ["antigravity:neon:medium", "pi:gpt-6.2-sol:high"],
        "build_complex": ["antigravity:neon:xhigh", "pi:gpt-6.2-sol:xhigh"],
        "build_review_light": ["claude:sonnet-5.5:high"],
        "build_review_complex": ["claude:opus-5.5:high"],
    }
    assert {name: [e.ref for e in role.executors] for name, role in reg.roles.items()} == expected
    assert "dialogue" not in reg.roles
    assert "spec_draft_detail" not in reg.roles and "spec_issue_finder" not in reg.roles
    assert not (reg.skills_root / "pf-dialogue").exists()
    assert all("pf-dialogue" not in role.use and "pf-dialogue" not in role.deny for role in reg.roles.values())
    assert {name for name, role in reg.roles.items() if role.dispatch} == {
        "build_light", "build_standard", "build_complex"}
    system1 = ex.api_role("system1", reg)
    assert (system1.api, system1.model, system1.credential) == (
        "typesafe", "jev-1.14.0", "States/Operations/productforge/typesafe.json")


def test_argv_per_harness(tmp_path: Path) -> None:
    pi = ex.resolve("spec_feature_fixer", root=tmp_path)
    assert pi.argv == (
        "pi", "--agent-dir", str(tmp_path / "Runtimes/productforge/harness/pi"), "--no-skills",
        "--no-prompt-templates", "--no-extensions", "--no-context-files", "--append-system-prompt",
        str(tmp_path / "Runtimes/productforge/harness/briefs/spec_feature_fixer.md"),
        "--model", "openai-codex/gpt-6.2-sol", "--thinking", "high",
    )
    review = ex.resolve("build_review_light", root=tmp_path)
    assert review.argv[-4:] == ("--model", "claude-sonnet-5-5", "--effort", "high")
    assert "--strict-mcp-config" in review.argv and "Bash,Read,Edit,Write,Glob,Grep" in review.argv
    agy = ex.resolve("build_light", root=tmp_path)
    assert agy.argv == ("agy", "--model", "gemini-4-hydrogen-high", "--agent", "pf-build-light",
                        "--dangerously-skip-permissions")
    assert ex.resolve("build_standard", "pi", root=tmp_path).executor == "pi:gpt-6.2-sol:high"
    assert ex.resolve("build_complex", "pi", root=tmp_path).argv[-3:] == (
        "openai-codex/gpt-6.2-sol", "--thinking", "xhigh")
    claude = ex.resolve("spec_macro_review", root=tmp_path)
    assert claude.argv[:3] == ("claude", "--dangerously-skip-permissions", "--disable-slash-commands")
    assert claude.argv[claude.argv.index("--append-system-prompt-file") + 1].endswith("briefs/spec_macro_review.md")
    assert claude.argv[-4:] == ("--model", "claude-opus-5-5", "--effort", "high")
    with pytest.raises(KeyError, match="no 'claude' executor"):
        ex.resolve("build_standard", "claude", root=tmp_path)
    with pytest.raises(RuntimeError, match="uses an API"):
        ex.resolve("system1", root=tmp_path)
    with pytest.raises(KeyError):
        ex.resolve("unknown_role", root=tmp_path)


def test_brief_binds_used_skills_and_lists_denied_ones() -> None:
    reg = ex.load_registry()
    brief = ex.render_brief(reg, "build_standard")
    assert brief.startswith("# ProductForge role `build_standard`")
    assert "## Skill `pf-worker`" in brief and "## Skill `pf-build-implement`" in brief
    assert "### ProductForge worker contract" in brief  # skill headings demoted under the role
    assert "name: pf-worker" not in brief  # frontmatter stripped
    denied = brief.split("## Prohibited skills", 1)[1]
    for name in ("`branch-flow`", "`productforge-*`", "`herdr-core`", "`pf-build-review`", "`pf-spec-*`"):
        assert name in denied
    assert "pf-spec-author" not in ex.render_brief(reg, "build_light").split("## Prohibited")[0]
    author_brief = ex.render_brief(reg, "spec_draft_full")
    for token in ("outline", "detail", "fix", "REQ-<n>", "AC-<n>-<m>", "Verify:", "outline_proposals"):
        assert token in author_brief
    assert "pf-dialogue" not in author_brief
    macro_brief = ex.render_brief(reg, "spec_macro_review")
    assert "level" in macro_brief and "feature" in macro_brief and "pf-dialogue" not in macro_brief


def test_harness_files_are_rendered_and_materialized(tmp_path: Path) -> None:
    reg = ex.load_registry()
    launch = ex.resolve("build_light", registry=reg, root=tmp_path)
    paths = [path for path, _, _ in launch.files]
    assert paths[0] == tmp_path / "Runtimes/productforge/harness/briefs/build_light.md"
    agent_path, agent_text, _ = launch.files[1]
    assert agent_path == Path.home() / ".gemini/config/agents/pf-build-light.md"
    assert agent_text.startswith("---\nname: pf-build-light\n")
    assert "excludeDefaultComponents: true" in agent_text
    assert "# ProductForge role `build_light`" in agent_text

    pi = ex.resolve("spec_feature_fixer", registry=reg, root=tmp_path)
    target = tmp_path / "auth.json"
    target.write_text("{}")
    pi = ex.Launch(pi.role, pi.executor, pi.argv, pi.files, ((pi.links[0][0], target),))
    assert ex.drift(pi)
    changed = ex.materialize(pi)
    assert set(changed) == {path for path, _, _ in pi.files} | {pi.links[0][0]}
    settings = json.loads((tmp_path / "Runtimes/productforge/harness/pi/settings.json").read_text())
    assert settings["defaultProjectTrust"] == "never"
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


def _copy_registry(tmp_path: Path) -> tuple[Path, dict]:
    op = tmp_path / "op"
    shutil.copytree(operation_root() / "config", op / "config")
    shutil.copytree(operation_root() / "worker-skills", op / "worker-skills")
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
    raw["roles"]["build_standard"]["executors"] = ["pi:gpt-6.3-sol:high", "newcli:nova:high"]
    _write(op, raw)
    reg = ex.load_registry(op_root=op)
    assert ex.resolve("build_standard", registry=reg, root=tmp_path).argv[-3:] == (
        "openai-codex/gpt-6.3-sol", "--thinking", "high")
    argv = ex.resolve("build_standard", "newcli", registry=reg, root=tmp_path).argv
    assert argv[:5] == ("newcli", "--model", "nova-2", "--reasoning", "high")


@pytest.mark.parametrize("mutate,message", [
    (lambda r: r["roles"]["build_light"].update(executors=["antigravity:neon"]), "is not <harness>"),
    (lambda r: r["roles"]["build_light"].update(executors=["nocli:neon:high"]), "unknown harness"),
    (lambda r: r["roles"]["build_light"].update(executors=["antigravity:argon:high"]), "no model alias"),
    (lambda r: r["roles"]["build_light"].update(executors=["antigravity:neon:max"]), "no effort"),
    (lambda r: r["roles"]["build_light"]["skills"].update(use=["pf-missing"]), "missing worker-skills/pf-missing"),
    (lambda r: r["roles"]["build_light"]["skills"].update(deny=["pf-build-*"]), "both used and denied"),
    (lambda r: r["roles"]["build_light"]["skills"].update(deny=["@nogroup"]), "unknown group"),
    (lambda r: r["harnesses"]["pi"]["argv"].append("{secret}"), "unknown placeholder"),
    (lambda r: r["harnesses"]["pi"]["files"][0].update(template="config/harness/none.json"), "missing"),
    (lambda r: r["roles"]["system1"].update(credential="/tmp/key.json"), "repository-relative"),
    (lambda r: r["roles"]["system1"].update(model=None), "need model and credential"),
    (lambda r: r["roles"]["build_light"].update(dispatch="yes"), "expected a boolean"),
])
def test_invalid_registries_are_refused(tmp_path: Path, mutate, message: str) -> None:
    op, raw = _copy_registry(tmp_path)
    mutate(raw)
    _write(op, raw)
    with pytest.raises(ex.RegistryError, match=message):
        ex.load_registry(op_root=op)


def test_cli_check_reports_roles(capsys) -> None:
    code = ex.main(["check"])
    out = capsys.readouterr().out
    assert "build_standard: antigravity:neon:medium, pi:gpt-6.2-sol:high | use pf-worker, pf-build-implement" in out
    assert "spec_draft_full: antigravity:neon:xhigh | use pf-worker, pf-spec-author" in out
    assert "spec_macro_review: claude:opus-5.5:high | use pf-worker, pf-spec-macro-review" in out
    assert "dialogue" not in out
    assert "system1: typesafe jev-1.14.0" in out
    assert code in (0, 1)  # 1 only reports drift of installed files on this host


def test_task_reviewer_follows_task_difficulty() -> None:
    from productforge.build_activities import task_reviewer
    reg = ex.load_registry()
    assert task_reviewer({"executor": "build_complex"}) == "build_review_complex"
    for role in ("build_light", "build_standard"):
        assert task_reviewer({"executor": role}) == "build_review_light"
    assert {task_reviewer({"executor": r}) for r in reg.roles if reg.roles[r].dispatch} <= set(reg.roles)


def test_provider_slots_and_sandbox_profiles_are_registered() -> None:
    reg = ex.load_registry()
    assert {name: h.max_panes for name, h in reg.harnesses.items()} == {"antigravity": 4, "pi": 8, "claude": 8}
    for name, harness in reg.harnesses.items():
        profile = harness.sandbox
        assert profile is not None and profile.supported and profile.status == "pty", name
        assert all(not bind.rw or bind.why for bind in profile.binds)
    assert "--no-context-files" in reg.harnesses["pi"].argv
    # the build roles are untouched by the spec role changes
    assert reg.roles["build_standard"].executors[0].ref == "antigravity:neon:medium"
    assert reg.roles["spec_feature_fixer"].use == ("pf-worker", "pf-spec-issues")
    assert reg.roles["spec_draft_full"].executors[0].ref == "antigravity:neon:xhigh"


def test_sandbox_launch_is_rooted_in_the_private_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    pi = ex.resolve("spec_feature_fixer", sandbox_home=home)
    assert pi.sandbox_home == home and pi.harness == "pi" and pi.max_panes == 8
    assert pi.argv[pi.argv.index("--agent-dir") + 1] == str(home / ".pi/agent")
    assert pi.argv[pi.argv.index("--append-system-prompt") + 1] == str(home / ".productforge/briefs/spec_feature_fixer.md")
    assert pi.links == ()  # credentials come from the sandbox profile, never a link to the real home
    assert all(path.is_relative_to(home) for path, _, _ in pi.files)
    assert (home / ".pi/agent/settings.json") in {path for path, _, _ in pi.files}
    agy = ex.resolve("spec_draft_full", sandbox_home=home)
    targets = {path for path, _, _ in agy.files}
    assert home / ".gemini/config/agents/pf-spec-draft-full.md" in targets
    assert home / ".gemini/antigravity-cli/cache/onboarding.json" in targets  # sandbox-only state
    assert all(path.is_relative_to(home) for path in targets)
    claude = ex.resolve("spec_issue_review", sandbox_home=home)
    assert home / ".claude/settings.json" in {path for path, _, _ in claude.files}
    # sandbox-only files are not written for ordinary launches
    plain = ex.resolve("spec_issue_review", root=tmp_path)
    assert {path for path, _, _ in plain.files} == {tmp_path / "Runtimes/productforge/harness/briefs/spec_issue_review.md"}
    ex.materialize(pi)
    assert json.loads((home / ".pi/agent/settings.json").read_text())["defaultProjectTrust"] == "never"
    assert ex.drift(pi) == []


def test_unsupported_harness_cannot_resolve_for_a_sandbox(tmp_path: Path) -> None:
    op, raw = _copy_registry(tmp_path)
    raw["harnesses"]["claude"]["sandbox"] = {"supported": False, "reason": "needs a daemon socket"}
    _write(op, raw)
    reg = ex.load_registry(op_root=op)
    with pytest.raises(RuntimeError, match="needs a daemon socket"):
        ex.resolve("spec_issue_review", registry=reg, sandbox_home=tmp_path / "h")
    raw["harnesses"]["claude"].pop("sandbox")
    _write(op, raw)
    with pytest.raises(RuntimeError, match="no sandbox profile"):
        ex.resolve("spec_issue_review", registry=ex.load_registry(op_root=op), sandbox_home=tmp_path / "h")


@pytest.mark.parametrize("mutate,message", [
    (lambda r: r["harnesses"]["pi"].update(max_panes=-1), "max_panes"),
    (lambda r: r["harnesses"]["pi"].update(max_panes="8"), "max_panes"),
    (lambda r: r["harnesses"]["claude"]["sandbox"].update(supported="yes"), "supported: expected a boolean"),
    (lambda r: r["harnesses"]["claude"]["sandbox"].update(supported=False, reason=""), "needs the reason"),
    (lambda r: r["harnesses"]["claude"]["sandbox"].update(extra=1), "unknown key"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["binds"].append({"src": "~/x", "rw": True}), "needs a why"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["binds"].append({"src": "relative/path"}), "must start with ~ or /"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["binds"].append({"src": "/a", "dst": "/../b"}), "must start with"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["binds"].append({"src": "/a", "bogus": 1}), "unknown key"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["env"].update(HC_TERMINAL_ID="t1"), "scrubbed"),
    (lambda r: r["harnesses"]["claude"]["sandbox"]["env"].update(GITHUB_TOKEN="x"), "scrubbed"),
    (lambda r: r["harnesses"]["claude"]["sandbox"].update(status="socket"), "status"),
    (lambda r: r["harnesses"]["claude"]["sandbox"].update(path=["bin"]), "must start with"),
    (lambda r: r["harnesses"]["pi"]["sandbox"].pop("home"), "required because the harness argv uses"),
    (lambda r: r["harnesses"]["claude"]["files"][0].update(sandbox_only="yes"), "sandbox_only"),
])
def test_invalid_sandbox_profiles_are_refused(tmp_path: Path, mutate, message: str) -> None:
    op, raw = _copy_registry(tmp_path)
    mutate(raw)
    _write(op, raw)
    with pytest.raises(ex.RegistryError, match=message):
        ex.load_registry(op_root=op)
