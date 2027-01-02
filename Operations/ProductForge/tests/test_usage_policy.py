from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from operationkit.canonical import sha256
from temporalio.converter import DataConverter

from productforge import usage_policy as policy

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
FIVE_HOUR_RESET = NOW + timedelta(hours=1)
WEEKLY_RESET = NOW + timedelta(days=2)
CLAUDE = "claude:sonnet-5.6:high"
PI_CLAUDE = "pi:opus-5.6:high"
CODEX = "pi:gpt-6.2-sol:high"
ANTIGRAVITY = "antigravity:helium:high"
TOKEN = "fake-fresh-token-never-printed"


def token_runner(provider):
    def run(argv, **kwargs):
        if argv[0] == "agy":
            return antigravity(0)(argv, **kwargs)
        assert argv == ["pi", "auth", "print-bearer-token", "--provider", provider, "--min-expiry", "10m"]
        assert kwargs["capture_output"] and kwargs["check"] and kwargs["text"]
        assert kwargs["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(argv, 0, f"{TOKEN}\n", "not public")

    return run


def antigravity(five_hour, weekly=0, *, reset=WEEKLY_RESET):
    """The CLI's JSON answer for the given used percentages."""
    buckets = [{"window": window, "remaining_fraction": 1 - used / 100, "reset_time": at.isoformat().replace("+00:00", "Z")}
               for window, used, at in (("weekly", weekly, reset), ("5h", five_hour, FIVE_HOUR_RESET))]
    groups = [{"name": "Gemini Models", "buckets": buckets}, {"name": "Claude and GPT models", "buckets": []}]

    def run(argv, **kwargs):
        assert argv == ["agy", "usage", "--json"] and kwargs["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(argv, 0, json.dumps({"command": {"data": {"groups": groups}}}), "")

    return run


def usage_window(percent, resets_at):
    return {"utilization": percent, "resets_at": resets_at.isoformat()}


def response(payload):
    return BytesIO(json.dumps(payload).encode())


def inject_opener(monkeypatch, opener):
    monkeypatch.setattr(policy.usage, "build_opener", lambda *_: SimpleNamespace(open=opener))


def never(*args, **kwargs):
    pytest.fail("Unexpected credential or provider call")


def test_unmetered_and_unknown_providers_skip_credentials_and_http(monkeypatch):
    monkeypatch.setattr(policy.usage, "pi_auth_credentials", never)
    assert policy.decide_for([CODEX, "new-harness:model:high"], runner=never, opener=never) == {
        CODEX: "allow", "new-harness:model:high": "unknown",
    }


@pytest.mark.parametrize(("used", "weekly", "ahead", "kind", "until"), [
    (0, 0, 3, "allow", None), (89, 0, 0, "allow", None), (90, 0, 0, "wait", FIVE_HOUR_RESET),
    (69, 0, 2, "allow", None), (70, 0, 2, "wait", FIVE_HOUR_RESET), (0, 95, 0, "wait", WEEKLY_RESET),
])
def test_antigravity_keeps_room_for_the_drafts_already_running(used, weekly, ahead, kind, until):
    _, decisions = policy._assess([ANTIGRAVITY], now=NOW, runner=antigravity(used, weekly), opener=never, drafts_ahead=ahead)
    assert (decisions[ANTIGRAVITY].kind, decisions[ANTIGRAVITY].wait_until) == (kind, until)


@pytest.mark.parametrize("answer", ["", "{}", '{"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": []}]}}}'])
def test_unreadable_antigravity_usage_starts_as_before(answer):
    used, decisions = policy._assess([ANTIGRAVITY], now=NOW, opener=never,
                                     runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, answer, ""))
    assert decisions[ANTIGRAVITY].kind == "allow" and "antigravity" in used.unmetered


@pytest.mark.parametrize(("payload", "expected"), [
    ({"five_hour": usage_window(94.9, FIVE_HOUR_RESET)}, "allow"),
    ({"five_hour": usage_window(95, FIVE_HOUR_RESET)}, "wait"),
    ({"five_hour": usage_window(1, FIVE_HOUR_RESET), "seven_day": usage_window(95, WEEKLY_RESET)}, "wait"),
    ({"five_hour": usage_window(1, FIVE_HOUR_RESET), "seven_day": None}, "allow"),
    ({"seven_day": usage_window(1, WEEKLY_RESET)}, "unknown"),
    ({"five_hour": {"utilization": "bad"}}, "unknown"),
    ({}, "unknown"),
])
def test_anthropic_reserve_and_optional_weekly_window(payload, expected):
    calls = []

    def opener(request, *, timeout):
        assert request.full_url == "https://api.anthropic.com/api/oauth/usage"
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        calls.append(request)
        return response(payload)

    assert policy.decide_for({"review": CLAUDE, "eval": PI_CLAUDE, "manager": CODEX}, now=NOW,
                             runner=token_runner("anthropic"), opener=opener) == {
        "review": expected, "eval": expected, "manager": "allow",
    }
    assert len(calls) == 1  # one read for both harnesses on the same provider


@pytest.mark.parametrize("failure", ["auth", "transport"])
@pytest.mark.asyncio
async def test_failures_return_unknown_without_leaking_token(monkeypatch, capsys, caplog, failure):
    def run(argv, **kwargs):
        if failure == "auth":
            raise subprocess.CalledProcessError(1, argv, output=TOKEN, stderr=TOKEN)
        return token_runner("anthropic")(argv, **kwargs)

    def opener(request, **kwargs):
        if failure == "transport":
            raise OSError(f"Failed with {request.get_header('Authorization')}")
        pytest.fail("Usage endpoint called without a token")

    monkeypatch.setattr(policy.subprocess, "run", run)
    inject_opener(monkeypatch, opener)
    evidence = await policy.observe_usage({"review": CLAUDE, "manager": CODEX})
    assert evidence["decisions"]["review"]["kind"] == "unknown"
    assert evidence["decisions"]["manager"]["kind"] == "allow"
    assert TOKEN not in json.dumps(evidence) + "".join(capsys.readouterr()) + caplog.text


@pytest.mark.parametrize("explicit", [True, False])
def test_codex_metadata_from_explicit_or_default_auth_path_if_metered(monkeypatch, tmp_path, explicit):
    # Codex is unmetered in production; exercise its supported credential path offline.
    monkeypatch.setattr(policy, "POLICY", replace(
        policy.POLICY, unmetered=policy.POLICY.unmetered - {"openai-codex"},
        max_used_percent={"openai-codex": {"primary_window": 100}},
    ))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    path = tmp_path / ("fixture-auth.json" if explicit else ".pi/agent/auth.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"openai-codex": {"access": "stale-token", "accountId": "fake-account"}}))

    def opener(request, **kwargs):
        assert request.full_url == "https://chatgpt.com/backend-api/wham/usage"
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        assert request.get_header("Chatgpt-account-id") == "fake-account"
        return response({"rate_limit": {"primary_window": {"used_percent": 0, "reset_after_seconds": 300}}})

    options = dict(auth_path=path if explicit else None, now=NOW, runner=token_runner("openai-codex"), opener=opener)
    assert policy.decide_for([CODEX], **options) == {CODEX: "allow"}
    path.unlink()
    assert policy.decide_for([CODEX], **(options | {"runner": never, "opener": never})) == {CODEX: "unknown"}


@pytest.mark.asyncio
async def test_activity_evidence_records_latest_blocking_reset_and_file_digest(monkeypatch, tmp_path):
    # Freeze observation time while leaving production policy and parsing active.
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(policy, "datetime", Clock)
    monkeypatch.setattr(policy.subprocess, "run", token_runner("anthropic"))
    payload = {"five_hour": usage_window(96, FIVE_HOUR_RESET), "seven_day": usage_window(95, WEEKLY_RESET)}
    inject_opener(monkeypatch, lambda *args, **kwargs: response(payload))
    evidence = await policy.observe_usage({"review": CLAUDE, "manager": CODEX})
    converter = DataConverter.default
    assert await converter.decode(await converter.encode([evidence]), [policy.UsageEvidence]) == [evidence]
    review = policy.limits.Decision.from_record(evidence["decisions"]["review"])
    assert review.kind == "wait" and review.wait_until == WEEKLY_RESET
    assert {obs.window for obs in review.observations} == {"five_hour", "seven_day"}
    assert policy.OBSERVE_USAGE_OPTIONS["start_to_close_timeout"] == timedelta(seconds=60)
    assert policy.OBSERVE_USAGE_OPTIONS["retry_policy"].maximum_attempts == 3

    path = tmp_path / "work/pf.test.b1/usage/1.json"
    digest = policy.write_evidence(path, evidence)
    assert json.loads(path.read_bytes()) == evidence
    assert digest == "sha256:" + sha256(path.read_bytes())
    assert TOKEN.encode() not in path.read_bytes()
    assert policy.write_evidence(path, evidence) == digest
    with pytest.raises(FileExistsError):
        policy.write_evidence(path, evidence | {"decisions": {}})
    assert json.loads(path.read_bytes()) == evidence


def test_forecast_counts_the_final_review_and_names_the_reset():
    first, later = ({"features": 2, "integrated_packets": 2, "final_packets": n} for n in (8, 2))
    used = {"anthropic": {"five_hour": {"used_percent": 60, "resets_at": "reset"}},
            "antigravity": {"five_hour": {"used_percent": 0, "resets_at": "later"}}}
    full = policy.forecast(first, used, "anthropic")["providers"]
    assert full == {"anthropic": {"needs_percent": 47, "room_percent": 35, "fits": False, "pauses_until": "reset"}}
    changed = policy.forecast(later, used, "antigravity")["providers"]
    assert changed["anthropic"] == {"needs_percent": 17, "room_percent": 35, "fits": True, "pauses_until": None}
    assert changed["antigravity"]["needs_percent"] == 2 * policy.DRAFT_SHARE and changed["antigravity"]["fits"]
    used["antigravity"]["five_hour"]["used_percent"] = 87  # Claude's reserve is not Antigravity's
    assert policy.forecast({**later, "features": 1}, used, "antigravity")["providers"]["antigravity"]["fits"]
    used["antigravity"]["five_hour"]["used_percent"] = 90
    assert policy.forecast({**later, "features": 1}, used, "antigravity")["providers"]["antigravity"]["fits"] is False
    assert "antigravity" not in policy.forecast({**later, "features": 0}, used, "antigravity")["providers"]
    assert policy.forecast(later, {}, "anthropic")["providers"]["anthropic"]["fits"] is None


def test_round_load_follows_open_work_and_earlier_final_reviews(tmp_path, monkeypatch, capsys):
    from productforge import specs
    from test_status import init_git_project, inspected, write
    import record_tree

    repo = init_git_project(tmp_path, ["search", "notice"])
    assert policy.round_load(repo, "demo")["features"] == 2
    inspected(repo / "demo", 1, "converged")
    assert policy.round_load(repo, "demo") == {"features": 0, "integrated_packets": 1, "final_packets": 1}
    monkeypatch.setattr(policy.registry, "operation_root", lambda: tmp_path)
    write(tmp_path, "config/spec-review.json", '{"packet_max_chars": 1}')
    assert policy.round_load(repo, "demo", full_read=True)["final_packets"] > policy.round_load(repo, "demo")["final_packets"]
    monkeypatch.undo()
    record_tree.story(repo / "demo", 1, status="반영-기다림", tasks=["(기능 2) 말을 고칩니다."], words=["고쳐 주세요."], features=[2])
    assert policy.round_load(repo, "demo")["features"] == 1
    monkeypatch.setattr(policy, "readings", lambda **_: {})
    policy.main(["forecast", "demo", "--specs-root", str(repo)])
    assert json.loads(capsys.readouterr().out)["features"] == 1


def test_show_prints_usage_and_executor_actions(monkeypatch, capsys):
    monkeypatch.setattr(policy.subprocess, "run", token_runner("anthropic"))
    payload = {"five_hour": usage_window(99, datetime.now(UTC) + timedelta(hours=1))}
    inject_opener(monkeypatch, lambda *args, **kwargs: response(payload))
    policy.main(["show"])
    captured = capsys.readouterr()
    shown = json.loads(captured.out)
    actions = shown["decisions"]
    assert shown["usage"]["anthropic"]["five_hour"]["used_percent"] == 99
    assert shown["usage"]["antigravity"]["five_hour"]["used_percent"] == 0
    assert actions[CLAUDE] == "wait"
    assert actions[CODEX] == actions[ANTIGRAVITY] == "allow"
    assert TOKEN not in captured.out + captured.err
