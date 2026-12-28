"""Pinned Specs links in the WorkRun requirement context."""

from productforge import specs
from productforge.acceptance import load_spec_files, parse_acceptance
from productforge.work_activities import _requirement_packet, _spec_context
from test_build_git_ops import _git
from test_specs import make_project, write


def test_work_context_handles_inline_code_reference_labels_and_inline_link_collisions(tmp_path):
    specs_repo = tmp_path / "specs-repo"
    project = make_project(specs_repo, "demo")
    write(
        project,
        "spec/features/search/requirements.md",
        """# 검색

## REQ-100: 검색

- AC-100-1: 결과 수는 [`limits`]를 따르고 정렬은 [비율](details/order.md)을 따른다.
  - Verify: 한도보다 많은 글을 넣고 결과 수와 순서를 확인한다.

## REQ-101: 속도

- AC-101-1: 요청 한도는 [비율]을 따르고 [result  limit]도 따른다. \\[`limits`]는 글자다.
  - Verify: 연속 요청의 비율 제한을 확인한다.

[`limits`]: details/limits.md
[비율]: details/rate.md
[result limit]: details/result.md
""",
    )
    write(project, "spec/features/search/details/limits.md", "# 한도\n\n최대 결과 수는 25개다.\n")
    write(project, "spec/features/search/details/rate.md", "# 비율\n\n분당 10회다.\n")
    write(project, "spec/features/search/details/result.md", "# 결과\n\n결과 상한이다.\n")
    write(project, "spec/features/save-note/requirements.md", "# 저장\n\n## REQ-200: 저장\n\n- AC-200-1: 메모를 저장한다.\n  - Verify: 새 메모가 보인다.\n")
    assert specs.outline_check(project) == []
    _git(specs_repo, "init", "-q")
    _git(specs_repo, "add", "--", "demo")
    _git(specs_repo, "-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "spec")
    sha = _git(specs_repo, "rev-parse", "HEAD")
    ids = ["ac-100-1", "ac-101-1"]
    acs = parse_acceptance(load_spec_files(specs_repo, sha, "demo"))
    spec = {"acceptance_criteria": [{"criterion_id": cid, "description": f"{cid.upper()}: {acs[cid.upper()]['text']}"}
                                    for cid in ids]}
    resolution = {"project": "demo", "specs_repo": str(specs_repo), "input_pins": {"specs": {"ref": f"Specs@{sha}"}}}
    context = _spec_context(resolution, spec, ids)
    assert context.keys() == {"pin", "criteria"}
    for req, names, expected, excluded in (("REQ-100", ["limits", "order"], "25개", "분당 10회"),
                                           ("REQ-101", ["rate", "result"], "분당 10회", "25개")):
        sections, refs = _requirement_packet(resolution, [{"req": req}])
        assert expected not in sections[req]
        rows = [line.split("\t") for line in refs["index.tsv"].splitlines()[1:]]
        assert {key.partition("#")[0] for key, _, _ in rows} == {f"features/search/details/{n}.md" for n in names}
        assert all(source == req for _, _, source in rows)
        text = "".join(refs[name] for _, name, _ in rows)
        assert expected in text and excluded not in text
