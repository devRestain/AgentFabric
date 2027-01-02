"""Every model turn starts with its project's terms in the system instructions, and only that version is adopted."""
import ast
import inspect
import json
import os
from pathlib import Path

import pytest

from productforge import executors as ex, hc_client
from productforge.hc_client import HcClient, make_pane_name, run_interactive_node
from productforge.terms import Terms, none
from spec_tree import TERMS, TERMS_DIGEST

DEMO = Terms("demo", TERMS, TERMS_DIGEST)
NEWER = Terms("demo", TERMS + "- 새 줄\n", "sha256:" + "1" * 64)
OTHER = Terms("other", TERMS, TERMS_DIGEST)
RESULT = {"summary": "작업을 마쳤습니다.", "issues": [], "needs_human": False, "questions": []}


def test_every_caller_passes_terms():
    """`terms` has no default, and each call in the sources names it, directly or through one dict of arguments."""
    assert inspect.signature(run_interactive_node).parameters["terms"].default is inspect.Parameter.empty
    calls = 0
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in sorted(Path(hc_client.__file__).parent.glob("*.py"))}
    # Helpers that take terms from their caller must be called with them too.
    takers = {node.name for tree in trees.values() for node in ast.walk(tree)
              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              and any(arg.arg == "terms" and default is None for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults))}
    assert {"run_interactive_node", "run_worker_task", "run_task_review", "judge_segment"} <= takers
    for path, tree in trees.items():
        shared = {node.targets[0].id for node in ast.walk(tree) if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                  and isinstance(node.targets[0], ast.Name) and any(k.arg == "terms" for k in node.value.keywords)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in takers:
                calls += 1
                assert any(k.arg == "terms" or (k.arg is None and getattr(k.value, "id", "") in shared)
                           for k in node.keywords), f"{path.name}:{node.lineno}: pass terms"
    assert calls >= 20


@pytest.mark.parametrize("ref", ["antigravity", "pi", "claude"])
def test_each_harness_loads_a_brief_of_its_project_and_version(ref, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    role = {"antigravity": "spec_draft_full", "pi": "spec_feature_fixer", "claude": "spec_macro_review"}[ref]
    static = ex.resolve(role, root=tmp_path)
    launches = {terms: ex.resolve(role, root=tmp_path, terms=terms) for terms in (DEMO, NEWER, OTHER)}
    for terms, launch in launches.items():
        assert launch.executor.startswith(f"{ref}:")
        ex.materialize(launch)
        argv = list(launch.argv)
        if ref == "antigravity":  # agy reads the named agent file, which embeds the brief
            loaded = tmp_path / f".gemini/config/agents/{argv[argv.index('--agent') + 1]}.md"
        else:
            option = {"pi": "--append-system-prompt", "claude": "--append-system-prompt-file"}[ref]
            loaded = Path(argv[argv.index(option) + 1])
        content = loaded.read_text(encoding="utf-8")
        assert terms.text.strip() in content and content.count("# 이 프로젝트의 용어") == 1
        assert terms.key in str(loaded)
    paths = [{path for path, *_ in launch.files if DEMO.project in str(path) or OTHER.project in str(path)}
             for launch in launches.values()]
    assert all(paths) and not (paths[0] & paths[1] or paths[0] & paths[2] or paths[1] & paths[2])
    assert "이 프로젝트의 용어" not in static.files[0][1]
    assert "이 프로젝트의 용어" not in ex.resolve(role, root=tmp_path, terms=none("demo")).files[0][1]


@pytest.mark.asyncio
async def test_old_terms_files_go_once_no_live_pane_uses_them(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    old, live, current = (ex.resolve("spec_draft_full", root=tmp_path, terms=terms) for terms in (OTHER, NEWER, DEMO))
    for launch in (old, live):
        ex.materialize(launch)
        os.utime(launch.files[0][0].parent, (0, 0))
    ex.materialize(ex.resolve("spec_draft_full", root=tmp_path))  # the static brief stays

    class Hc(HcClient):
        async def exec_hc(self, *args, **kwargs):
            if args[0] == "ls":
                return 0, json.dumps({"terminals": [{"address": "t1", "state": "live"}, {"address": "t2", "state": "finished"}]}), ""
            assert args[0] == "get" and "t1" in args
            return 0, json.dumps({"address": "t1", "state": "live", "argv": list(live.argv)}), ""

    await Hc().prepare_launch(current, tmp_path)
    briefs = tmp_path / ex.BRIEF_DIR
    assert sorted(path.name for path in briefs.iterdir()) == sorted([DEMO.key, NEWER.key, "spec_draft_full.md"])
    agents = {path.name for path in (tmp_path / ".gemini/config/agents").iterdir()}
    assert agents == {"pf-spec-draft-full.md", f"pf-spec-draft-full-{DEMO.key}.md", f"pf-spec-draft-full-{NEWER.key}.md"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("logged", "argv", "adopted"), [
    (DEMO, (), True), (NEWER, (), False), (None, ("--brief", f"x/{DEMO.key}/r.md"), True), (None, (), False)])
async def test_only_the_same_terms_are_adopted(tmp_path, fake_hc_cls, logged, argv, adopted):
    result = tmp_path / "find_fix_r1.json"
    result.write_text(json.dumps(RESULT, ensure_ascii=False), encoding="utf-8")
    pane = make_pane_name("wf-terms", "find_fix", 1)
    if logged:
        hc_client.append_launch_log(tmp_path / "launches.jsonl", pane=pane, attempt=1, workflow_id="wf-terms", node="find_fix", round_num=1,
                                    role="spec_feature_fixer", command=["pi"], cwd=tmp_path, terms=logged.digest)

    def on_send(hc, name, text):
        assert TERMS.strip() not in text  # never in the task prompt
        result.write_text(json.dumps({**RESULT, "summary": "새 용어로 다시 했습니다."}, ensure_ascii=False), encoding="utf-8")

    hc = fake_hc_cls(initial_pane={"name": pane, "address": "t1", "state": "live", "turn": 1, "argv": list(argv),
                                   "status": {"app": "pi", "state": "idle"}},
                     boot_status={"app": "pi", "state": "idle"}, on_send=on_send)
    out = await run_interactive_node("spec_feature_fixer", "find_fix", "본문", result, workflow_id="wf-terms", round_num=1,
                                     cwd=tmp_path, run_dir=tmp_path, terms=DEMO, hc=hc, trust_settle_delay=0)
    assert (out["summary"] == RESULT["summary"]) == adopted and bool(hc.launched) != adopted
    if not adopted:
        assert hc.killed[0] == pane
        rows = [json.loads(line) for line in (tmp_path / "launches.jsonl").read_text().splitlines()]
        assert rows[-1]["terms"] == DEMO.digest
