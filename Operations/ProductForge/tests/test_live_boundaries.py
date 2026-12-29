"""Small, de-identified provider replies from real SPEC turns, not simulated verdicts."""

from datetime import timedelta

import pytest

from productforge import hc_client
from spec_tree import DEMO_TERMS


@pytest.mark.asyncio
@pytest.mark.parametrize(("app", "msg", "reset"), [
    ("claude-code", "You've hit your 5-hour limit · resets 7:30pm (Asia/Seoul)", None),
    ("antigravity", "Individual quota reached. Please upgrade your subscription to increase your limits. "
     "Resets in 2h3m9s.", timedelta(hours=2, minutes=3, seconds=9)),
])
async def test_limit_ends_the_turn_without_a_correction(tmp_path, fake_hc_cls, app, msg, reset):
    hc = fake_hc_cls(boot_status={"app": app, "state": "idle"}, screen="")
    send = hc.send

    async def turn(pane, *args, **kwargs):
        reply = await send(pane, *args, **kwargs)
        hc.panes[pane]["status"] = {"app": app, "state": "error", "kind": "", "msg": msg}
        return reply

    hc.send = turn
    with pytest.raises(hc_client.ProviderLimitError) as error:
        role, node, executor = (("spec_issue_review", "feature_review", "claude:sonnet-5.6:high") if app == "claude-code"
                                else ("spec_draft_full", "detail", "antigravity:neon:xhigh"))
        await hc_client.run_interactive_node(
            role, node, "Review", tmp_path / "result.json",
            terms=DEMO_TERMS, workflow_id="review", round_num=1, cwd=tmp_path, run_dir=tmp_path,
            command=["fake-provider"], executor_ref=executor, hc=hc,
        )
    assert error.value.reset == reset
    assert len(hc.sent) == 1 and not hc.panes


@pytest.mark.asyncio
async def test_explicit_startup_refusal_does_not_spend_a_turn(tmp_path, monkeypatch, fake_hc_cls):
    monkeypatch.setattr(hc_client, "SEND_RETRY_SECS", 0, raising=False)
    hc = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"})
    await hc.run_bg("review", tmp_path, [])
    send = hc.send

    async def starting(*args, **kwargs):
        hc.send = send
        return 5, {"error": {"kind": "unavailable", "hint": "nothing was typed; check hc read t1, then retry",
                             "message": "t1 is still starting: its output has not settled"}}

    hc.send = starting
    await hc_client._send_prompt_and_wait(hc, "review", "Review", stage="primary")
    assert hc.sent == ["Review"]
