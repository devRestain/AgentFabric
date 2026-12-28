"""Read-only Experience inspection and Work CLI isolation."""
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from operationkit import experience as kit
import pytest
from temporalio.client import WorkflowExecutionStatus

from productforge import config, experience, work as work_cli
from test_experience_sources import NOW, collected_event, fixture, resolution, write
from test_work_records import copy_core
from test_experience_integration import private


def test_disabled_and_read_only(tmp_path, monkeypatch):
    composed = experience.sender(tmp_path)
    for name in ("capture", "extract", "load_policy"):
        monkeypatch.setattr(composed.adapter, name, Mock(side_effect=AssertionError(name)))
    assert composed.record(None).state == kit.CaptureState.DISABLED
    assert composed.flush(deadline=monotonic() + 10).state == kit.State.DISABLED
    assert composed.status().state == kit.State.DISABLED
    assert not list(tmp_path.iterdir())
    binding = composed.settings.state_dir / "binding.json"
    private(binding, dict(format=2, enabled=False))
    assert composed.record(None).state == kit.CaptureState.DISABLED
    assert composed.status().state == kit.State.DISABLED
    private(binding, dict(format=2, enabled=True, eligible_from=NOW.isoformat()))
    assert composed.status().state == kit.State.NO_SNAPSHOT
    assert list(binding.parent.iterdir()) == [binding]
    assert not config.outbox_path(tmp_path).exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_compose_failure_does_not_change_collect_exit_or_json(tmp_path, monkeypatch, capsys, resolution, legacy):
    copy_core(tmp_path)
    files = fixture(tmp_path, resolution, legacy=legacy)
    event = collected_event(files["admission"], files["collected"])
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    argv = ["collect", event.work_id]
    assert work_cli.main(argv) == 0
    normal = capsys.readouterr().out
    broken = Mock(side_effect=ValueError("private binding detail"))
    monkeypatch.setattr(experience, "sender", broken)
    assert work_cli.main(argv) == 0
    broken.assert_called_once_with(tmp_path)
    output = capsys.readouterr()
    assert output.out == normal and output.err == "Experience trigger unavailable\n"
    # An unverified admission must never reach even the composer.
    broken.reset_mock()
    files["admission"].unlink()
    assert work_cli.main(argv) == 1
    broken.assert_not_called()


def test_status_reads_legacy_start_without_rewriting_records(tmp_path, monkeypatch, capsys, resolution):
    copy_core(tmp_path)
    files = fixture(tmp_path, resolution, legacy=True)
    event = collected_event(files["admission"], files["collected"])
    original = {name: files[name].read_bytes() for name in ("draft", "spec", "admission", "start")}
    start = json.loads(original["start"])

    async def history(**_):
        yield SimpleNamespace(HasField=lambda field: field == "workflow_execution_started_event_attributes",
                              workflow_execution_started_event_attributes=SimpleNamespace(input=SimpleNamespace(payloads=[])))

    handle = SimpleNamespace(fetch_history_events=history, describe=AsyncMock(return_value=SimpleNamespace(
        workflow_type="WorkRunWorkflow", run_id=start["run_id"], status=WorkflowExecutionStatus.COMPLETED)))
    client = SimpleNamespace(get_workflow_handle=Mock(return_value=handle), data_converter=SimpleNamespace(
        decode=AsyncMock(return_value=[dict(work_id=event.work_id, work_spec_revision=1)])))
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(config, "load_runtime_binding", lambda: SimpleNamespace(address="stub", namespace="stub"))
    monkeypatch.setattr(work_cli.Client, "connect", AsyncMock(return_value=client))
    assert work_cli.main(["status", event.work_id]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["run_id"] == start["run_id"] and observed["status"] == "COMPLETED"
    assert all(files[name].read_bytes() == data for name, data in original.items())


def test_admitted_pre_graph_result_records_a_normal_skip(tmp_path, monkeypatch, capsys, resolution):
    copy_core(tmp_path)
    files = fixture(tmp_path, resolution)
    result = json.loads(files["collected"].read_bytes()) | {"segments": 0, "integration_head": ""}
    write(files["collected"], result)
    for name in ("final", "previous_run"):
        files[name].unlink()
    event = collected_event(files["admission"], files["collected"])
    composed = experience.sender(tmp_path)
    private(composed.settings.state_dir / "binding.json", dict(format=2, enabled=True, eligible_from=NOW.isoformat()))
    composed.notify = None  # Incomplete fixture binding, no independent outbound notice.
    record = Mock(wraps=composed.record)
    monkeypatch.setattr(composed, "record", record)
    captured = []
    capture = composed.adapter.capture

    def check(*args, **kwargs):
        outcome = capture(*args, **kwargs)
        captured.append(outcome)
        return outcome

    monkeypatch.setattr(composed.adapter, "capture", check)
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(experience, "sender", lambda _: composed)
    assert work_cli.main(["collect", event.work_id]) == 0
    record.assert_called_once_with(event)
    assert captured == [kit.Skip("not_eligible")]
    output = json.loads(capsys.readouterr().out)
    assert not output["work_run_record"] and output["outcome"] == "failed"
