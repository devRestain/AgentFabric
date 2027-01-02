"""Acceptance parsing and exact-commit Specs reads for four-level specs."""

import os
import subprocess

import pytest

from productforge.acceptance import (
    load_spec_files,
    mapped_sections,
    parse_acceptance,
    requirement_material,
    select_requirements,
)
from spec_tree import TERMS, feature_doc, owner_page, req_doc, rule_doc

SPEC = """---
tags: [구조/요구사항]
---
# REQ-3: Save work
- AC-3-1: Save the document.
  - Verify: `$ save document` exits 0 and shows `Saved` in the `list` view.
- AC-3-2: Show the saved title.
  - Verify: The title appears in the list.
"""


def parse(text=SPEC):
    return parse_acceptance([("기능/1-behavior/REQ-3-Save-work.md", text.encode())])


def requirement_sections(files, req_ids, *, story_files=None, contracts=None):
    material = requirement_material(files, req_ids, story_files=story_files or {}, contracts=contracts or {})
    return select_requirements(material, req_ids)[0]


def mapped(
    search_reqs: dict[str, str],
    *,
    save_reqs: dict[str, str] | None = None,
    search_rules: dict[str, str] | None = None,
    save_rules: dict[str, str] | None = None,
    external: str | None = None,
) -> list[tuple[str, bytes]]:
    """Build a minimal four-level spec snapshot for acceptance packet tests."""
    save_reqs = save_reqs if save_reqs is not None else {
        "REQ-200-Save.md": req_doc("REQ-200", "Save", "Body\n", ground="개요 1장")
    }
    search_rules = search_rules or {}
    save_rules = save_rules or {}
    extra_links = "- [외부 규칙](외부-규칙.md): 외부 규칙.\n" if external is not None else ""
    files: dict[str, str | bytes] = {
        "개요.md": owner_page({"search": "search", "save": "save"}, extra_links=extra_links),
        "용어.md": TERMS,
        "기능/1-search/1-search.md": feature_doc(
            1, "search", fid="search", band=(100, 199), summary="Search.",
            req_links=[(name[:-3], name) for name in sorted(search_reqs)],
            rule_links=[(name[:-3], f"기준/{name}") for name in sorted(search_rules)],
        ),
        "기능/2-save/2-save.md": feature_doc(
            2, "save", fid="save", band=(200, 299), summary="Save.",
            req_links=[(name[:-3], name) for name in sorted(save_reqs)],
            rule_links=[(name[:-3], f"기준/{name}") for name in sorted(save_rules)],
        ),
    }
    if external is not None:
        files["외부-규칙.md"] = external
    for name, text in search_reqs.items():
        files[f"기능/1-search/{name}"] = text
    for name, text in save_reqs.items():
        files[f"기능/2-save/{name}"] = text
    for name, text in search_rules.items():
        files[f"기능/1-search/기준/{name}"] = text
    for name, text in save_rules.items():
        files[f"기능/2-save/기준/{name}"] = text
    return [(name, text.encode("utf-8") if isinstance(text, str) else text) for name, text in sorted(files.items())]


def packet(files, *ids):
    return select_requirements(requirement_material(files, list(ids), story_files={}, contracts={}), list(ids))


def test_command_split_and_observable_criterion():
    criteria = parse()
    assert criteria["AC-3-1"] == {
        "id": "AC-3-1", "req": "REQ-3", "text": "Save the document.",
        "verify": "`$ save document` exits 0 and shows `Saved` in the `list` view.",
        "command": "save document", "expected": "exits 0 and shows `Saved` in the `list` view.",
    }
    assert criteria["AC-3-2"]["command"] is None
    assert criteria["AC-3-2"]["expected"] == "The title appears in the list."


@pytest.mark.parametrize("verify,command,expected", [
    ("`make test`", None, "`make test`"),
    ("`stderr` shows `$ false`", None, "`stderr` shows `$ false`"),
    ("`$ ! false`", "! false", "exit 0"),
    ("  `$ make test`  exits 0.  ", "make test", "exits 0."),
    ("``$ echo `date` `` yields a date with `digits`.", "echo `date` ", "yields a date with `digits`."),
    ("`` $ echo `date` `` passes.", "echo `date`", "passes."),
    ("The `Saved` label appears.", None, "The `Saved` label appears."),
    ("`make test", None, "`make test"),
])
def test_verify_forms(verify, command, expected):
    text = "# REQ-1: Save\n- AC-1-1: Saved.\n  - Verify: " + verify + "\n"
    criterion = parse(text)["AC-1-1"]
    assert criterion["command"] == command
    assert criterion["expected"] == expected


@pytest.mark.parametrize("verify,test,live,command", [
    ("**시험 환경:** 가짜로 확인. **운영 승인 뒤 실제 환경:** 실물로 확인.", "**시험 환경:** 가짜로 확인.", "실물로 확인.", None),
    ("시험 환경 확인: 모의로 본다. 운영 승인 뒤 실제 확인: 저장소로 본다.", "시험 환경 확인: 모의로 본다.", "저장소로 본다.", None),
    ("모의로 본다. 운영 승인 뒤 실제 운영 환경에서는 저장소로 본다.", "모의로 본다.", "저장소로 본다.", None),
    ("`$ true` passes. **운영 승인 뒤 실제 환경:** 실물로 확인.", "`$ true` passes.", "실물로 확인.", "true"),
    ("**운영 승인 뒤 실제 환경:** 실물로만 확인.", "**운영 승인 뒤 실제 환경:** 실물로만 확인.", None, None),
    ("시험 통과. **운영 승인 뒤 실제 확인**: 실물 확인.", "시험 통과.", "실물 확인.", None),
    ("시험 통과. **운영 승인 뒤 실제 운영 환경에서는** 실물 확인.", "시험 통과.", "실물 확인.", None),
    ("**시험 저장소에서 확인한다.** **운영 승인 뒤 실제 환경:** 실물 확인.", "**시험 저장소에서 확인한다.**", "실물 확인.", None),
    ("출력에서 \\` 문자를 확인한다. 운영 승인 뒤 실제 환경: `status`를 본다.", "출력에서 \\` 문자를 확인한다.", "`status`를 본다.", None),
    ("`$ true` 운영 승인 뒤 실제 환경: 실물 확인.", "`$ true`", "실물 확인.", "true"),
    ('`$ true` passes. 안내문: "끝. 운영 승인 뒤 실제 환경: 없음".', '`$ true` passes. 안내문: "끝. 운영 승인 뒤 실제 환경: 없음".', None, "true"),
    ("모의 CLI(`status`) 운영 승인 뒤 실제 환경: 없음 문구를 본다.", "모의 CLI(`status`) 운영 승인 뒤 실제 환경: 없음 문구를 본다.", None, None),
    ("시험 통과. **운영 승인 뒤 실제 환경: **", "시험 통과. **운영 승인 뒤 실제 환경: **", None, None),
    ("시험 통과. 운영 승인 뒤 실제 환경:", "시험 통과. 운영 승인 뒤 실제 환경:", None, None),
    ("**시험 환경:** **운영 승인 뒤 실제 환경:** 실물 확인.", "**시험 환경:** **운영 승인 뒤 실제 환경:** 실물 확인.", None, None),
    ("출력에 운영 승인 뒤 실제 환경: 미설정이 보인다.", "출력에 운영 승인 뒤 실제 환경: 미설정이 보인다.", None, None),
    ("`$ echo '끝. 운영 승인 뒤 실제 환경: 없음'` passes. 운영 승인 뒤 실제 환경: 실물 확인.",
     "`$ echo '끝. 운영 승인 뒤 실제 환경: 없음'` passes.", "실물 확인.", "echo '끝. 운영 승인 뒤 실제 환경: 없음'"),
    ("실제 환경과 같은 설정으로 시험한다.", "실제 환경과 같은 설정으로 시험한다.", None, None),
])
def test_the_real_part_of_a_verify_is_kept_apart(verify, test, live, command):
    row = parse_acceptance([("x.md", f"# REQ-1: 가\n- AC-1-1: 나\n  - Verify: {verify}\n".encode())])["AC-1-1"]
    assert (row["verify"], row.get("live"), row["command"]) == (test, live, command)


def test_multiple_files_crlf_and_non_markdown_ignored():
    files = [("기능/1-a/REQ-3-Save.md", SPEC.replace("\n", "\r\n").encode()),
             ("기능/1-a/REQ-4-Other.md", SPEC.replace("REQ-3", "REQ-4").replace("AC-3-", "AC-4-").encode()),
             ("image.bin", b"\xff")]
    result = parse_acceptance(files)
    assert list(result) == ["AC-3-1", "AC-3-2", "AC-4-1", "AC-4-2"]
    assert result["AC-4-1"]["req"] == "REQ-4"


@pytest.mark.parametrize("opening,closing", [("```markdown", "```"), ("  ~~~~md", "  ~~~~~")])
def test_fenced_examples_ignored_like_gate(opening, closing):
    fake = "# REQ-9: Fake\n- AC-9-1: Fake.\n  - Verify: Fake.\n"
    text = f"{opening}\n{fake}```not a close\n{closing}\n{SPEC}"
    assert list(parse(text)) == ["AC-3-1", "AC-3-2"]
    with pytest.raises(ValueError, match="no requirements found"):
        parse(f"{opening}\n{fake}{closing}\n")


def test_verify_in_fence_cannot_satisfy_ac():
    text = "# REQ-1: Save\n- AC-1-1: Saved.\n```\n  - Verify: `save`\n```\n"
    with pytest.raises(ValueError, match="missing non-empty Verify"):
        parse(text)


@pytest.mark.parametrize("text,fragment", [
    ("# REQ-1: Save\n", "no acceptance criteria"),
    ("- AC-1-1: Saved.\n  - Verify: It appears.\n", "no matching parent REQ"),
    (SPEC.replace("AC-3-1", "AC-2-1"), "no matching parent REQ"),
    (SPEC + "\n# REQ-3: Again\n", "duplicate REQ-3"),
    (SPEC + "- AC-3-1: Again.\n", "duplicate AC-3-1"),
    (SPEC + "  - Verify: Again.\n", "duplicate Verify"),
    (SPEC.replace("# REQ-3", "## REQ-3"), "malformed REQ"),
    (SPEC.replace("- AC-3-1", "  - AC-3-1"), "malformed AC"),
    (SPEC.replace("  - Verify:", "- Verify:"), "malformed Verify"),
    (SPEC.replace("`$ save document` exits 0 and shows `Saved` in the `list` view.", "``"), "empty Verify"),
    (SPEC.replace("$ save document", "$ "), "empty marked command"),
    (SPEC + "```\n", "unclosed code fence"),
    (SPEC + "\n# Other\n  - Verify: Stray.\n", "Verify has no matching AC"),
])
def test_ambiguous_or_incomplete_spec_rejected(text, fragment):
    with pytest.raises(ValueError) as error:
        parse(text)
    assert fragment in str(error.value)


def test_utf8_and_multiple_parse_problems():
    with pytest.raises(ValueError, match="UTF-8"):
        parse_acceptance([("bad.md", b"\xff")])
    with pytest.raises(ValueError) as error:
        parse_acceptance([
            ("기능/1-a/REQ-1-Save.md", b"# REQ-1: Save\n- AC-1-1: Saved.\n"),
            ("기능/1-a/REQ-2-List.md", b"# REQ-2: List\n"),
        ])
    assert "REQ-2: no acceptance criteria" in str(error.value)
    assert "AC-1-1: missing non-empty Verify" in str(error.value)


@pytest.fixture
def specs_repo(tmp_path):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                              capture_output=True, env=env).stdout.decode().strip()
    git("init")
    directory = tmp_path / "example/spec"
    directory.mkdir(parents=True)
    (directory / "behavior.md").write_bytes(SPEC.encode())
    (directory / "nested").mkdir()
    (directory / "nested/code ` and space.md").write_bytes(b"content\x00")
    (directory / "asset.bin").write_bytes(b"\xff")
    (tmp_path / "example/other.md").write_text("not a spec")
    git("add", "--", "example/spec/behavior.md", "example/spec/nested/code ` and space.md",
        "example/spec/asset.bin", "example/other.md")
    git("commit", "-m", "Initial Specs")
    return tmp_path, git, git("rev-parse", "HEAD")


def test_load_files_at_exact_sha_ignores_later_commit_and_dirty_checkout(specs_repo):
    repo, git, sha = specs_repo
    original = load_spec_files(repo, sha, "example")
    assert original == [("behavior.md", SPEC.encode()), ("nested/code ` and space.md", b"content\x00")]
    path = repo / "example/spec/behavior.md"
    path.write_text("later version")
    git("add", "--", "example/spec/behavior.md")
    git("commit", "-m", "Later Specs")
    newer = git("rev-parse", "HEAD")
    path.write_text("uncommitted content")
    (repo / "example/spec/untracked.md").write_text("ignored")
    before = git("status", "--porcelain")
    assert load_spec_files(repo, sha, "example") == original
    assert load_spec_files(repo, newer, "example")[0] == ("behavior.md", b"later version")
    assert path.read_text() == "uncommitted content"
    assert git("rev-parse", "HEAD") == newer
    assert git("status", "--porcelain") == before


@pytest.mark.parametrize("sha,project", [("HEAD", "example"), ("--help", "example"),
                                        ("a" * 40, "../example"), ("a" * 40, "main")])
def test_load_rejects_unpinned_or_escaping_input(tmp_path, sha, project):
    with pytest.raises(ValueError):
        load_spec_files(tmp_path, sha, project)


def test_load_missing_revision_project_or_repository(specs_repo):
    repo, _git, sha = specs_repo
    for root, revision, project in ((repo, "0" * 40, "example"),
                                    (repo, sha, "missing"), (repo / "missing", sha, "example")):
        with pytest.raises(ValueError):
            load_spec_files(root, revision, project)


def test_load_requires_commit_not_tree_object(specs_repo):
    repo, git, _sha = specs_repo
    with pytest.raises(ValueError, match="commit object"):
        load_spec_files(repo, git("rev-parse", "HEAD^{tree}"), "example")


def test_load_rejects_symlink_markdown(specs_repo):
    repo, git, _sha = specs_repo
    (repo / "example/spec/link.md").symlink_to("behavior.md")
    git("add", "--", "example/spec/link.md")
    git("commit", "-m", "Linked file")
    with pytest.raises(ValueError, match="ordinary Markdown file"):
        load_spec_files(repo, git("rev-parse", "HEAD"), "example")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("opening,closing", [("```markdown", "````"), ("  ~~~~md", "   ~~~~~")])
def test_requirement_sections_preserve_exact_markdown_and_respect_fences(newline, opening, closing):
    body = (
        "# REQ-100: Whitespace\n"
        "Tabs and spaces differ.  \n\n"
        "### Details\n"
        f"{opening}\n"
        "# REQ-109: Example only\n# Still inside the fence\n"
        "```not a close\n"
        f"{closing}\n"
        "- AC-100-1: Preserve it.\n  - Verify: Exactly.\n"
    )
    req100 = ("---\ntags: [구조/요구사항]\n---\n" + body).replace("\n", newline)
    req200 = "---\ntags: [구조/요구사항]\n---\n# REQ-200: Other\nBody without final newline"
    files = [*mapped({"REQ-100-Whitespace.md": req100}, save_reqs={"REQ-200-Other.md": req200}),
             ("ignored.bin", b"\xff")]
    assert mapped_sections(files, ["REQ-200", "REQ-100", "REQ-200"]) == {
        "REQ-200": "# REQ-200: Other\nBody without final newline",
        "REQ-100": body.replace("\n", newline),
    }
    assert list(mapped_sections(files, ["REQ-200", "REQ-100"])) == ["REQ-200", "REQ-100"]


def test_requirement_sections_reject_missing_duplicate_or_invalid_sources():
    files = mapped({"REQ-100-Save.md": req_doc("REQ-100", "Save", "- AC-100-1: Ok.\n  - Verify: Ok.\n")})
    with pytest.raises(ValueError, match="Missing cited requirement: REQ-108"):
        requirement_sections(files, ["REQ-108", "REQ-109"])
    fenced = mapped({"REQ-100-Save.md": "---\ntags: [구조/요구사항]\n---\n```\n# REQ-100: Save\n```\n"})
    with pytest.raises(ValueError, match="missing '# REQ-100: <title>'"):
        requirement_sections(fenced, ["REQ-100"])
    bad_utf8 = mapped({"REQ-100-Save.md": b"\xff"})
    with pytest.raises(ValueError, match="UTF-8"):
        requirement_sections(bad_utf8, ["REQ-100"])
    unclosed = mapped({"REQ-100-Save.md": req_doc("REQ-100", "Save", "```\n")})
    with pytest.raises(ValueError, match="unclosed code fence"):
        requirement_sections(unclosed, ["REQ-100"])


def test_sections_inline_direct_rule_and_neighbour_req_excluding_unrelated():
    files = mapped(
        {"REQ-100-Client.md": req_doc("REQ-100", "Client",
                                      "[api](../2-save/REQ-200-API.md) [limit](../2-save/기준/기준-2-01-Limit.md)\n")},
        save_reqs={
            "REQ-200-API.md": req_doc("REQ-200", "API", "See [limit](기준/기준-2-01-Limit.md)\n"),
            "REQ-201-Unrelated.md": req_doc("REQ-201", "Unrelated", "Other.\n"),
        },
        save_rules={
            "기준-2-01-Limit.md": rule_doc("기준-2-01", "Limit", "17 items. [units](기준-2-02-Units.md)\n"),
            "기준-2-02-Units.md": rule_doc("기준-2-02", "Units", "Count individually.\n"),
        },
    )
    context, refs = packet(files, "REQ-100")
    assert list(context) == ["REQ-100"]
    assert "Reference only" in context["REQ-100"]
    assert "# REQ-200: API" in context["REQ-100"]
    assert "17 items." in context["REQ-100"]
    assert "Count individually." not in context["REQ-100"]
    assert "기준-2-02\t001.md\t기준-2-01" in refs["index.tsv"] and "Count individually." in refs["001.md"]
    assert "REQ-201" not in context["REQ-100"] and "REQ-201" not in refs.get("index.tsv", "")


def test_sections_inline_named_subsection_of_neighbour_req_and_omit_uncited_siblings():
    files = mapped(
        {"REQ-100-Client.md": req_doc("REQ-100", "Client",
                                      "[api](../2-save/REQ-200-API.md#exact-limit)\n")},
        save_reqs={
            "REQ-200-API.md": req_doc(
                "REQ-200", "API",
                "## 세부\n\n### Exact limit\n17 items.\n\n### Unrelated\nNot cited.\n",
            ),
        },
    )
    sections, refs = packet(files, "REQ-100")
    assert "# REQ-200: API" in sections["REQ-100"]
    assert "17 items." in sections["REQ-100"]
    assert "Not cited." not in sections["REQ-100"]
    assert "Not cited." not in "\n".join(refs.values())


def test_linked_req_contributes_criteria_and_rule_but_does_not_expand_links():
    files = mapped({
        "REQ-100-First.md": req_doc("REQ-100", "First", "[next](REQ-101-Second.md) [spec](#selected)\n"
                                   "\n## 세부\n\n### Selected\nNeeded here.\n\n### Omitted\nUnlinked detail.\n"),
        "REQ-101-Second.md": req_doc("REQ-101", "Second", "[later](REQ-102-Third.md)\n"
                                     "- AC-101-1: Follow the [rule](기준/기준-1-01-Rule.md).\n  - Verify: Check.\n"
                                     "\n## 세부\n\nNever linked.\n"),
        "REQ-102-Third.md": req_doc("REQ-102", "Third", "Later behaviour.\n"),
    }, search_rules={
        "기준-1-01-Rule.md": rule_doc("기준-1-01", "Rule", "Needed rule. [other](기준-1-02-Other.md)\n"),
        "기준-1-02-Other.md": rule_doc("기준-1-02", "Other", "Later rule.\n"),
    })
    material = requirement_material(files, ["REQ-100", "REQ-101"], story_files={}, contracts={})
    sections, refs = select_requirements(material, ["REQ-100"])
    text = sections["REQ-100"] + "\n".join(refs.values())
    for kept in ("Needed here.", "# REQ-101: Second", "- AC-101-1:", "- Verify: Check.", "Needed rule."):
        assert kept in text
    for omitted in ("Unlinked detail.", "Never linked.", "Later behaviour.", "Later rule."):
        assert omitted not in text
    sections, refs = select_requirements(material, ["REQ-101"])
    assert "Later behaviour." in sections["REQ-101"]
    assert "Later rule." in "\n".join(refs.values())


def test_sections_carry_only_reachable_rules_once_per_prompt():
    files = mapped(
        {
            "REQ-100-Find.md": req_doc("REQ-100", "Find", "[limit](../2-save/기준/기준-2-01-Limit.md)\n"),
            "REQ-101-More.md": req_doc("REQ-101", "More", "[rule](기준/기준-1-01-Rule.md)\n"),
        },
        search_rules={
            "기준-1-01-Rule.md": rule_doc("기준-1-01", "Rule", "[limit](../../2-save/기준/기준-2-01-Limit.md)\n"),
        },
        save_rules={
            "기준-2-01-Limit.md": rule_doc("기준-2-01", "Limit", "17 [units](기준-2-02-Units.md)\n"),
            "기준-2-02-Units.md": rule_doc("기준-2-02", "Units", "Items. [limit](기준-2-01-Limit.md)\n"),
            "기준-2-03-Unrelated.md": rule_doc("기준-2-03", "Unrelated", "Nothing.\n"),
        },
    )
    material = requirement_material(files, ["REQ-100", "REQ-101"], story_files={}, contracts={})
    for reqs in (["REQ-100"], ["REQ-101"], ["REQ-100", "REQ-101"]):
        sections, refs = select_requirements(material, reqs)
        full = "\n".join(sections.values()) + "\n".join(refs.values())
        assert full.count("17 [units]") == 1
        assert full.count("Items. [limit]") == 1
        assert "Nothing." not in full


def test_shared_rules_external_rows_delegation_and_adrs():
    ext = (
        "---\ntags: [구조/계약]\n---\n# 외부 규칙\n\n"
        "| ID | Source | Rule | Users |\n|---|---|---|---|\n"
        "| X-1 | guide/a | Norm A | [user](기능/1-search/REQ-100-Search.md) |\n"
        "| X-2 | guide/b | Norm B | [user](기능/1-search/REQ-100-Search.md) |\n\n"
        "위임: guide — 나머지는 계약을 따른다.\n"
        "위임: guide-two — 다른 계약이다.\n"
    )
    files = mapped(
        {
            "REQ-100-Search.md": req_doc("REQ-100", "Search",
                                         "[a](../../외부-규칙.md#x-1) [b](../../외부-규칙.md#x-2) 결정-001\n"),
            "REQ-101-Filter.md": req_doc("REQ-101", "Filter",
                                         "[rule](기준/기준-1-01-Rule.md)\n"),
        },
        search_rules={
            "기준-1-01-Rule.md": rule_doc("기준-1-01", "Rule", "[a](../../../외부-규칙.md#x-1)\n"),
        },
        external=ext,
    )
    from productforge import records

    story_files = dict([records.render_story("결정-001", "결정", status="유효", situation="Longer wait.",
                                              decision="A decision.\nMore text.", words=["Owner record."])])
    contracts = {"guide/a": b"Pinned A.", "guide/b": b"Pinned B."}
    material = requirement_material(files, ["REQ-100", "REQ-101"], story_files=story_files, contracts=contracts)

    sections, refs = select_requirements(material, ["REQ-100"])
    prompt, disk = sections["REQ-100"], "\n".join(refs.values())
    for inline in ("Norm A", "Norm B", "나머지는 계약을 따른다.", "A decision.", "More text."):
        assert prompt.count(inline) == 1 and inline not in disk
    for on_disk in ("Pinned A.", "Pinned B.", "Longer wait.", "Owner record."):
        assert on_disk not in prompt and disk.count(on_disk) == 1
    assert "다른 계약이다" not in prompt + disk


@pytest.mark.parametrize("citation", [
    "결정-009",
    "[rule](기준/기준-1-09-missing.md)",
    "[row](../../외부-규칙.md#x-2)",
    "[api](../2-save/REQ-201-missing.md)",
])
def test_unresolved_rule_is_refused(citation):
    ext = (
        "---\ntags: [구조/계약]\n---\n# 외부 규칙\n\n"
        "| ID | Source | Rule | Users |\n|---|---|---|---|\n"
        "| X-1 | guide/a | Norm A | [user](기능/1-search/REQ-100-Search.md) |\n"
    )
    files = mapped({"REQ-100-Search.md": req_doc("REQ-100", "Search", f"{citation}\n")}, external=ext)
    with pytest.raises(ValueError, match="broken link|Unknown story"):
        requirement_sections(files, ["REQ-100"], contracts={"guide/a": b"A"})


def test_requirement_sections_need_valid_outline_layout():
    files = [item for item in mapped({"REQ-100-Search.md": req_doc("REQ-100", "Search", "Body.\n")})
             if item[0] != "개요.md"]
    with pytest.raises(ValueError, match="spec/개요.md: missing"):
        requirement_sections(files, ["REQ-100"])


def test_sections_follow_only_their_own_links_and_reference_labels():
    files = mapped(
        {
            "REQ-100-First.md": req_doc(
                "REQ-100", "First",
                "- AC-100-1: [mine][a] [`code`] [result  limit] and \\[escaped].\n"
                "  - Verify: Check.\n\n"
                "[a]: 기준/기준-1-01-First.md\n"
                "[`code`]: 기준/기준-1-02-Code.md\n"
                "[result limit]: 기준/기준-1-03-Limit.md\n"
                "[escaped]: 기준/기준-1-04-Escaped.md\n",
            ),
            "REQ-101-Second.md": req_doc(
                "REQ-101", "Second",
                "- AC-101-1: [other](기준/기준-1-04-Escaped.md)\n  - Verify: Check.\n",
            ),
        },
        search_rules={
            "기준-1-01-First.md": rule_doc("기준-1-01", "First", "First rule.\n"),
            "기준-1-02-Code.md": rule_doc("기준-1-02", "Code", "Code rule.\n"),
            "기준-1-03-Limit.md": rule_doc("기준-1-03", "Limit", "Limit rule.\n"),
            "기준-1-04-Escaped.md": rule_doc("기준-1-04", "Escaped", "Escaped rule.\n"),
        },
    )
    sections, refs = packet(files, "REQ-100")
    combined = sections["REQ-100"] + "\n".join(refs.values())
    assert "First rule." in combined
    assert "Code rule." in combined
    assert "Limit rule." in combined
    assert "Escaped rule." not in combined


def test_build_prompts_leave_the_real_part_out_only_where_there_is_one(tmp_path):
    from productforge.acceptance import LIVE_RULE
    from productforge.build_activities import _requirement_context

    sections = {"REQ-1": "- AC-1-1: 가\n  - Verify: 시험으로 본다. 운영 승인 뒤 실제 확인: 실물로 본다.", "REQ-2": "- AC-2-1: 나\n  - Verify: 본다."}
    assert LIVE_RULE in _requirement_context(sections, ["REQ-1", "REQ-2"], "a" * 40, tmp_path, "implement", 1)
    assert LIVE_RULE not in _requirement_context(sections, ["REQ-2"], "a" * 40, tmp_path, "implement", 1)
    linked = {"1.md": sections["REQ-1"], "index.tsv": "REQ-1\t1.md\n"}
    assert LIVE_RULE in _requirement_context(sections, ["REQ-2"], "a" * 40, tmp_path, "review", 1, references=linked)
