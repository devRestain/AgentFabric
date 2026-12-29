"""Pinned Specs links in the WorkRun requirement context."""

from productforge import specs
from productforge.acceptance import description, load_spec_files, parse_acceptance
from productforge.work_activities import _requirement_packet, _spec_context
from spec_tree import req_doc, rule_doc
from test_build_git_ops import _git
from test_specs import (
    SAVE_REQ_200_PATH,
    SEARCH_REQ_100_PATH,
    SEARCH_REQ_101_PATH,
    SEARCH_RULE_1_PATH,
    SEARCH_RULE_2_PATH,
    make_project,
    write,
)


def test_work_context_handles_inline_code_reference_labels_and_inline_link_collisions(tmp_path):
    specs_repo = tmp_path / "specs-repo"
    project = make_project(specs_repo, "demo")
    write(
        project,
        f"spec/{SEARCH_REQ_100_PATH}",
        req_doc(
            "REQ-100",
            "제목으로 찾기",
            "- AC-100-1: 결과 수는 [`limits`]를 따르고 정렬은 [비율](기준/기준-1-02-순서.md)을 따른다.\n"
            "  - Verify: 한도보다 많은 글을 넣고 결과 수와 순서를 확인한다.\n\n"
            "[`limits`]: 기준/기준-1-01-한도.md\n"
            "[비율]: 기준/기준-1-03-비율.md\n",
            ground="Outline 1장",
        ),
    )
    write(
        project,
        f"spec/{SEARCH_REQ_101_PATH}",
        req_doc(
            "REQ-101",
            "빈 결과",
            "- AC-101-1: 요청 한도는 [비율]을 따르고 [result  limit]도 따른다. \\[`limits`]는 글자다.\n"
            "  - Verify: 연속 요청의 비율 제한을 확인한다.\n\n"
            "[`limits`]: 기준/기준-1-01-한도.md\n"
            "[비율]: 기준/기준-1-03-비율.md\n"
            "[result limit]: 기준/기준-1-04-결과.md\n",
            ground="Outline 1장",
        ),
    )
    write(project, f"spec/{SEARCH_RULE_1_PATH}", rule_doc("기준-1-01", "한도", "최대 결과 수는 25개다."))
    write(project, f"spec/{SEARCH_RULE_2_PATH}", rule_doc("기준-1-02", "순서", "최신순으로 정렬한다."))
    write(project, "spec/features/1-검색/기준/기준-1-03-비율.md", rule_doc("기준-1-03", "비율", "분당 10회다."))
    write(project, "spec/features/1-검색/기준/기준-1-04-결과.md", rule_doc("기준-1-04", "결과", "결과 상한이다."))
    write(
        project,
        f"spec/{SAVE_REQ_200_PATH}",
        req_doc(
            "REQ-200",
            "저장",
            "- AC-200-1: 메모를 저장한다.\n  - Verify: 새 메모가 보인다.\n",
            ground="Outline 2장",
        ),
    )
    assert specs.outline_check(project) == []
    _git(specs_repo, "init", "-q")
    _git(specs_repo, "add", "--", "demo")
    _git(specs_repo, "-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "spec")
    sha = _git(specs_repo, "rev-parse", "HEAD")
    ids = ["ac-100-1", "ac-101-1"]
    acs = parse_acceptance(load_spec_files(specs_repo, sha, "demo"))
    spec = {"acceptance_criteria": [{"criterion_id": cid, "description": description(acs[cid.upper()])}
                                    for cid in ids]}
    resolution = {"project": "demo", "specs_repo": str(specs_repo), "input_pins": {"specs": {"ref": f"Specs@{sha}"}}}
    context = _spec_context(resolution, spec, ids)
    assert context.keys() == {"pin", "criteria"}
    for req, expected, excluded in (("REQ-100", ("25개", "최신순"), "분당 10회"),
                                    ("REQ-101", ("분당 10회", "결과 상한"), "25개")):
        sections, refs = _requirement_packet(resolution, [{"req": req}])
        combined = sections[req] + "\n".join(refs.values())
        for piece in expected:
            assert piece in combined
        assert excluded not in combined
