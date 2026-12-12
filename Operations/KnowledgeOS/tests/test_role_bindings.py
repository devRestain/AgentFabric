"""Local role rebinds affect new admissions, never an admitted Work or its successor."""

import json
import threading

from conftest import cli_call, conforming_note, enhance_scripts, evaluator_script, manager_script

SOL = "pi:gpt-6.1-sol:high"
TERRA = "pi:gpt-6.1-terra:high"
IDEA = "40_Knowledge/Ideas/Role bindings.md"


def config_file(root, tmp_path):
    path = tmp_path / "owner.json"
    path.write_text(json.dumps({"root": str(root), "vault": "vault", "state": "state", "runtime": "runtime"}))
    return str(path)


def test_RUN_14_bindings_check_and_atomic_set_validate_the_harness_catalog(core_checkout, tmp_path):
    cfg = config_file(core_checkout, tmp_path)
    path = core_checkout / "config/role-bindings.json"
    original = path.read_bytes()
    code, out, err = cli_call("bindings", "check", "--config", cfg)
    assert code == 0 and not err and path.read_bytes() == original
    assert json.loads(out)["roles"]["classifier"] == [TERRA]
    for role, executor in [("retriever", SOL), ("classifier", "pi:gpt-6.1-sol:bad"), ("classifier", "other:model:high")]:
        code, _, err = cli_call("bindings", "set", role, executor, "--config", cfg)
        assert code == 2 and err and path.read_bytes() == original
    code, changed, err = cli_call("bindings", "set", "classifier", SOL, TERRA, "--config", cfg)
    assert code == 0 and not err and json.loads(changed)["roles"]["classifier"] == [SOL, TERRA]
    assert json.loads(changed)["digest"] != json.loads(out)["digest"]
    assert path.read_bytes() == original.replace(
        f'"classifier": [\n      "{TERRA}"'.encode(), f'"classifier": [\n      "{SOL}",\n      "{TERRA}"'.encode())


def test_RUN_14_rebinding_during_composition_keeps_admitted_executor(make_kos, core_checkout, vault, runner, tmp_path):
    cfg = config_file(core_checkout, tmp_path)
    vault.write(IDEA, conforming_note("idea", "seed", body="Tools shape how we think.\n"))
    enhance_scripts(runner, graph=("synthesizer",), successor=("synthesizer",), proposals=())
    runner.script("eval_officer", [evaluator_script(unmet={"enh.tensions_supported": "recheck"}),
                                   evaluator_script(), evaluator_script()])
    entered, release = threading.Event(), threading.Event()
    manager = manager_script(graph=("synthesizer",), successor=("synthesizer",), proposals=())

    def blocked(session):
        if session.binding.submission_tool == "submit_graph":
            entered.set()
            assert release.wait(20)
        manager(session)

    runner.script("thinking_manager", blocked)
    kos = make_kos(root=core_checkout)
    status, receipt = kos.submit("enhance", {"mode": "develop", "path": IDEA})
    try:
        assert status == 202 and entered.wait(20)
        code, _, err = cli_call("bindings", "set", "synthesizer", TERRA, SOL, "--config", cfg)
        assert code == 0, err
    finally:
        release.set()
    first = kos.wait(receipt["request_id"])
    second = kos.run("enhance", {"mode": "develop", "path": IDEA})
    assert first["status"] == second["status"] == "completed", (first, second)
    first_work, second_work = (kos.owner.get_work(item["work_id"]) for item in (first, second))
    assert first_work["runtime"]["binding_digest"] == second_work["runtime"]["binding_digest"]
    assert len(first_work["segments"]) == 2 and len(second_work["segments"]) == 1
    for row, executor, key in ((first_work, "pi.gpt-6.1-sol.high", SOL), (second_work, "pi.gpt-6.1-terra.high", TERRA)):
        for segment in row["segments"]:
            [assignment] = segment["records"]["GraphAssignment"]
            [step] = segment["steps"]
            assert assignment["executor_id"] == executor and step["invocation"]["executor"] == key
