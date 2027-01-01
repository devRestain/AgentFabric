import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest
import record_tree as fixtures

from productforge import gate, integrated_review, schemas, spec_graph, specs
from productforge.config import results_dir, run_dir
from productforge.hc_client import PaneOutputError, ProviderLimitError
from productforge.integrated_review import _validate_review_directions, run_integrated_review
from productforge.spec_feature_graph import IntegratedReviewActivityInput
from productforge.spec_references import pin_contract_references
from spec_tree import TERMS_DIGEST
from test_spec_references import config, repository  # noqa: F401 -- imported pytest fixture
from test_spec_v2_workflows import commit, git, project, put

FIXTURES = Path(__file__).parent / "fixtures/lemnosisland-integration"
FEATURES = ["mailbox-intake", "intake-resilience", "experience-synthesis", "release-review",
            "adoption-approval", "batch-operations", "operation-alignment"]
EXPERIENCE = "spec/기능/3-experience-synthesis/기준/기준-3-01-tier-classification-rules.md"
RELEASE = "spec/기능/4-release-review/기준/기준-4-01-skill-markdown-format.md"
INTAKE = "spec/기능/1-mailbox-intake/기준/기준-1-01-branch-and-contract-validation.md"
RESILIENCE = "spec/기능/2-intake-resilience/기준/기준-2-01-branch-fault-isolation.md"
EXPERIENCE_HEADING = "3. 필수 분류 메타데이터 및 저장 전 검증"
INTAKE_HEADING = "송신자 서명 및 단일 부모 이력 검증 예외 처리"


def _direction(numbers, authority, heading, feature, path, requirement):
    return {
        "resolves": numbers, "rule": "발행자가 정한 값을 그대로 사용합니다.",
        "authority": {"kind": "feature", "path": authority, "heading": heading},
        "references": [], "changes": [{"feature": feature, "path": path, "requirement": requirement,
                                       "action": "기준을 링크하고 인계 검증을 맞춥니다."}],
        "check": "생산자와 소비자가 같은 표본에서 같은 결과를 냅니다.",
        "needs_owner": False, "question": "", "decided": "",
    }


@pytest.fixture
def review(repository):
    # Real C-6 findings plus a minimal citation fixture (only paths and headings,
    # not the SpecHub tree or its digest). Include a fake heading inside a fence.
    root = repository
    checkout = project(root.parent, FEATURES)
    for path, text in {
        EXPERIENCE: f"---\ntags: [구조/기준]\n---\n# 기준-3-01: 분류\n\n## {EXPERIENCE_HEADING}\n\n```markdown\n## 존재하지 않는 절\n```\n",
        RELEASE: "---\ntags: [구조/기준]\n---\n# 기준-4-01: 배포용 Skill Markdown 본문 구성 및 검증 기준\n",
        INTAKE: f"---\ntags: [구조/기준]\n---\n# 기준-1-01: 브랜치 무결성·서명·Core 계약 검증 기준\n\n### {INTAKE_HEADING}\n",
        RESILIENCE: "---\ntags: [구조/기준]\n---\n# 기준-2-01: 송신자 브랜치별 장애 격리\n",
    }.items():
        put(checkout, f"demo/{path}", text)
    sha = commit(checkout, "demo/spec")
    params = IntegratedReviewActivityInput("wf-integrated-check", "demo", str(checkout), 7,
                                           gate.spec_digest(checkout / "demo"), sha, merged=["release-review"])
    record = specs.parse_cycle_text((FIXTURES / "C-6.md").read_text())
    output = {**record["integrated"], "digest": params.digest, "summary": "통합 충돌을 확인했습니다.", "previous": [],
              "directions": [_direction([1], EXPERIENCE, EXPERIENCE_HEADING, "release-review", RELEASE, "REQ-61"),
                             _direction([2, 3, 4], INTAKE, INTAKE_HEADING, "intake-resilience", RESILIENCE, "REQ-25")]}
    del output["pins"]
    return root, checkout, params, output


@pytest.mark.asyncio
async def test_packets_are_reviewed_four_at_a_time_and_joined_in_order(review, monkeypatch):
    root, _, params, _ = review
    bundle = spec_graph.bundle
    monkeypatch.setattr(spec_graph, "bundle", lambda *a, **kw: bundle(*a, **{**kw, "max_chars": 1}))
    four, order, finished = asyncio.Event(), [], []
    active = peak = 0

    async def pane(*, node, cwd, result_path, **_):
        nonlocal active, peak
        order.append((node, cwd, result_path))
        mine = len(order)
        active += 1
        peak = max(peak, active)
        if active == 4:
            four.set()
        await asyncio.wait_for(four.wait(), 5)
        await asyncio.sleep(0.02 * (4 - mine % 4))  # finish out of order
        active -= 1
        finished.append(node)
        return {"summary": f"{node} 확인", "digest": params.digest, "verdict": "pass", "findings": [], "directions": [], "previous": []}

    monkeypatch.setattr(integrated_review, "run_interactive_node", pane)
    result = await run_integrated_review(params, root=root)
    count = len(order)
    assert peak == 4 and count > 4 and all(len(set(column)) == count for column in zip(*order))
    names = [f"integrated_review-part-{n} 확인" for n in range(1, count + 1)]
    assert result["summary"] == " ".join(names) and [f"{node} 확인" for node in finished] != names


@pytest.mark.asyncio
async def test_a_failed_packet_lets_started_ones_finish_and_a_limit_never_hides_an_unknown_result():
    started, drained = [], []
    ready = asyncio.Event()

    async def packet(i, _):
        started.append(i)
        if i == 3:
            ready.set()
        await ready.wait()
        if i == 0:
            raise ProviderLimitError("limit")
        if i == 3:
            raise RuntimeError("no adoptable result")
        drained.append(i)

    with pytest.raises(RuntimeError, match="no adoptable result"):
        await integrated_review._parallel_packets(range(8), packet)
    assert started == [0, 1, 2, 3] and drained == [1, 2]


@pytest.mark.asyncio
async def test_an_unusable_final_packet_stops_the_batch_and_is_not_hidden_by_a_limit():
    started = []

    async def packet(i, _):
        started.append(i)
        await asyncio.sleep(0)
        raise ProviderLimitError("limit") if i == 0 else integrated_review._UnusablePacket({"summary": "확인 불가"})

    with pytest.raises(integrated_review._UnusablePacket):
        await integrated_review._parallel_packets(range(8), packet)
    assert started == [0, 1, 2, 3]


def _run(review, fake_hc_cls, *replies):
    root, _, params, _ = review
    result_path = results_dir(params.workflow_id, root=root) / f"integrated_review_r{params.cycle}.json"

    def on_send(hc, _pane, _message):
        reply = replies[min(len(hc.sent) - 1, len(replies) - 1)]
        result_path.write_text(reply if isinstance(reply, str) else json.dumps(reply), encoding="utf-8")

    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_send)
    return hc, run_integrated_review(params, hc=hc, root=root)


def _prompt(review):
    root, _, params, _ = review
    return (run_dir(params.workflow_id, root=root) / "prompts" / f"integrated_review_r{params.cycle}.md").read_text()


@pytest.mark.asyncio
async def test_full_review_corrects_exact_errors_and_stages_read_only_contract(review, fake_hc_cls):
    root, checkout, params, good = review
    put(root, "contracts.json", '{"exact": ["contract_violation"]}')
    config(root, [{"id": "core-mailbox", "path": "contracts.json", "pointer": "/exact"}])
    params.contract_references = pin_contract_references(root, "demo")
    good["directions"][1]["references"] = [{"path": "core-mailbox", "heading": ""}]
    invalid = deepcopy(good)
    invalid["directions"][0]["authority"]["heading"] = "존재하지 않는 절"
    invalid["directions"][0]["references"] = [{"path": "invented-contract", "heading": ""},
                                               {"path": "spec/absent.md", "heading": ""}]
    invalid["directions"][0]["changes"][0]["feature"] = "mailbox-intake"
    invalid["directions"][1]["resolves"] = [2, 3]
    hc, run = _run(review, fake_hc_cls, invalid, good)
    result = await run
    assert result == {**good, "terms": TERMS_DIGEST, "pins": {}}
    assert len(hc.launched) == 1 and len(hc.sent) == 2
    correction = hc.sent[1]
    assert "directions[1].authority.heading: no heading '존재하지 않는 절'" in correction
    assert "unsupplied external contract ID 'invented-contract'" in correction
    assert "no pinned project file 'spec/absent.md'" in correction
    assert "expected 'release-review'" in correction and "findings[4]: medium" in correction
    prompt = _prompt(review)
    assert "pf-spec-macro-review" in prompt and "pf-spec-graph" in prompt
    assert '"base_commit": ""' in prompt and '"scope": "full"' in prompt
    result_path = run_dir(params.workflow_id, root=root) / "integrated-review-7/contracts/core-mailbox.json"
    assert "contracts/core-mailbox.json" in prompt and not result_path.is_relative_to(checkout)
    assert json.loads(result_path.read_bytes()) == ["contract_violation"]
    assert result_path.stat().st_mode & 0o777 == 0o444
    assert not git(checkout, "status", "--porcelain")


@pytest.mark.asyncio
async def test_integrated_review_reads_cycle_terms_not_merged_terms(review, fake_hc_cls):
    _, checkout, params, good = review
    path = "demo/spec/용어.md"
    put(checkout, path, (checkout / path).read_text() + "\n새 판본입니다.\n")
    params.terms_commit = params.commit
    params.commit = commit(checkout, path)
    params.digest = good["digest"] = gate.spec_digest(checkout / "demo")
    _, run = _run(review, fake_hc_cls, good)
    assert (await run)["terms"] == TERMS_DIGEST


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["invalid-directions", "invalid-json"])
async def test_exhausted_correction_keeps_the_review_core(review, fake_hc_cls, last):
    _, _, _, good = review
    bad = deepcopy(good)
    bad["directions"][0]["needs_owner"] = True  # missing question is a frozen-schema error
    corrected = {**bad, "findings": [{**good["findings"][0], "text": "수정 시도를 다시 확인했습니다."},
                                    *good["findings"][1:]]}
    hc, run = _run(review, fake_hc_cls, bad, corrected if last == "invalid-directions" else "{")
    output = await run
    assert len(hc.sent) == 2 and len(hc.launched) == 1
    assert "a question is required exactly when needs_owner is true" in hc.sent[1]
    assert output["findings"] == (corrected if last == "invalid-directions" else good)["findings"]
    assert output["directions"] == []
    assert output["stop_reason"] == "invalid_directions" and output["verdict"] == "fail"
    if last == "invalid-directions":
        assert "a question is required exactly when needs_owner is true" in output["rejection"]
    else:
        assert output["rejection"]
    assert "previous" not in output
    assert schemas.result_validator.get() is None


@pytest.mark.asyncio
async def test_owner_question_requires_an_owner_page_change(review, fake_hc_cls):
    _, _, _, valid = review
    valid["directions"] = [{**valid["directions"][0], "resolves": [1, 2, 3, 4],
                            "authority": {"kind": "shared", "path": "", "heading": ""},
                            "changes": [], "needs_owner": True, "question": "인계 규칙을 어디에서 확정할까요?"}]
    valid["verdict"] = "pass"
    fixed = deepcopy(valid)
    fixed["directions"][0]["question"] += (" 1. Outline을 그대로 둡니다: 인계 문서를 지금 문장에 맞춥니다. "
                                           "2. Outline에 인계 규칙을 더합니다.")
    fixed["directions"][0]["changes"] = [{"feature": "", "path": "spec/개요.md", "requirement": "none",
                                         "action": "소유자 답변에 맞게 Outline을 수정합니다."}]
    hc, run = _run(review, fake_hc_cls, valid, fixed)
    assert await run == {**fixed, "terms": TERMS_DIGEST, "verdict": "fail", "pins": {}}
    assert len(hc.sent) == 2 and "ask the owner only for a change" in hc.sent[1]
    assert "'1. Outline을 그대로 둡니다: <" in hc.sent[1]  # keeping the approved Outline comes first


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_directions", [False, True])
async def test_unknown_feature_retains_review_as_featureless_finding(review, fake_hc_cls, invalid_directions):
    raw = deepcopy(review[-1])
    raw["findings"][0]["feature"] = "retired-feature"
    if invalid_directions:
        raw["directions"] = []
    hc, run = _run(review, fake_hc_cls, raw, raw)
    output = await run
    assert output["findings"] == [{**raw["findings"][0], "feature": ""}, *raw["findings"][1:]]
    assert output.get("stop_reason") == ("invalid_directions" if invalid_directions else None)
    assert len(hc.sent) == (2 if invalid_directions else 1)


@pytest.mark.asyncio
async def test_bad_review_digest_is_not_an_invalid_directions_stop(review, fake_hc_cls):
    _, _, _, good = review
    hc, run = _run(review, fake_hc_cls, {**good, "digest": "sha256:" + "0" * 64})
    with pytest.raises(PaneOutputError, match="digest mismatch"):
        await run
    assert len(hc.sent) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("statuses", "verdict"), [("resolved obsolete", "pass"), ("partial unresolved", "fail")])
async def test_prior_coverage_and_open_directions_prevent_convergence(review, fake_hc_cls, statuses, verdict):
    _, checkout, params, good = review
    project_dir = checkout / "demo"
    first = fixtures.story(project_dir, 1, question="어떤 기준인가요?", words=["기준 문서를 따릅니다."], decision="기준을 따른다.")
    second = fixtures.story(project_dir, 2, question="어떻게 인계할까요?", words=["승인"], decision="인계 형식")
    waiting = fixtures.open_question(project_dir, 3)
    params.commit = commit(checkout, "demo/결정")
    params.pins = fixtures.review_pins(project_dir, commit=params.commit)
    params.goals = {"release-review": "인계 형식을 맞춥니다."}
    params.directions = {f"I-6-{n}": {**row, "id": f"I-6-{n}", "status": "unresolved", "outline": False, "note": "", "question_id": fixtures.sid(n)}
                         for n, row in enumerate(good["directions"], 1)}
    new = {**good, "verdict": "pass", "directions": [], "findings": [], "previous": [
        {"id": did, "status": status, "note": "현재 경계에서 대조했습니다."}
        for did, status in zip(params.directions, statuses.split(), strict=True)
    ]}
    wrong = {**new, "previous": [new["previous"][0], {**new["previous"][1], "id": "I-5-1"}]}
    hc, run = _run(review, fake_hc_cls, wrong, new)
    result = await run
    assert len(hc.sent) == 2 and "missing open directions: I-6-2" in hc.sent[1]
    assert "unexpected direction IDs: I-5-1" in hc.sent[1]
    assert result["previous"] == new["previous"] and result["verdict"] == verdict
    prompt = _prompt(review)
    from stub_spec_review import review_data

    data = review_data(prompt)
    assert data["open_directions"] == params.directions and data["goals"] == params.goals
    assert data["intent_pins"]["outline_approval"] == "승인-2"
    assert data["owner_answers"]["결정-001"]["path"] == first.relative_to(project_dir).as_posix()
    assert data["owner_answers"]["결정-002"]["path"] == second.relative_to(project_dir).as_posix()
    assert "결정-003" not in data["owner_answers"] and waiting.name not in prompt


@pytest.mark.asyncio
async def test_integrated_review_rules_once_on_each_feature_inbox_entry(review, fake_hc_cls):
    _, _, params, good = review
    params.inbox = [{"id": "C7-inbox-1", "feature": "release-review", "kind": "question", "text": "어느 값을 쓸까요?"},
                    {"id": "C7-inbox-2", "feature": "intake-resilience", "kind": "outline_proposal", "text": "예외를 추가할까요?"}]
    good["directions"][0]["decided"] = "기존 값을 유지합니다. 예외가 없어 새 값은 도입하지 않습니다."
    good["inbox_rulings"] = [{"id": "C7-inbox-1", "direction": 1, "reason": ""},
                             {"id": "C7-inbox-2", "direction": 0, "reason": "승인된 예외만 명시해 주세요."}]
    invalid = {**good, "inbox_rulings": good["inbox_rulings"][:1] * 2}
    hc, run = _run(review, fake_hc_cls, invalid, good)
    result = await run
    assert len(hc.sent) == 2 and "rule exactly once" in hc.sent[1]
    assert result["inbox_rulings"] == good["inbox_rulings"] and result["directions"] == good["directions"]


@pytest.mark.asyncio
async def test_a_proposal_that_needs_no_change_does_not_fail_the_review(review, fake_hc_cls):
    _, _, params, good = review
    params.inbox = [{"id": "C7-inbox-1", "feature": "release-review", "kind": "outline_proposal", "text": "링크를 더할까요?"}]
    done = {**good, "verdict": "pass", "directions": [],
            "findings": [{**row, "severity": "low"} for row in good["findings"]],
            "inbox_rulings": [{"id": "C7-inbox-1", "direction": 0, "reason": "이미 링크되어 있어 더 고칠 것이 없습니다."}]}
    _, run = _run(review, fake_hc_cls, {**done, "verdict": "fail"})
    assert (await run)["verdict"] == "pass"  # notes alone leave nothing to repair


@pytest.mark.asyncio
async def test_a_changed_term_reaches_the_reviewer_of_an_unconfirmed_pass(review, fake_hc_cls):
    from stub_spec_review import review_data

    _, checkout, params, good = review
    terms = checkout / "demo/spec/용어.md"
    params.base_commit = params.commit
    terms.write_text(terms.read_text() + "\n한 줄을 더합니다.\n")
    params.commit = commit(checkout, "demo/spec")
    params.digest = gate.spec_digest(checkout / "demo")
    params.rechecks = ["release-review"]
    _, run = _run(review, fake_hc_cls, {**good, "digest": params.digest})
    await run
    assert review_data(_prompt(review))["rechecks"] == {"release-review": ["용어.md"]}


@pytest.mark.parametrize(("variant", "finding_count"), [("B", 27), ("C", 24), ("D", 27)])
def test_normalized_experiment_packets(variant, finding_count):
    recorded = json.loads((FIXTURES / f"{variant}-directions.json").read_bytes())
    directions = [{key: value for key, value in row.items() if key != "id"} for row in recorded]
    for row in directions:
        for item in [row["authority"], *row["references"], *row["changes"]]:
            item["path"] = item["path"].replace("spec/features/", "spec/기능/")
    files = {}
    external = {"core-git-mailbox", "operationkit-mailbox"}
    covered = {n for row in directions for n in row["resolves"]}
    # Path/heading-only fixture made from the experiment citations. Use the unchanged
    # direction packets, with finding positions/severity sufficient for the coverage check.
    for row in directions:
        for change in row["changes"]:
            files.setdefault(change["path"], b"")
        for citation in [row["authority"], *row["references"]]:
            path = citation["path"]
            if path and path not in external:
                files[path] = files.get(path, b"") + f"## {citation['heading']}\n".encode()
    packet = {"summary": "통합 충돌을 확인했습니다.", "digest": "sha256:" + "a" * 64,
              "verdict": "fail", "previous": [], "directions": directions, "findings": [
                  {"feature": "", "level": "outline", "requirement": "none", "text": "검토 사항",
                   "severity": "medium" if n in covered else "low"} for n in range(1, finding_count + 1)
              ]}
    schemas.validate_node_result("integrated_review", packet)
    _validate_review_directions(packet, files, set(FEATURES), external, set())
    path = directions[0]["changes"][0]["path"]
    del files[path]
    with pytest.raises(ValueError, match="no reviewed spec file"):
        _validate_review_directions(packet, files, set(FEATURES), external, set())
