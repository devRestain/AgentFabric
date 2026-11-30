"""Offline level/steering/focus prompts and lane-1 provider boundary tests."""

from dataclasses import replace
from pathlib import Path

import pytest

from productforge import activities as a
from productforge.gate import spec_digest
from productforge.models import ChangeActivityInput, MacroReviewActivityInput, SpecRoundInput
from productforge.schemas import validate_node_result
from test_activities import _base_state


def steering(wt: Path) -> None:
    directory = wt / "demo" / "steering"
    directory.mkdir(parents=True)
    for number, level, directive in [(1, 0, "Keep the CLI small"), (2, 1, "Show clear errors")]:
        (directory / f"S-{number}.md").write_text(
            f"---\nlevel: {level}\nnext: advance\nrecorded_by: dialogue\ndate: 2026-12-01T00:00:00Z\n---\n"
            f"## User words\n작게 만들고 오류를 알려줘.\n\n## Directives\n- D1: {directive}\n"
        )


def cr(wt: Path, *, applied: bool = False) -> Path:
    path = wt / "demo" / "changes" / "CR-1.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\nlane: 1\nstatus: " + ("applied" if applied else "open")
        + "\nrequirements: REQ-1\nconfirmed_by: user\n---\n"
        "## Request\n오류를 알려줘.\n\n## Lane\nUser confirmed lane 1.\n\n## Delta\n"
        + ("Added an error message.\n" if applied else "")
    )
    return path


def evidence(applied=True):
    return [{"directive": f"S-{n}/D1", "applied": applied, "note": "Checked the relevant section"} for n in (1, 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize("level,label", [(0, "Skeleton"), (1, "Behavior"), (2, "Acceptance")])
@pytest.mark.parametrize("node", ["draft", "find_issues", "revise", "review"])
async def test_level_prompts_include_all_steering_and_requirement_scope(tmp_path, monkeypatch, level, label, node):
    wt = tmp_path / "wt"
    steering(wt)
    brief = tmp_path / "brief.md"
    brief.write_text("Build a CLI")
    state = _base_state(wt, brief)
    state.update(level=level, requirements=["REQ-7"])
    captured = []

    async def run(**kwargs):
        captured.append(kwargs["prompt"])
        return {"summary": "검토했습니다.", "files": [], "questions": [], "needs_human": False,
                "issues": [], "addressed": [], "verdict": "pass", "findings": [],
                "steering_applied": evidence()}

    monkeypatch.setattr(a, "run_interactive_node", run)
    result = await getattr(a, f"run_{node}")(state, root=tmp_path)
    prompt = captured[0]
    assert f"## Level {level}" in prompt and label in prompt
    assert "REQ-7" in prompt and "preserve all other sections" in prompt
    for item in ("S-1/D1", "S-2/D1", "Keep the CLI small", "Show clear errors", "작게 만들고 오류를 알려줘."):
        assert item in prompt
    if level < 2:
        assert "NOT required" in prompt or "NOT issues" in prompt
        assert "Required Spec Markdown Format (parsed by the readiness gate)" not in prompt
        assert "exit status observable" not in prompt
    else:
        assert "verification methods and edge cases" in prompt
        assert "multiple invocations" in prompt and "exit status observable" in prompt
    if node == "review":
        assert result["verdict"] == "pass"


def test_level_default_and_false_steering_schema():
    assert SpecRoundInput("demo", "task", "/wt", "/brief").level == 2
    result = validate_node_result("review", {
        "summary": "방향을 적용하지 않았습니다.", "verdict": "pass", "findings": [],
        "needs_human": False, "steering_applied": evidence(False),
    })
    assert result["verdict"] == "fail"


@pytest.mark.asyncio
@pytest.mark.parametrize("entries", [[], evidence(False), [evidence()[0]], evidence() + [evidence()[0]]])
async def test_review_fails_missing_false_or_duplicate_steering(tmp_path, monkeypatch, entries):
    steering(tmp_path)
    brief = tmp_path / "brief.md"
    brief.write_text("CLI")

    async def run(**kwargs):
        return {"summary": "검토했습니다.", "verdict": "pass", "findings": [],
                "needs_human": False, "steering_applied": entries}

    monkeypatch.setattr(a, "run_interactive_node", run)
    result = await a.run_review(_base_state(tmp_path, brief), root=tmp_path)
    assert result["verdict"] == "fail" and result["open_high_issues"] > 0
    assert any("Steering directive" in f["text"] for f in result["findings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("focus", [[], ["REQ-3", "REQ-7"]])
async def test_macro_focus_reaches_prompt(tmp_path, monkeypatch, focus):
    async def run(**kwargs):
        prompt = kwargs["prompt"]
        assert (", ".join(focus) if focus else "all requirements") in prompt
        assert "changed sections and their neighbors" in prompt
        assert kwargs["expected_digest"] == "sha256:" + "a" * 64
        return {"verdict": "pass"}

    monkeypatch.setattr(a, "run_interactive_node", run)
    await a.run_macro_review(MacroReviewActivityInput("wf", "demo", str(tmp_path), "sha256:" + "a" * 64, "b" * 40, focus=focus), root=tmp_path)


@pytest.mark.asyncio
async def test_lane1_fake_provider_scope_roles_cr_and_exact_digest(tmp_path, fake_hc_cls):
    wt = tmp_path / "wt"
    spec = wt / "demo" / "spec" / "core.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("## REQ-1: CLI\n- AC-1-1: Shows errors\n  - Verify: Observe error text\n")
    change_path = cr(wt)
    steering(wt)
    params = ChangeActivityInput("wf-change", "demo", "CR-1", str(wt))
    results = tmp_path / "States/Operations/productforge/runs/wf-change/results"

    def apply_send(hc, pane, text):
        import json
        change_path.write_text(change_path.read_text().replace("status: open", "status: applied") + "Added errors.\n")
        (results / "apply_change_r1.json").write_text(json.dumps({
            "summary": "오류 표시 기준을 적용했습니다.", "files": ["demo/spec/core.md", "demo/changes/CR-1.md"],
            "needs_human": False, "questions": [],
        }))

    writer = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=apply_send)
    result = await a.run_apply_change(params, hc=writer, root=tmp_path)
    assert not result["needs_human"] and writer.launched
    params = replace(params, digest=spec_digest(wt / "demo"), commit="b" * 40)

    def review_send(hc, pane, text):
        import json
        (results / "change_review_r1.json").write_text(json.dumps({
            "summary": "변경 기준을 검토했습니다.", "verdict": "pass", "digest": params.digest,
            "findings": [], "needs_human": False, "steering_applied": evidence(),
        }))

    reviewer = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=review_send)
    review = await a.run_change_review(params, hc=reviewer, root=tmp_path)
    assert review["verdict"] == "pass" and review["digest"] == params.digest
    for name in ("apply_change", "change_review"):
        prompt = (results.parent / "prompts" / f"{name}_r1.md").read_text()
        assert "REQ-1" in prompt and "S-1/D1" in prompt and "S-2/D1" in prompt
    with pytest.raises(ValueError, match="digest"):
        await a.run_change_review(replace(params, digest="sha256:" + "0" * 64), hc=reviewer, root=tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("alteration", ["unapplied", "empty_delta", "request", "outside"])
async def test_apply_change_rejects_bad_edits(tmp_path, monkeypatch, alteration):
    path = cr(tmp_path)

    async def run(**kwargs):
        text = path.read_text()
        if alteration != "unapplied":
            text = text.replace("status: open", "status: applied")
        if alteration != "empty_delta":
            text += "Added errors\n"
        if alteration == "request":
            text = text.replace("오류를 알려줘.", "Different request")
        path.write_text(text)
        return {"summary": "변경했습니다.", "files": ["elsewhere"] if alteration == "outside" else [],
                "needs_human": False, "questions": []}

    monkeypatch.setattr(a, "run_interactive_node", run)
    with pytest.raises(ValueError):
        await a.run_apply_change(ChangeActivityInput("wf", "demo", "CR-1", str(tmp_path)), root=tmp_path)
