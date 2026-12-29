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
    template = root / bs.TRUST_TEMPLATE
    template.parent.mkdir(parents=True)
    shutil.copy(bs.repo_root() / bs.TRUST_TEMPLATE, template)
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
                                         "steeringMode", "defaultProjectTrust", "trust.json", "auth.json", "launcher"))
    assert not agent.exists() and not bin_dir.exists()

    agent.mkdir()
    settings = agent / "settings.json"
    existing = {"defaultModel": "old-model", "compaction": {"reserveTokens": 123}, "quietStartup": True}
    settings.write_text(json.dumps(existing))
    trust = agent / "trust.json"
    trust.write_text(json.dumps({"/other": False, str(root): False}))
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
    assert json.loads(trust.read_text()) == {
        "/other": False, str(root): True, str(root / "Tmp/worktrees/External"): False,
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

    window = root / ".agents/skills/investigation-window/SKILL.md"
    window.parent.mkdir(parents=True)
    window.touch()

    hc = bin_dir / "hc"
    hc.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_HC_LOG"])
args = sys.argv[1:]
if args[0] == "ls":
    print(json.dumps({"terminals": [{"name": "demo.furnace", "state": "live"}, {"name": "other", "state": "live"}, {"agent": "zsh"}]}))
elif args[0] == "get":
    if args[1] == "demo.blacksmith" and log.exists():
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
    subprocess.run([launcher, "demo", "up"], cwd=project, check=True)
    run, wait = [json.loads(line) for line in log.read_text().splitlines()]
    assert run[:9] == ["run", "--bg", "--no-parent", "--no-notify", "--name", "demo.blacksmith", "--cwd", str(project), "--"]
    assert run[10] == "-ic"
    manual = agent / "hc-skill.md"
    assert manual.read_text() == "test manual\n"
    expected_skills = [part for name in names for part in ("--skill", str(skills / name / "SKILL.md"))]
    assert shlex.split(run[11]) == [
        "exec", "env", "TZ=Asia/Seoul", "PF_PROJECT=demo", f"PF_SPECS={root / 'Vaults/Specs'}",
        f"PF_PYTHON={root / 'Runtimes/productforge/.venv/bin/python'}", "pi", "--agent-dir", str(agent),
        "--session-dir", str(root / "States/Operations/productforge/blacksmith/sessions/demo"), "-c",
        "--no-context-files", "--no-prompt-templates", "--no-themes", "--no-mcp", "--no-skills",
        *expected_skills, "--skill", str(window), "-e", str(director / "guard.ts"), "--append-system-prompt", str(director / "SOUL.md"),
        "--append-system-prompt", str(skills / "productforge-mode/SKILL.md"), "--append-system-prompt", str(manual),
        "--append-system-prompt", "Your project (`PROJECT`) is `demo`. This session never works on another project.",
    ]
    assert wait == ["wait", "demo.blacksmith", "--timeout", "60"]
    status = subprocess.run([launcher, "demo", "status"], cwd=project, check=True, capture_output=True, text=True)
    assert f"demo.blacksmith: live at test, checkout {project}" in status.stdout
    refused = subprocess.run([launcher, "demo", "up"], cwd=other, capture_output=True, text=True)
    assert refused.returncode == 1 and "To switch checkouts" in refused.stderr
    subprocess.run([launcher, "demo"], cwd=project, check=True)
    assert [json.loads(line) for line in log.read_text().splitlines()] == [run, wait, ["attach", "demo.blacksmith"]]
    listed = subprocess.run([launcher], cwd=project, check=True, capture_output=True, text=True)
    assert listed.stdout == "demo.furnace: live\n"
    assert subprocess.run([launcher, "demo", "attach", "typo"], cwd=project, capture_output=True).returncode == 2
    for bad in ("up", "main", "Demo", "a-project-id-longer-than-21"):
        assert subprocess.run([launcher, bad], cwd=project, capture_output=True).returncode == 2


def test_guard_tool_calls(tmp_path: Path) -> None:
    node = shutil.which("node")
    version = subprocess.check_output([node, "--version"], text=True).strip() if node else "not found"
    if not node or int(version.split(".")[0][1:]) < 23:
        pytest.skip(f"blacksmith guard not tested: put Node 23+ on PATH (node: {version})")
    guard = bs.repo_root() / bs.SOURCE_DIR / "guard.ts"
    subprocess.run([node, "--input-type=module", "-", guard.as_uri()], cwd=tmp_path, check=True, text=True, input=r'''
import assert from "node:assert/strict";
import { resolve } from "node:path";
const { default: guard } = await import(process.argv[2]);
let hook;
guard({ on(event, callback) { if (event === "tool_call") hook = callback; } });
const invoke = (toolName, input, confirm) => hook({ toolName, input }, {
  cwd: process.cwd(), hasUI: !!confirm, ui: { confirm },
});
const bash = (command, confirm) => invoke("bash", { command }, confirm);
const mustNotPrompt = () => assert.fail("hard blocks and safe commands must not prompt");
const layouts = [
  "Vaults/Specs/demo",
  "Tmp/worktrees/Vaults/Specs/demo/demo",
  "Tmp/worktrees/Vaults/Specs/wt/demo/F1-c2/demo",
];
for (const layout of layouts) {
  for (const path of [`${layout}/spec/Outline.md`, resolve(layout, "spec/a b.md")]) {
    for (const tool of ["edit", "write"]) assert.equal((await invoke(tool, { path })).block, true, path);
    for (const redirect of [">>", ">&", "&>", "&>>"]) {
      const command = `echo probe ${redirect}'${path}'`;
      assert.match((await bash(command, mustNotPrompt)).reason, /writes to/, command);
    }
    assert.equal(await invoke("read", { path }), undefined, path);
  }
  for (const record of ["brief.md", "directions/D-1.md", "questions/Q-1.md", "decisions/ADR-1.md", "STATUS.md"]) {
    const path = `${layout}/${record}`;
    for (const tool of ["edit", "write"]) assert.equal(await invoke(tool, { path }), undefined, path);
    assert.equal(await bash(`echo probe > '${path}'`, mustNotPrompt), undefined, path);
  }
}
for (const path of ["@Vaults/Specs/demo/../demo/spec/change.md",
  "/example/Operations/ProductForge/.agents/skills/name/SKILL.md", "Operations/ProductForge/director/blacksmith/SOUL.md"])
  for (const tool of ["edit", "write"]) assert.equal((await invoke(tool, { path })).block, true, path);

const project = layouts[1];
const spec = `${project}/spec/Outline.md`;
for (const command of [
  "git add -A", "git add --all", "git add -- .", "git -C project add ./",
  "git add -u", "git add --update", "git add *", "git add :/", "git add -- :/",
  "git commit -a", "git commit --all", "git commit -am 'update'",
  "git push --force origin HEAD", "git push -f origin HEAD", "git push --force-with-lease=main:abc",
  "git push origin +src:dst", "gh pr merge 10", "gh -R owner/repo pr merge 10",
  "git push origin \\\n --force", "gh pr \\\r\n merge 10",
  "env git push -f", "timeout 60 git push -f", "FOO=x git push -f",
  "if true; then git push -f; fi", "for i in 1; do git add -A; done",
  "{ git add -A; }", "(git add -A)", "true; git add -A", "true && git add -A",
  "false || git add -A", "echo foo | gh pr merge 10",
]) assert.equal((await bash(command, mustNotPrompt)).block, true, command);
for (const command of [
  'printf probe > "$PW/$PROJECT/spec/x"', 'touch "${TW}/${PROJECT}/spec/x"',
  'cp note "$PW/spec/x"', 'rm -rf "$PW/spec"',
  'cd "$PW/$PROJECT" && tee spec/Outline.md', 'git -C "$PW/$PROJECT" restore -- spec/Outline.md',
  `cd ${project} && echo probe | tee -a spec/extra.md`,
  `sed -i.bak 's/a/b/' ${spec}`, `perl -pi -e 's/a/b/' ${spec}`,
  `touch ${spec}`, `truncate -s 0 ${spec}`, `ln -s note ${spec}`, `rsync note ${spec}`,
  `cp note ${spec} 2>/dev/null`, `cp -t ${project}/spec note`,
  `mv ${spec} note`, `mv note ${spec}`, `rm -rf ${project}/spec`, `dd if=note of=${spec}`,
  `git checkout HEAD -- ${spec}`, `git restore ${spec}`, `git rm ${spec}`, `git mv note ${spec}`,
  `git -C ${project} restore -- spec/Outline.md`, 'git -C "$PW" checkout -- "$PW/$PROJECT/spec/x"',
  `rm -r scratch; touch ${spec}`, `sudo rm -rf ${project}/spec`,
  `if false; then true; else touch ${spec}; fi`, `time touch ${spec}`, `nohup touch ${spec}`,
  `echo probe 2>&1 > ${spec}`,
  "sed -i.bak 's/a/b/' Operations/ProductForge/director/blacksmith/SOUL.md",
  "cp note Operations/ProductForge/.agents/skills/new.md",
]) assert.match((await bash(command, mustNotPrompt)).reason, /writes to/, command);
for (const command of [
  "git add -- spec/readme.md", "git push origin HEAD", "gh pr view 10",
  "git commit -m 'do not force-push or merge'", "echo 'git push --force'", "echo sudo rm -rf",
  `cp ${spec} note`, `rsync ${spec} note`, `grep -n sample ${spec}`, `echo '>${spec}'`,
  'touch "$PW/$PROJECT/STATUS.md"', "rm -f scratch", "git clean -n", "git restore note",
  "dd if=note", "chmod 600 scratch",
  `echo probe >& ${project}/STATUS.md`, `echo probe &> ${project}/STATUS.md`,
  `echo probe &>> ${project}/STATUS.md`, `cd ${project}/spec; echo probe 2>&1 >&-`,
]) assert.equal(await bash(command, mustNotPrompt), undefined, command);
assert.equal(await invoke("write", { path: "Vaults/Specs/demo/specify/note.md" }), undefined);

for (const command of [
  "rm -r scratch", "rm -rf scratch", "rm -fr scratch", "env rm --recursive scratch",
  "if false; then true; else rm -rf scratch; fi", "time rm -rf scratch", "nohup rm -rf scratch",
  "git reset --hard", "git clean -dfx", "git clean --force", "git push --delete origin branch",
  "git push origin :refs/heads/branch", "git branch -D branch", "git checkout -- .", "git restore .",
  "sudo true", "/usr/bin/sudo true", "chmod -fR 777 scratch", "chown -R nobody scratch", "dd if=note of=scratch",
  "mkfs /dev/example", "mkfs.ext4 /dev/example",
]) {
  assert.match((await bash(command)).reason, /no UI for confirmation/, command);
  for (const approved of [false, true]) {
    let prompts = 0;
    const result = await bash(command, async (title, text) => {
      prompts++;
      assert.match(title, /Allow dangerous command/);
      assert.equal(text, command);
      return approved;
    });
    assert.equal(prompts, 1, command);
    if (approved) assert.equal(result, undefined, command);
    else assert.match(result.reason, /not approved/, command);
  }
}
''')


def test_guard_adds_the_current_terms_and_freezes_without_them(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "--version"], text=True).strip().split(".")[0][1:]) < 23:
        pytest.skip("blacksmith guard not tested: put Node 23+ on PATH")
    import sys
    from spec_tree import TERMS

    specs = tmp_path / "Specs"
    demo = specs / "demo"

    def git(*args):
        subprocess.run(["git", "-C", str(specs), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       check=True, capture_output=True)

    def commit(name, text):
        path = demo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git("add", "--", f"demo/{name}")
        git("commit", "-m", name)

    def turn(**env):
        """One turn: the prompt it gets, then the reasons that refuse a write, a commit, a dispatch and a read."""
        out = subprocess.run([node, "--input-type=module", "-", (bs.repo_root() / bs.SOURCE_DIR / "guard.ts").as_uri()],
                             cwd=tmp_path, check=True, text=True, capture_output=True,
                             env={**os.environ, "PF_PROJECT": "demo", "PF_SPECS": str(specs),
                                  "PF_PYTHON": sys.executable,
                                  "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"), **env}, input=r"""
const { default: guard } = await import(process.argv[2]);
const hooks = {};
guard({ on(event, callback) { hooks[event] = callback; } });
const started = await hooks.before_agent_start({ systemPrompt: "BASE" }, {});
const call = async (toolName, input) => (await hooks.tool_call({ toolName, input }, { cwd: process.cwd() }))?.reason;
console.log(JSON.stringify([started?.systemPrompt, await call("write", { path: "brief.md" }),
  await call("bash", { command: "echo x > STATUS.md" }), await call("bash", { command: "git commit -m x" }),
  await call("bash", { command: '"$PY" -m productforge.work start "$WORK_ID"' }),
  await call("bash", { command: "git log 2>/dev/null" })]));
""").stdout
        return json.loads(out)

    specs.mkdir()
    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "start")
    assert turn() == [None] * 6  # no project branch yet
    git("checkout", "-b", "demo")
    metadata = "recorded_by: blacksmith\ndate: 2026-12-06T00:00:00Z\n---\n## User words\n확인\n\n## Directives\n- D1: 확인\n"
    commit("directions/D-1.md", "---\nkind: outline_revise\nstatus: draft\n" + metadata)
    assert turn() == [None] * 6  # nothing is approved yet
    commit("directions/D-2.md", "---\nkind: outline_approve\nstatus: confirmed\n" + metadata)
    prompt, *refused, read = turn()
    assert prompt.startswith("BASE") and "용어.md" in prompt and read is None
    assert len(refused) == 4 and all("용어.md" in reason for reason in refused)
    commit("spec/용어.md", "# 용어\n깨진 표\n")
    assert "용어.md" in turn()[1]
    commit("spec/용어.md", TERMS + "\n첫 번째\n")
    prompt, *rest = turn()
    assert prompt.startswith("BASE") and prompt.endswith("첫 번째") and rest == [None] * 5
    commit("spec/용어.md", TERMS + "\n두 번째\n")
    assert turn()[0].endswith("두 번째")  # read again every turn, from the project branch
    git("checkout", "main")
    assert turn()[0].endswith("두 번째")
    assert "launcher" in turn(PF_PROJECT="")[1]


def test_skill_front_matter_parses_as_yaml() -> None:
    """pi drops a skill whose front matter is not valid YAML (for example an unquoted ': ')."""
    yaml = pytest.importorskip("yaml")
    root = Path(__file__).resolve().parents[1]
    files = sorted((root / ".agents/skills").glob("*/SKILL.md")) + sorted((root / "worker-skills").glob("*/SKILL.md"))
    assert files
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert text.startswith("---\n"), file
        meta = yaml.safe_load(text[4:text.index("\n---", 4)])
        assert isinstance(meta, dict), file
        assert meta.get("name") == file.parent.name, file
        assert isinstance(meta.get("description"), str) and meta["description"].strip(), file
