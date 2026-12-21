"""Common sender alerts through the real ProductForge outbox."""
from dataclasses import replace
from datetime import timedelta
import json
from time import monotonic

import pytest
from operationkit import experience as kit

from productforge import config, experience, notify
from test_experience_integration import private
from test_experience_sources import NOW, write


@pytest.mark.parametrize("kind", ["config", "capture"])
def test_real_independent_alerts_use_notice_outbox_and_reserve(tmp_path, monkeypatch, kind):
    composed = experience.sender(tmp_path)
    day = NOW
    composed.settings = replace(composed.settings, clock=lambda: day)
    state = composed.settings.state_dir
    private(state / "binding.json", dict(format=2 if kind == "capture" else 1, enabled=True,
                                        eligible_from=NOW.isoformat()))
    if kind == "capture":
        monkeypatch.setattr(composed.adapter, "capture", lambda *_a, **_kw: kit.Defer("retention_unverified"))
    route = config.notify_route_path(tmp_path)
    private(route, {"channel": "1234567890"})
    write(config.notify_runtime_dir(tmp_path) / "notify.py", None, raw=b"# mocked Host\n")
    attempts = []

    async def host(argv, text, deadline, timeout):
        import asyncio
        assert 0 < deadline - asyncio.get_running_loop().time() <= 10 / 3
        key = argv[argv.index("--idempotency-key") + 1]
        if not attempts:
            attempts.append((key, text.decode()))
            raise TimeoutError()  # retry an unknown outcome with the same key
        attempts.append((key, text.decode()))
        return 0, b'{"success":true,"error":null,"status":200,"message_id":"test-message","retry_after":null}', b""

    monkeypatch.setattr(notify, "_run_host", host)
    for _ in range(3):
        if kind == "capture":
            assert composed.record(None).state == kit.CaptureState.DEFERRED
        else:
            assert composed.flush(deadline=monotonic() + 5).state == kit.State.CONFIG_ERROR
    day += timedelta(days=1)
    if kind == "capture":
        composed.record(None)
    else:
        composed.flush(deadline=monotonic() + 5)
    code = "retention_unverified" if kind == "capture" else "invalid_header"
    matching = [(key, text) for key, text in attempts if key.startswith(f"experience.{kind}.")]
    assert [key for key, _ in matching] == [f"experience.{kind}.{code}.{date}" for date in
                                           (NOW.date(), NOW.date(), day.date())]
    assert all(code in text and "확인" in text for _, text in matching)
    assert not (state / "stores").exists()
    sent = [json.loads(line) for line in config.outbox_path(tmp_path).read_text().splitlines()]
    assert len([r for r in sent if r.get("outcome") == "delivered" and r["notice_id"].startswith(f"experience.{kind}.")]) == 2


@pytest.mark.asyncio
async def test_expired_notice_budget_does_not_enter_outbox(tmp_path):
    notice = notify.NotifyInput("experience.test", "experience", "experience", 1, "end", status="delivery")
    result = await notify.deliver_notice(notice, root=tmp_path, deadline=monotonic() - 1)
    assert result["outcome"] == "not_delivered"
    assert not config.outbox_path(tmp_path).exists()
