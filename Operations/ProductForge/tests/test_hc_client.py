"""Tests for ProductForge interactive hc client, reconciliation, and trust handling."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from productforge import hc_client
from productforge.graph import SPEC_NODE_ACTIVITY_METADATA
from productforge.hc_client import (
    append_launch_log,
    HC_WAIT_TIMEOUT_SECS,
    HcClient,
    PaneStatus,
    classify_trust_dialog,
    make_pane_name,
    normalize_status,
    run_interactive_node,
)
from spec_tree import DEMO_TERMS


@pytest.mark.asyncio
async def test_build_detects_usage_error_from_hc_status(tmp_path, fake_hc_cls):
    hc = fake_hc_cls(boot_status={"state": "idle"})
    send = hc.send

    async def rate_limited(pane, *args, **kwargs):
        await send(pane, *args, **kwargs)
        hc.panes[pane]["status"] = {"state": "error", "kind": "rate_limit"}
        return 1, {"reason": "status"}

    hc.send = rate_limited
    with pytest.raises(hc_client.ProviderLimitError, match="usage limit"):
        await run_interactive_node("build_review", "build_review", "Review", tmp_path / "result.json",
                                   terms=DEMO_TERMS, workflow_id="limit-test", round_num=1, cwd=tmp_path, run_dir=tmp_path,
                                   command=["fake-provider"], executor_ref="claude:sonnet-5.6:high", hc=hc)
    pane, *_ = hc.launched[0]
    assert len(hc.sent) == 1 and hc.killed == hc.removed == [pane]


@pytest.mark.asyncio
@pytest.mark.parametrize("send_code", [0, 1])
async def test_build_detects_limit_on_idle_pi_screen_without_a_result(tmp_path, fake_hc_cls, send_code):
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"})
    send = hc.send

    async def limited(pane, *args, **kwargs):
        await send(pane, *args, **kwargs)
        hc.panes[pane]["status"] = {"app": "pi", "state": "idle"}
        hc.screen = "You have hit your ChatGPT usage limit (plus plan). Try again in ~123 min."
        return send_code, {"reason": "status"}

    hc.send = limited
    with pytest.raises(hc_client.ProviderLimitError):
        await run_interactive_node("build_review", "build_review", "Review", tmp_path / "result.json",
                                   terms=DEMO_TERMS, workflow_id="limit-test", round_num=1, cwd=tmp_path, run_dir=tmp_path,
                                   command=["fake-provider"], executor_ref="pi:gpt-6.2-sol:high", hc=hc)
    pane, *_ = hc.launched[0]
    assert len(hc.sent) == 1 and hc.killed == hc.removed == [pane]


@pytest.mark.parametrize("message,screen", [
    ("Too many requests", "Error: 429 Too Many Requests"),
    ("", "HTTP 429 Too Many Requests"),
    ("", "⎿  Error: Too many requests"),
    ("", "⎿ rate limit reached"),
    ("", "  ⎿  Output follows\n     rate limit reached"),
    ("", "⎿ Error: Codex error: quota exceeded"),
    ("", "<tool_result>\nError: Codex error: rate limit reached\n</tool_result>"),
    ("Error: Codex error: connection closed", ""),
    ("", "<tool_result>\nYou've hit your limit\n</tool_result>"),
    ("", "<tool-output>\nYou have hit your ChatGPT usage limit\n</tool-output>"),
    ("", "```text\nusage limit reached\n```"),
    ("", "usage limit reachedness"),
    ("429", "429"),
    ("HTTP 429", "API Error: 429"),
    ("", "   429\n   430     rate_limit = 10"),
    ("", "⎿ 429   return too_many_requests()"),
    ("", '❯ Too many requests\nprint("Rate limit exceeded")'),
    ("", "Too many requests\nReview this code before merging"),
    ("Too many requests would make this test fail", "Error: rate limit exceeded assertion failed"),
    ("You have reached the limit", "HTTP 429: undocumented response"),
])
def test_limit_detector_ignores_bare_codes_and_source_output(message, screen):
    assert not hc_client._limit_status({"status": {"msg": message}}, screen)


@pytest.mark.parametrize("message,screen", [
    ("You have hit your ChatGPT usage limit (plus plan). Try again in ~123 min.", ""),
    ("", "✗ You have hit your ChatGPT usage limit (enterprise plan). Try again in 2 hours."),
    ("You have hit your ChatGPT usage limit", ""),
    ("You've hit your limit", ""),
    ("You've hit your session limit", ""),
    ("You've hit your usage limit", ""),
    ("You've hit your monthly spend limit", ""),
    ("", "You've hit your limit · resets 3pm (Asia/Seoul)"),
    ("", "⎿ You've hit your session limit · resets 4pm"),
    ("", "⎿ You've hit your usage limit · resets 4pm"),
    ("", "  ⎿\n     You've hit your monthly spend limit"),
    ("Error: Codex error: You have exceeded your usage limit", ""),
    ("", "✗ Error: Codex error: The rate limit is exceeded"),
    ("Error: Codex error: insufficient_quota", ""),
    ("", "usage limit reached"),
    ("API Error: rate limit reached. Retry later.", ""),
    ("Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 2h3m9s.", ""),
    ("", "<tool_result>\nrate limit reached\n</tool_result>\nYou've hit your limit"),
])
def test_limit_detector_accepts_explicit_provider_diagnostics(message, screen):
    assert hc_client._limit_status({"status": {"msg": message}}, screen)


@pytest.mark.asyncio
async def test_a_limited_turn_can_be_launched_again_after_the_reset(tmp_path, fake_hc_cls, monkeypatch):
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"})
    send, result = hc.send, tmp_path / "result.json"
    reviewed = {"verdict": "pass", "summary": "검토했습니다.", "findings": [], "needs_human": False, "questions": []}

    async def turn(pane, *args, **kwargs):
        out = await send(pane, *args, **kwargs)
        if len(hc.launched) == 1:
            hc.panes[pane]["status"] = {"app": "antigravity", "state": "error", "msg":
                                        "Individual quota reached. Please upgrade your subscription. Resets in 2h3m9s."}
        else:
            result.write_text(json.dumps(reviewed))
        return out

    async def attempt(number):
        monkeypatch.setattr(hc_client, "_activity_attempt", lambda: number)
        return await run_interactive_node(
            "spec_issue_review", "feature_review", "Review", result, terms=DEMO_TERMS, workflow_id="limit-test", round_num=1,
            cwd=tmp_path, run_dir=tmp_path, command=["fake-provider"], executor_ref="claude:sonnet-5.6:high", hc=hc,
            relaunch_limited=True)

    hc.send = turn
    with pytest.raises(hc_client.ProviderLimitError) as limited:
        await attempt(1)
    assert limited.value.reset == timedelta(hours=2, minutes=3, seconds=9) and len(hc.sent) == 1
    assert (await attempt(2))["verdict"] == "pass" and len(hc.launched) == 2


def test_limit_reset_reads_only_a_complete_duration():
    assert hc_client._limit_reset("Individual quota reached. Resets in 8h3m9s.") == timedelta(hours=8, minutes=3, seconds=9)
    assert hc_client._limit_reset("Resets in 7 hours") is hc_client._limit_reset("resets 4pm") is None


def test_pane_name_determinism_length_and_collision_safety() -> None:
    samples = [
        "pf-demo-1",
        "very-long-workflow-id-exceeding-thirty-two-characters-20261130",
        "Mixed.Case/Workflow:ID!",
    ]
    for wf_id in samples:
        for node in ("outline", "find_fix", "fix", "feature_review", "integrated_review"):
            n1 = make_pane_name(wf_id, node, 1)
            n2 = make_pane_name(wf_id, node, 1)
            assert n1 == n2
            assert 1 <= len(n1) <= 32
            assert re.fullmatch(r"[a-z0-9_.-]+", n1)
            assert n1 != make_pane_name(wf_id, node, 2)

    # Punctuation-distinct IDs must not collide after sanitization.
    assert make_pane_name("wf.a", "outline", 1) != make_pane_name("wf-a", "outline", 1)


@pytest.mark.parametrize(("workflow_id", "node", "round_num", "readable"), [
    ("pf.lemnosisland.b30.r1.s1.feature.experience-synthesis.n4", "fix", 1, "experience-synthes.fix.r1."),
    ("pf.lemnosisland.b30.r1.s1.feature.mailbox-intake.n2", "feature_review", 2, "mailbox-intake.review.r2."),
    ("pf.lemnosisland.b30.r1.s1.feature.experience-synthesis.n4", "feature_review", 1, "experience-synt.review.r1."),
    ("pf-pf.lemnosisland.b30-r1", "outline", 14, "lemnosisland.outline.r14."),
    ("pf-pf.lemnosisland.b30-r1", "spec_cycle_plan", 18, "lemnosisland.plan.r18."),
    ("pf-pf.lemnosisland.b30-r1", "final_review-part-2", 18, "lemnosisland.final-p2.r18."),
    ("pf.lemnosisland.b31.r1.s1.graph.mailbox-intake-api.n3", "worker-mailbox-intake-api", 1, "mailbox-intake-api."),
    ("pf.lemnosisland.b31.r1.s1.graph.x.n4", "task_review-mailbox-intake-api", 1, "mailbox-intake.review.r1."),
])
def test_pane_name_shows_who_works_on_what(workflow_id, node, round_num, readable):
    name = make_pane_name(workflow_id, node, round_num)
    assert name[:-6] == readable and len(name) <= 32


def test_every_provider_step_has_a_readable_name():
    from productforge import pane_names, schemas

    assert set(schemas.NODE_SCHEMAS) <= set(pane_names._STEPS)
    assert pane_names.wait_pane_name("pf-pf.lemnosisland.b30-r1")[:-6] == "lemnosisland.b30.wait."


@pytest.mark.asyncio
@pytest.mark.parametrize(("hint", "sends"), [("nothing was typed; check hc read t1, then retry", 3), ("it may have arrived", 1)])
async def test_a_pane_that_is_still_drawing_gets_the_prompt_later(monkeypatch, hint, sends):
    monkeypatch.setattr(hc_client, "SEND_RETRY_SECS", 0)
    replies = [(5, {"error": {"kind": "unavailable", "hint": hint}})] * 2 + [(0, {"reason": "status"})]
    sent = []

    class Starting:
        async def send(self, pane, text, *, wait, timeout):
            sent.append(text)
            return replies[len(sent) - 1]

    code, _ = await hc_client._send_when_settled(Starting(), "pane", "go", stage="primary", timeout=1)
    assert len(sent) == sends and code == (0 if sends == 3 else 5)


def test_status_object_normalization() -> None:
    s = normalize_status(
        {
            "state": "live",
            "status": {
                "app": "antigravity",
                "state": "blocked",
                "kind": "permission",
                "msg": "Trust this workspace?",
            },
        }
    )
    assert s == PaneStatus(
        app="antigravity",
        state="blocked",
        kind="permission",
        msg="Trust this workspace?",
    )
    assert normalize_status({"state": "live", "status": None}) == PaneStatus()
    assert normalize_status(None) == PaneStatus()
    assert normalize_status({"status": "working"}) == PaneStatus(state="working")


def test_classify_trust_dialog_variants() -> None:
    st_perm = PaneStatus(app="claude-code", state="blocked", kind="permission", msg="")
    assert classify_trust_dialog(
        st_perm,
        "WARNING: Bypass Permissions mode\n1. No, exit\n2. Yes, I accept",
    ) == ["down", "enter"]
    assert classify_trust_dialog(
        PaneStatus(app="antigravity", state="blocked", kind="permission", msg="Trust folder"),
        "Do you trust this workspace?",
    ) == ["enter"]
    # Observed live: Claude's folder check selects "No, exit" by default.
    assert classify_trust_dialog(
        st_perm,
        " Accessing workspace:\n /tmp/x\n Quick safety check: Is this a project you created or one you trust?\n"
        " ❯ No, exit\n   Yes, I trust this folder\n Enter to confirm · Esc to cancel",
    ) == ["down", "enter"]
    assert classify_trust_dialog(
        st_perm,
        " Trust this repository?\n /tmp/x\n Files here can run code without asking. Learn more\n"
        " ❯ No, exit\n   Yes, I trust this repository\n enter to confirm · esc to cancel",
    ) == ["down", "enter"]
    assert classify_trust_dialog(
        PaneStatus(app="antigravity", state="blocked", kind="permission", msg=""),
        "Do you trust the contents of this project?\n> Yes, I trust this folder\n  No, exit",
    ) == ["enter"]
    assert (
        classify_trust_dialog(
            PaneStatus(app="claude-code", state="blocked", kind="question", msg="Clarify"),
            "Which database engine do you want: Postgres or SQLite?",
        )
        is None
    )


@pytest.mark.asyncio
async def test_run_bg_places_double_dash_before_provider_command() -> None:
    captured: list[tuple[str, ...]] = []

    class RecordingHc(HcClient):
        async def exec_hc(self, *args: str) -> tuple[int, str, str]:
            captured.append(args)
            return 0, json.dumps({"address": "t12", "name": "p1"}), ""

    client = RecordingHc()
    cmd = ["codex", "--no-daemon", "-m", "gpt-6.1-sol"]
    res = await client.run_bg("p1", Path("/tmp/wt"), cmd)
    assert res["address"] == "t12"
    assert len(captured) == 1
    argv = list(captured[0])
    sep_idx = argv.index("--")
    assert argv[:sep_idx] == [
        "run",
        "--json",
        "--bg",
        "--no-notify",
        "--outlive-parent",
        "--name",
        "p1",
        "--cwd",
        "/tmp/wt",
    ]
    assert argv[sep_idx + 1 :] == cmd


@pytest.mark.asyncio
async def test_reconcile_adopt_existing_valid_result_without_launch(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    wf_id = "wf-adopt"
    pane = make_pane_name(wf_id, "find_fix", 1)
    run_dir = tmp_path / "runs" / wf_id
    res_path = run_dir / "results" / "find_fix_r1.json"
    res_path.parent.mkdir(parents=True)
    res_path.write_text(
        json.dumps({"summary": "중단 전에 작업을 마쳤습니다.", "issues": [], "needs_human": False, "questions": []}),
        encoding="utf-8",
    )

    append_launch_log(run_dir / "launches.jsonl", pane=pane, attempt=1, workflow_id=wf_id, node="find_fix", round_num=1,
                      role="spec_feature_fixer", command=["x"], cwd=tmp_path, terms=DEMO_TERMS.digest)
    fake_hc = fake_hc_cls(
        initial_pane={
            "name": pane,
            "address": "t400",
            "state": "live",
            "status": {"app": "codex", "state": "idle"},
            "turn": 1,
        }
    )
    out = await run_interactive_node(
        "spec_feature_fixer",
        "find_fix",
        "prompt body",
        res_path,
        terms=DEMO_TERMS, workflow_id=wf_id,
        round_num=1,
        cwd=tmp_path,
        run_dir=run_dir,
        hc=fake_hc,
        trust_settle_delay=0.0,
    )
    assert out["summary"] == "중단 전에 작업을 마쳤습니다."
    assert fake_hc.launched == []
    assert fake_hc.sent == []
    assert fake_hc.killed == [pane]
    assert fake_hc.removed == [pane]
    assert len((run_dir / "launches.jsonl").read_text().splitlines()) == 1


@pytest.mark.asyncio
async def test_reconcile_reattaches_live_working_pane_with_heartbeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_hc_cls: type[Any]
) -> None:
    heartbeats: list[dict[str, Any]] = []
    monkeypatch.setattr(hc_client, "_heartbeat", lambda payload: heartbeats.append(payload))

    wf_id = "wf-reattach"
    pane = make_pane_name(wf_id, "feature_review", 1)
    run_dir = tmp_path / "runs" / wf_id
    res_path = run_dir / "results" / "feature_review_r1.json"
    waits = {"n": 0}

    def on_wait(hc_inst: Any, p: str) -> None:
        waits["n"] += 1
        if waits["n"] >= 3:
            res_path.parent.mkdir(parents=True, exist_ok=True)
            res_path.write_text(
                json.dumps(
                    {
                        "summary": "오랜 검토 끝에 명세가 통과했습니다.",
                        "verdict": "pass",
                        "findings": [],
                        "needs_human": False,
                            "questions": [],
                    }
                ),
                encoding="utf-8",
            )
            hc_inst.panes[p]["status"] = {"app": "claude-code", "state": "done"}
            hc_inst.panes[p]["turn"] = 1

    run_dir.mkdir(parents=True)
    append_launch_log(run_dir / "launches.jsonl", pane=pane, attempt=1, workflow_id=wf_id, node="feature_review", round_num=1,
                      role="spec_issue_review", command=["x"], cwd=tmp_path, terms=DEMO_TERMS.digest)
    fake_hc = fake_hc_cls(
        initial_pane={
            "name": pane,
            "address": "t501",
            "state": "live",
            "status": {"app": "claude-code", "state": "working"},
            "status_ms": 2000,
            "turn": 0,
        },
        on_wait=on_wait,
    )
    out = await run_interactive_node(
        "spec_issue_review",
        "feature_review",
        "review prompt",
        res_path,
        terms=DEMO_TERMS, workflow_id=wf_id,
        round_num=1,
        cwd=tmp_path,
        run_dir=run_dir,
        hc=fake_hc,
        trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    assert fake_hc.launched == []
    assert fake_hc.sent == []
    assert fake_hc.wait_timeouts == [20, 20, 20]
    assert HC_WAIT_TIMEOUT_SECS == 20
    assert SPEC_NODE_ACTIVITY_METADATA["heartbeat_timeout"] == timedelta(seconds=35)
    assert len(heartbeats) >= 7
    assert fake_hc.killed == [pane]
    assert fake_hc.removed == [pane]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_summary", [None, "English summary.", "가" * 301])
async def test_launch_removes_stale_finished_pane_accepts_trust_and_sends_one_corrective_prompt(
    tmp_path: Path, fake_hc_cls: type[Any], invalid_summary: str | None
) -> None:
    wf_id = "wf-correct"
    pane = make_pane_name(wf_id, "feature_review", 1)
    run_dir = tmp_path / "runs" / wf_id
    res_path = run_dir / "results" / "feature_review_r1.json"

    def on_send(hc_inst: Any, p: str, text: str) -> None:
        res_path.parent.mkdir(parents=True, exist_ok=True)
        if len(hc_inst.sent) == 1:
            invalid = "{broken json" if invalid_summary is None else json.dumps({
                "summary": invalid_summary, "verdict": "pass", "findings": [], "needs_human": False, "questions": [],
            })
            res_path.write_text(invalid, encoding="utf-8")
        else:
            res_path.write_text(
                json.dumps(
                    {
                        "summary": "결과 형식을 바로잡았습니다.",
                        "verdict": "pass",
                        "findings": [],
                        "needs_human": False,
                            "questions": [],
                    }
                ),
                encoding="utf-8",
            )

    fake_hc = fake_hc_cls(
        initial_pane={
            "name": pane,
            "address": "t11",
            "state": "finished",
            "status": None,
            "turn": 1,
        },
        on_send=on_send,
    )
    out = await run_interactive_node(
        "spec_issue_review",
        "feature_review",
        "full prompt contents",
        res_path,
        terms=DEMO_TERMS, workflow_id=wf_id,
        round_num=1,
        cwd=tmp_path,
        run_dir=run_dir,
        hc=fake_hc,
        trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    # Prompt file written and referenced in one-line trigger.
    prompt_file = run_dir / "prompts" / "feature_review_r1.md"
    assert prompt_file.read_text(encoding="utf-8") == "full prompt contents"
    assert str(prompt_file) in fake_hc.sent[0]
    assert str(res_path) in fake_hc.sent[0]
    assert "\n" not in fake_hc.sent[0]

    # Stale finished pane removed first, then launched once, trust read + accepted, 1 corrective prompt, cleaned up.
    assert fake_hc.removed[0] == pane
    assert len(fake_hc.launched) == 1
    assert fake_hc.reads == [pane]
    assert fake_hc.keys_pressed == [(pane, ("enter",))]
    assert len(fake_hc.sent) == 2
    assert "failed validation" in fake_hc.sent[1]
    assert fake_hc.killed == [pane]
    assert fake_hc.removed[-1] == pane
    assert (run_dir / "launches.jsonl").is_file()


@pytest.mark.asyncio
async def test_still_invalid_after_one_corrective_prompt_fails_and_cleans_up(
    tmp_path: Path, fake_hc_cls: type[Any], caplog: pytest.LogCaptureFixture
) -> None:
    wf_id = "wf-still-bad"
    pane = make_pane_name(wf_id, "find_fix", 1)
    run_dir = tmp_path / "runs" / wf_id
    res_path = run_dir / "results" / "find_fix_r1.json"

    def always_bad(hc_inst: Any, p: str, text: str) -> None:
        res_path.parent.mkdir(parents=True, exist_ok=True)
        res_path.write_text("not-json", encoding="utf-8")

    fake_hc = fake_hc_cls(
        boot_status={"app": "codex", "state": "idle"},
        on_send=always_bad,
    )
    with pytest.raises(RuntimeError, match="failed schema validation after corrective prompt"):
        await run_interactive_node(
            "spec_feature_fixer",
            "find_fix",
            "prompt",
            res_path,
            terms=DEMO_TERMS, workflow_id=wf_id,
            round_num=1,
            cwd=tmp_path,
            run_dir=run_dir,
            hc=fake_hc,
            trust_settle_delay=0.0,
        )
    reasons = [record.args[1] for record in caplog.records if record.getMessage().startswith("Validation failed after")]
    assert len(reasons) == 2 and all(reasons)  # the first turn and the correction
    # Exactly 1 primary + 1 corrective send, no endless loop; pane cleaned up for fresh retry.
    assert len(fake_hc.sent) == 2
    assert fake_hc.killed == [pane]
    assert fake_hc.removed == [pane]


@pytest.mark.asyncio
async def test_non_trust_blocked_prompt_fails_without_pressing_keys(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    wf_id = "wf-blocked-q"
    run_dir = tmp_path / "runs" / wf_id
    res_path = run_dir / "results" / "outline_r1.json"

    fake_hc = fake_hc_cls(
        boot_status={"app": "antigravity", "state": "blocked", "kind": "question", "msg": "Question"},
        screen="Please enter your API key to continue:",
    )
    with pytest.raises(RuntimeError, match="blocked on non-trust prompt"):
        await run_interactive_node(
            "spec_draft_full",
            "outline",
            "prompt",
            res_path,
            terms=DEMO_TERMS, workflow_id=wf_id,
            round_num=1,
            cwd=tmp_path,
            run_dir=run_dir,
            hc=fake_hc,
            trust_settle_delay=0.0,
        )
    assert fake_hc.keys_pressed == []
    assert len(fake_hc.reads) == 1


@pytest.mark.parametrize("app,message", [
    ("pi", "fetch failed: getaddrinfo EAI_AGAIN chatgpt.com"),  # 2026-12-30, pf.lemnosisland.b34
    ("pi", '503 {"error":{"message":"upstream connect error"}}'),
    ("claude-code", "API Error: Connection refused — a firewall or proxy may be blocking it (ECONNREFUSED)"),
    ("claude-code", "API Error: Unable to connect to API. Check your internet connection"),
    ("claude-code", "API Error: Request timed out."),
    ("pi", "terminated"),
    ("pi", "WebSocket closed 1006"),
    ("pi", "Codex stream ended without a stop reason"),
    ("claude-code", "API Error: Unable to connect to API (ConnectionRefused)"),
    ("claude-code", "No internet route — check your connection or VPN (ENETDOWN)"),
    ("claude-code", 'API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'),
    ("antigravity", 'Post "https://oauth2.googleapis.com/token": dial tcp: lookup oauth2.googleapis.com on 127.0.0.53:53: '
                    "read udp 127.0.0.1:33176->127.0.0.53:53: i/o timeout"),
    ("antigravity", "Our servers are experiencing high traffic right now, please try again in a minute."),
])
def test_a_lost_connection_is_read_from_the_error_status(app, message):
    status = {"app": app, "state": "error", "kind": "", "msg": message}
    assert hc_client._connection_lost({"state": "live", "status": status})
    assert not hc_client._connection_lost({"state": "live", "status": {**status, "state": "done"}})
    assert not hc_client._connection_lost({"state": "finished", "status": status})


@pytest.mark.parametrize("message", [
    "", "Error", "You have hit your ChatGPT usage limit (plus plan). Try again in ~123 min.",
    "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 2h3m9s.",
    "API Error: 401 Invalid authentication credentials · Please run /login",
    "Unable to connect to API: SSL certificate has expired",
    "Unable to connect to API: sign in to network or proxy",
    "API Error: 400 prompt is too long: 500 tokens over the maximum",
    "Error: Codex error: insufficient_quota",
    "Session terminated by the user policy",
])
def test_other_errors_are_not_a_lost_connection(message):
    assert not hc_client._connection_lost({"state": "live", "status": {"state": "error", "msg": message}})


_LOST = {"app": "pi", "state": "error", "kind": "", "msg": "fetch failed: getaddrinfo EAI_AGAIN chatgpt.com"}
_FIXED = {"summary": "고쳤습니다.", "needs_human": False, "questions": [], "addressed": ["REQ-1"]}


def _outage(fake_hc_cls, monkeypatch, result, *, lost_turns, then=json.dumps(_FIXED)):
    """A stub pane whose first `lost_turns` turns end in a connection error; pauses are recorded, not slept."""
    hc, pauses = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}), []
    send = hc.send

    async def turn(pane, text, **kwargs):
        out = await send(pane, text, **kwargs)
        if len(hc.sent) <= lost_turns:
            hc.panes[pane]["status"] = dict(_LOST)
        else:
            result.write_text(then)
        return out

    async def pause(pane, seconds):
        assert pane in hc.panes and not hc.killed
        pauses.append(seconds)

    hc.send = turn
    monkeypatch.setattr(hc_client, "_connection_pause", pause)
    return hc, pauses


async def _fix(tmp_path, result, hc, role="spec_feature_fixer", node="fix", executor="pi:gpt-6.2-sol:high"):
    return await run_interactive_node(role, node, "Fix", result, terms=DEMO_TERMS, workflow_id="outage", round_num=1,
                                      cwd=tmp_path, run_dir=tmp_path, command=["fake-provider"], executor_ref=executor,
                                      hc=hc, check_files=False)


@pytest.mark.asyncio
async def test_a_lost_connection_waits_and_goes_on_in_the_same_pane(tmp_path, fake_hc_cls, monkeypatch):
    result = tmp_path / "result.json"
    hc, pauses = _outage(fake_hc_cls, monkeypatch, result, lost_turns=4)
    assert (await _fix(tmp_path, result, hc))["summary"] == _FIXED["summary"]
    assert len(hc.launched) == 1 and len(hc.sent) == 5
    assert pauses == sorted(pauses) and len(pauses) == 4 and pauses[0] < pauses[-1]
    assert not list(tmp_path.glob("prompts/*.corrected"))  # the outage used up no corrective turn


@pytest.mark.asyncio
async def test_a_session_that_went_on_by_itself_gets_no_second_instruction(tmp_path, fake_hc_cls, monkeypatch):
    result = tmp_path / "result.json"
    hc, pauses = _outage(fake_hc_cls, monkeypatch, result, lost_turns=1)

    async def pause(pane, seconds):
        pauses.append(seconds)
        hc.panes[pane]["status"] = {"app": "pi", "state": "working", "kind": "", "msg": ""}

    async def finished(_hc, pane, **_):
        result.write_text(json.dumps(_FIXED))
        hc.panes[pane]["status"] = {"app": "pi", "state": "done", "kind": "", "msg": ""}
        return hc.panes[pane]

    monkeypatch.setattr(hc_client, "_connection_pause", pause)
    ready = hc_client._wait_for_pane_ready
    monkeypatch.setattr(hc_client, "_wait_for_pane_ready",
                        lambda *a, stage, **kw: (finished if stage == "connection_resume" else ready)(*a, stage=stage, **kw))
    assert (await _fix(tmp_path, result, hc))["summary"] == _FIXED["summary"]
    assert len(hc.sent) == 1 and len(pauses) == 1


@pytest.mark.asyncio
async def test_the_corrective_turn_is_still_there_after_an_outage(tmp_path, fake_hc_cls, monkeypatch):
    result = tmp_path / "result.json"
    hc, _ = _outage(fake_hc_cls, monkeypatch, result, lost_turns=2, then="not-json")
    with pytest.raises(hc_client.PaneOutputError):
        await _fix(tmp_path, result, hc)
    assert len(hc.sent) == 4 and "failed validation" in hc.sent[-1] and "failed validation" not in hc.sent[-2]


@pytest.mark.asyncio
async def test_an_outage_that_does_not_end_closes_the_pane_and_says_so(tmp_path, fake_hc_cls, monkeypatch):
    result = tmp_path / "result.json"
    hc, pauses = _outage(fake_hc_cls, monkeypatch, result, lost_turns=99)
    with pytest.raises(hc_client.PaneFinishedWithoutResult, match="connection"):
        await _fix(tmp_path, result, hc)
    assert 25 * 60 <= sum(pauses) <= 35 * 60
    assert len(hc.launched) == 1 and hc.killed == hc.removed and not hc.panes


@pytest.mark.asyncio
async def test_build_and_a_reattached_pane_wait_out_the_same_outage(tmp_path, fake_hc_cls, monkeypatch):
    result = tmp_path / "result.json"
    reviewed = {"verdict": "pass", "summary": "검토했습니다.", "findings": [], "questions": [], "needs_spec": False}
    hc, pauses = _outage(fake_hc_cls, monkeypatch, result, lost_turns=0, then=json.dumps(reviewed))
    pane = make_pane_name("outage", "build_review", 1)
    append_launch_log(tmp_path / "launches.jsonl", pane=pane, attempt=1, workflow_id="outage", node="build_review", round_num=1,
                      role="build_review", command=["fake-provider"], cwd=tmp_path, terms=DEMO_TERMS.digest)
    hc.panes[pane] = {"name": pane, "state": "live", "status": dict(_LOST), "turn": 1, "status_ms": 1}
    monkeypatch.setattr(hc_client, "_activity_attempt", lambda: 2)
    assert (await _fix(tmp_path, result, hc, "build_review", "build_review", "antigravity:helium:high"))["verdict"] == "pass"
    assert not hc.launched and len(pauses) == len(hc.sent) == 1


@pytest.mark.asyncio
async def test_the_pause_keeps_the_heartbeat_going(monkeypatch):
    beats, slept = [], []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(hc_client.asyncio, "sleep", sleep)
    monkeypatch.setattr(hc_client, "_heartbeat", beats.append)
    await hc_client._connection_pause("p", 95)
    limit = SPEC_NODE_ACTIVITY_METADATA["heartbeat_timeout"].total_seconds()
    assert sum(slept) == 95 and max(slept) < limit / 2 and len(beats) == len(slept)


@pytest.mark.asyncio
async def test_a_second_outage_after_a_long_turn_gets_its_own_wait(tmp_path, fake_hc_cls, monkeypatch):
    monkeypatch.setattr(hc_client, "CONNECTION_NEW_OUTAGE_SECS", 0)  # every resumed turn counts as a long one
    result, turns = tmp_path / "result.json", len(hc_client.CONNECTION_PAUSES) + 3
    hc, pauses = _outage(fake_hc_cls, monkeypatch, result, lost_turns=turns)
    await _fix(tmp_path, result, hc)
    assert pauses == [hc_client.CONNECTION_PAUSES[0]] * turns
