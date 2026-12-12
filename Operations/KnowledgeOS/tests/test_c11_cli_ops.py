"""Maintenance CLI: child job receipts, explicit reconciliation and source installs."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from conftest import cli_call


def test_JOB_1_cli_job_run_reports_trigger_and_actual_child_execution(kos, vault):
    path = "40_Knowledge/Ideas/Scheduled.md"
    vault.write(path, "A scheduled idea.\n", age=timedelta(hours=1))
    code, output, error = kos.cli("job", "run", "standardize")
    assert code == 0, (output, error)
    report = json.loads(output)
    assert report["trigger"]["status"] == "completed"
    assert report["execution"]["status"] == "completed"
    assert report["execution"]["request_id"] == report["trigger"]["outcome"]["request_id"]
    assert report["execution"]["outcome"]["applied"] == [path]
    assert report["trigger"]["actor"] == "schedule/standardize"
    kos.run("job.pause", {"job": "standardize"})
    code, output, _ = kos.cli("job", "run", "standardize")
    assert code == 1
    report = json.loads(output)
    assert report["trigger"]["status"] == "refused" and report["execution"] is None


@pytest.mark.parametrize("resolution", ["applied", "not_applied"])
def test_SUR_4_cli_reconcile_requires_yes_and_preserves_original_unknown(tmp_path, vault, make_kos, resolution):
    original = {"unknown_id": "unknown-cli", "kind": "notice", "ref": {"notice_id": "old-notice"},
                "observed": "unknown", "recorded_at": "2026-11-01T09:00:00+09:00", "resolution": None}
    directory = tmp_path / "state/unknowns"
    directory.mkdir(parents=True)
    (directory / "unknown-cli.json").write_text(json.dumps(original))
    kos = make_kos()
    before = vault.snapshot()
    args = ("reconcile", "unknown-cli", "--resolution", resolution)
    code, _, error = kos.cli(*args)
    assert code == 2 and "--yes" in error
    assert kos.get("/api/unknowns")[1] == [original]
    code, output, error = kos.cli(*args, "--yes")
    assert code == 0, (output, error)
    receipt = json.loads(output)
    assert receipt["command"] == "outcome.reconcile" and receipt["status"] == "completed"
    [record] = kos.get("/api/unknowns")[1]
    assert record["resolution"] == resolution and record["resolved_by"] == "user/local"
    assert record["ref"] == original["ref"] and record["observed"] == "unknown"
    assert vault.snapshot() == before
    assert kos.cli(*args, "--yes")[0] == 1  # no second resolution or producer replay


@pytest.mark.parametrize("target", ["jobs", "profiles"])
def test_removed_install_targets_are_rejected_without_writes(tmp_path, target):
    with pytest.raises(SystemExit) as refused:
        cli_call("install", target, "--config", str(tmp_path / "owner.json"))
    assert refused.value.code == 2
    assert not list(tmp_path.iterdir())
