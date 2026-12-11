"""Blacksmith harness checks using disposable checkouts and agent directories."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from productforge import blacksmith as bs


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch):
    root = tmp_path / "Agent Fabric's checkout"
    source = root / bs.SOURCE_DIR
    shutil.copytree(bs.repo_root() / bs.SOURCE_DIR, source)
    home = tmp_path / "home"
    shared_auth = home / ".pi/agent/auth.json"
    shared_auth.parent.mkdir(parents=True)
    shared_auth.write_text("{}\n")
    monkeypatch.setenv("HOME", str(home))
    return root, shared_auth


def test_check_apply_check(checkout, tmp_path: Path, capsys) -> None:
    root, shared_auth = checkout
    agent = tmp_path / "isolated agent"
    bin_dir = tmp_path / "bin"
    args = ["--af-root", str(root), "--agent-dir", str(agent), "--bin-dir", str(bin_dir)]
    assert bs.main(["check", *args]) == 1
    drift = capsys.readouterr().out
    assert all(name in drift for name in ("defaultProvider", "defaultModel", "defaultThinkingLevel",
                                         "steeringMode", "defaultProjectTrust", "auth.json", "launcher"))
    assert not agent.exists() and not bin_dir.exists()

    agent.mkdir()
    settings = agent / "settings.json"
    existing = {"defaultModel": "old-model", "compaction": {"reserveTokens": 123}, "quietStartup": True}
    settings.write_text(json.dumps(existing))
    old_auth = agent / "auth.json"
    old_auth.symlink_to(agent / "stale.json")
    bin_dir.mkdir()
    launcher = bin_dir / "blacksmith"
    launcher.write_text("old launcher\n")
    assert bs.main(["check", *args]) == 1
    assert settings.read_text() == json.dumps(existing)
    assert old_auth.readlink() == agent / "stale.json"
    assert launcher.read_text() == "old launcher\n"

    assert bs.main(["apply", *args]) == 0
    assert json.loads(settings.read_text()) == {
        **existing, "defaultModel": "gpt-6.2-sol", "defaultProvider": "openai-codex",
        "defaultThinkingLevel": "high", "steeringMode": "one-at-a-time", "defaultProjectTrust": "never",
    }
    assert old_auth.readlink() == shared_auth
    assert shared_auth.read_text() == "{}\n"
    assert launcher.stat().st_mode & 0o777 == 0o755
    assert f"af_root={shlex.quote(str(root))}\n" in launcher.read_text()
    assert f"agent_dir={shlex.quote(str(agent))}\n" in launcher.read_text()
    backup, = (agent / "backups").glob("*/blacksmith")
    assert backup.read_text() == "old launcher\n"
    assert bs.main(["check", *args]) == 0
    assert bs.apply(root, agent_dir=agent, bin_dir=bin_dir) == []
    assert list((agent / "backups").glob("*/blacksmith")) == [backup]


def test_worktree_refused_before_any_writes(tmp_path: Path, capsys) -> None:
    root = tmp_path / "Tmp/worktrees/wt/Operations/ProductForge/test"
    agent = tmp_path / "agent"
    bin_dir = tmp_path / "bin"
    assert bs.main(["apply", "--af-root", str(root), "--agent-dir", str(agent), "--bin-dir", str(bin_dir)]) == 1
    assert "task worktree" in capsys.readouterr().err
    assert not agent.exists() and not bin_dir.exists()


def test_preserves_non_link_auth_and_invalid_settings(checkout, tmp_path: Path) -> None:
    root, _ = checkout
    agent = tmp_path / "agent"
    agent.mkdir()
    auth = agent / "auth.json"
    settings = agent / "settings.json"
    auth.write_text("other credentials")
    settings.write_text("not JSON")
    with pytest.raises(RuntimeError, match="(?s)settings.json:.*not a symlink"):
        bs.apply(root, agent_dir=agent, bin_dir=tmp_path / "bin")
    assert auth.read_text() == "other credentials"
    assert settings.read_text() == "not JSON"
    assert not (tmp_path / "bin").exists()


def test_launcher_contract(checkout, tmp_path: Path, monkeypatch) -> None:
    root, _ = checkout
    agent = tmp_path / "agent"
    bin_dir = tmp_path / "bin"
    project = tmp_path / "project"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    bs.apply(root, agent_dir=agent, bin_dir=bin_dir)
    director = root / bs.SOURCE_DIR
    skills = root / "Operations/ProductForge/.agents/skills"
    names = ("productforge-build", "productforge-interview", "productforge-runtime", "productforge-spec", "spec-git")
    for name in (*names, "productforge-mode"):
        skill = skills / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.touch()

    hc = bin_dir / "hc"
    hc.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_HC_LOG"])
args = sys.argv[1:]
if args[0] == "get":
    if log.exists():
        print(json.dumps({"state": "live", "cwd": os.environ["PROJECT"], "address": "test"}))
elif args == ["--skill"]:
    print("test manual")
else:
    with log.open("a") as f:
        f.write(json.dumps(args) + "\\n")
''')
    hc.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.defpath}")
    monkeypatch.setenv("PROJECT", str(project))
    log = tmp_path / "hc.log"
    monkeypatch.setenv("FAKE_HC_LOG", str(log))
    launcher = str(bin_dir / "blacksmith")
    subprocess.run([launcher, "up"], cwd=project, check=True)
    run, wait = [json.loads(line) for line in log.read_text().splitlines()]
    assert run[:9] == ["run", "--bg", "--no-parent", "--no-notify", "--name", "blacksmith", "--cwd", str(project), "--"]
    assert run[10] == "-ic"
    manual = agent / "hc-skill.md"
    assert manual.read_text() == "test manual\n"
    expected_skills = [part for name in names for part in ("--skill", str(skills / name / "SKILL.md"))]
    assert shlex.split(run[11]) == [
        "exec", "env", "TZ=Asia/Seoul", "pi", "--agent-dir", str(agent),
        "--session-dir", str(root / "States/Operations/productforge/blacksmith/sessions"), "-c",
        "--no-context-files", "--no-prompt-templates", "--no-themes", "--no-mcp", "--no-skills",
        *expected_skills, "-e", str(director / "guard.ts"), "--append-system-prompt", str(director / "SOUL.md"),
        "--append-system-prompt", str(skills / "productforge-mode/SKILL.md"), "--append-system-prompt", str(manual),
    ]
    assert wait == ["wait", "blacksmith", "--timeout", "60"]
    status = subprocess.run([launcher, "status"], cwd=project, check=True, capture_output=True, text=True)
    assert f"blacksmith: live at test, project {project}" in status.stdout
    refused = subprocess.run([launcher, "up"], cwd=other, capture_output=True, text=True)
    assert refused.returncode == 1 and "To switch projects" in refused.stderr
    subprocess.run([launcher], cwd=project, check=True)
    assert [json.loads(line) for line in log.read_text().splitlines()] == [run, wait, ["attach", "blacksmith"]]


def test_guard_tool_calls(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "--version"], text=True).split(".")[0][1:]) < 23:
        pytest.skip("requires Node 23+ for native TypeScript loading")
    guard = bs.repo_root() / bs.SOURCE_DIR / "guard.ts"
    subprocess.run([node, "--input-type=module", "-", guard.as_uri()], cwd=tmp_path, check=True, text=True, input=r'''
import assert from "node:assert/strict";
const { default: guard } = await import(process.argv[2]);
let hook;
guard({ on(event, callback) { assert.equal(event, "tool_call"); hook = callback; } });
const invoke = (toolName, input) => hook({ toolName, input }, { cwd: process.cwd() });
for (const command of [
  "git add -A", "git add --all", "git add -- .", "git -C project add ./",
  "git push --force origin HEAD", "git push -f origin HEAD", "git push --force-with-lease=main:abc",
  "git push origin +src:dst", "gh pr merge 10", "gh -R owner/repo pr merge 10",
  "echo probe >Vaults/Specs/demo/spec/extra.md", "echo probe >> 'Vaults/Specs/demo/spec/a b.md'",
  "cd Vaults/Specs/demo && echo probe | tee -a spec/extra.md",
  "sed -i.bak 's/a/b/' Operations/ProductForge/director/blacksmith/SOUL.md",
  "cp note Operations/ProductForge/.agents/skills/new.md",
  "cp -t Operations/ProductForge/.agents/skills note",
  "mv Vaults/Specs/demo/spec/old.md note", "rm -rf Vaults/Specs/demo/spec",
]) assert.equal(invoke("bash", { command }).block, true, command);
for (const path of ["Vaults/Specs/demo/spec/change.md", "@Vaults/Specs/demo/../demo/spec/change.md",
  "/example/Operations/ProductForge/.agents/skills/name/SKILL.md", "Operations/ProductForge/director/blacksmith/SOUL.md"])
  for (const tool of ["edit", "write"]) assert.equal(invoke(tool, { path }).block, true, path);
for (const command of ["git add -- spec/readme.md", "git push origin HEAD", "gh pr view 10",
  "echo 'git push --force'", "cp Vaults/Specs/demo/spec/old.md note", "echo '>Vaults/Specs/demo/spec/foo'",
  "grep -n sample Vaults/Specs/demo/spec/old.md", "echo probe >Vaults/Specs/demo/brief.md"])
  assert.equal(invoke("bash", { command }), undefined, command);
assert.equal(invoke("write", { path: "Vaults/Specs/demo/specify/note.md" }), undefined);
assert.equal(invoke("read", { path: "Vaults/Specs/demo/spec/index.md" }), undefined);
''')
