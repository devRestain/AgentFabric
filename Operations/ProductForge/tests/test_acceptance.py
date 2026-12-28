"""Acceptance parsing and exact-commit Specs reads."""

import os
import subprocess

import pytest

from productforge.acceptance import load_spec_files, mapped_sections, parse_acceptance, requirement_material, select_requirements
from spec_tree import feature_map

SPEC = """# Example
## REQ-3: Save work
- AC-3-1: Save the document.
  - Verify: `$ save document` exits 0 and shows `Saved` in the `list` view.
- AC-3-2: Show the saved title.
  - Verify: The title appears in the list.
"""


def parse(text=SPEC):
    return parse_acceptance([("behavior.md", text.encode())])


def requirement_sections(files, req_ids, *, adrs=None, contracts=None):
    material = requirement_material(files, req_ids, adrs=adrs or {}, contracts=contracts or {})
    return select_requirements(material, req_ids)[0]


def mapped(requirements, *, save="# Save\n## REQ-200: Save\nBody\n", **details):
    """Files of a two-feature spec whose `search` feature holds the given requirements and details."""
    files = {"map.md": feature_map({"search": (100, 199), "save": (200, 299)}),
             "features/search/index.md": "# Search\n",
             "features/search/requirements.md": requirements,
             "features/save/requirements.md": save,
             "features/save/details/other.md": "# Other feature\n"}
    files.update({f"features/search/details/{name}.md": text for name, text in details.items()})
    return [(name, text.encode() if isinstance(text, str) else text) for name, text in sorted(files.items())]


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
    text = "## REQ-1: Save\n- AC-1-1: Saved.\n  - Verify: " + verify + "\n"
    criterion = parse(text)["AC-1-1"]
    assert criterion["command"] == command
    assert criterion["expected"] == expected


def test_multiple_files_crlf_and_non_markdown_ignored():
    files = [("z.md", SPEC.replace("\n", "\r\n").encode()),
             ("nested/a.md", SPEC.replace("REQ-3", "REQ-4").replace("AC-3-", "AC-4-").encode()),
             ("image.bin", b"\xff")]
    result = parse_acceptance(files)
    assert list(result) == ["AC-3-1", "AC-3-2", "AC-4-1", "AC-4-2"]
    assert result["AC-4-1"]["req"] == "REQ-4"


@pytest.mark.parametrize("opening,closing", [("```markdown", "```"), ("  ~~~~md", "  ~~~~~")])
def test_fenced_examples_ignored_like_gate(opening, closing):
    fake = SPEC.replace("REQ-3", "REQ-9").replace("AC-3-", "AC-9-")
    text = f"{opening}\n{fake}```not a close\n{closing}\n{SPEC}"
    assert list(parse(text)) == ["AC-3-1", "AC-3-2"]
    with pytest.raises(ValueError, match="no requirements found"):
        parse(f"{opening}\n{fake}{closing}\n")


def test_verify_in_fence_cannot_satisfy_ac():
    text = "## REQ-1: Save\n- AC-1-1: Saved.\n```\n  - Verify: `save`\n```\n"
    with pytest.raises(ValueError, match="missing non-empty Verify"):
        parse(text)


@pytest.mark.parametrize("text,fragment", [
    ("## REQ-1: Save\n", "no acceptance criteria"),
    ("- AC-1-1: Saved.\n  - Verify: It appears.\n", "no matching parent REQ"),
    (SPEC.replace("AC-3-1", "AC-2-1"), "no matching parent REQ"),
    (SPEC + SPEC, "duplicate REQ-3"),
    (SPEC + "- AC-3-1: Again.\n", "duplicate AC-3-1"),
    (SPEC + "  - Verify: Again.\n", "duplicate Verify"),
    (SPEC.replace("## REQ-3", "### REQ-3"), "malformed REQ"),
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
        parse("## REQ-1: Save\n- AC-1-1: Saved.\n## REQ-2: List\n")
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
    section = (
        "## REQ-1: Whitespace\n"
        "Tabs and spaces differ.  \n\n"
        "### Details\n"
        f"{opening}\n"
        "## REQ-9: Example only\n# Still inside the fence\n"
        "```not a close\n"
        f"{closing}\n"
        "- AC-1-1: Preserve it.\n  - Verify: Exactly.\n\n"
    ).replace("\n", newline)
    other = "## REQ-2: Other\nBody without final newline"
    files = [*mapped("# Before" + newline + section + "## Notes" + newline + "Excluded", save=other),
             ("ignored.bin", b"\xff")]
    assert mapped_sections(files, ["REQ-2", "REQ-1", "REQ-2"]) == {
        "REQ-2": other, "REQ-1": section,
    }
    assert list(mapped_sections(files, ["REQ-2", "REQ-1"])) == ["REQ-2", "REQ-1"]


@pytest.mark.parametrize("heading", ["# Boundary", "## Boundary", "## REQ-2: Next"])
def test_requirement_section_ends_at_next_top_level_heading(heading):
    section = "## REQ-1: Title\nBody\n### Nested\nMore\n"
    assert mapped_sections(mapped(section + heading + "\nExcluded"), ["REQ-1"]) == {"REQ-1": section}


def test_requirement_sections_reject_missing_duplicate_or_invalid_sources():
    with pytest.raises(ValueError, match="REQ-8, REQ-9"):
        requirement_sections(mapped(SPEC), ["REQ-8", "REQ-9"])
    with pytest.raises(ValueError, match="Missing cited requirements: REQ-3"):
        requirement_sections(mapped("```\n" + SPEC + "```\n"), ["REQ-3"])
    with pytest.raises(ValueError, match="duplicate REQ-3"):
        requirement_sections(mapped(SPEC, save=SPEC), ["REQ-3"])
    with pytest.raises(ValueError, match="UTF-8"):
        requirement_sections(mapped(b"\xff"), ["REQ-1"])
    with pytest.raises(ValueError, match="unclosed code fence"):
        requirement_sections(mapped(SPEC + "```\n"), ["REQ-3"])
    with pytest.raises(ValueError, match="Missing cited requirements"):
        requirement_sections(mapped(SPEC.replace("## REQ-3", "### REQ-3")), ["REQ-3"])


def packet(files, *ids):
    return select_requirements(requirement_material(files, list(ids), adrs={}, contracts={}), list(ids))


def test_sections_include_a_referenced_interface_and_its_limit_not_the_entire_feature():
    files = mapped("## REQ-100: Client\n[calculate](../save/requirements.md#req-200)\n",
                   save="## REQ-200: API\nSee [limit](facts.md#f-1)\n## REQ-201: Unrelated\n")
    files.append(("features/save/facts.md", b"# Rules\n### F-1\n**Limit.** 17 items. [units](#f-2)\n"
                  b"### F-2\n**Units.** Count individually.\n"))
    context, refs = packet(files, "REQ-100")
    assert "Count individually" not in context["REQ-100"]
    assert "save/F-2\t001.md\tsave/F-1" in refs["index.tsv"] and "Count individually" in refs["001.md"]
    assert list(context) == ["REQ-100"]
    assert "REQ-200: API" in context["REQ-100"] and "17 items" in context["REQ-100"]
    assert "REQ-201" not in context["REQ-100"]


def test_whole_neighbour_document_is_indexed_even_when_it_opens_with_a_req():
    files = mapped("## REQ-100: Client\n[all](../save/requirements.md)\n",
                   save="## REQ-200: API\nSee [limit](facts.md#f-1)\n## REQ-201: Other\n")
    files.append(("features/save/facts.md", b"# Rules\n### F-1\n**Limit.** 17 items.\n"))
    sections, refs = packet(files, "REQ-100")
    assert "REQ-200" not in sections["REQ-100"] and "17 items" not in sections["REQ-100"]
    assert refs["index.tsv"].splitlines()[1:] == ["REQ-200\t001.md\tREQ-100", "REQ-201\t002.md\tREQ-100",
                                                 "save/F-1\t003.md\tREQ-200"]
    assert "17 items" in refs["003.md"]


def test_sections_carry_only_reachable_pinned_facts_to_each_user():
    files = mapped("## REQ-100: Find\n[limit](../save/facts.md#f-1)\n"
                   "## REQ-101: More\n[details](details/rule.md)\n",
                   rule="# Rule\n[limit](../../save/facts.md#f-1)\n")
    files.append(("features/save/facts.md", b"# Facts\n### F-1\n**Limit.** 17 [units](facts.md#f-2)\n"
                  b"### F-2\n**Unit.** Items. [limit](facts.md#f-1)\n### F-3\n**Unrelated.** Nothing.\n"))
    material = requirement_material(files, ["REQ-100", "REQ-101"], adrs={}, contracts={})
    for reqs in (["REQ-100"], ["REQ-101"], ["REQ-100", "REQ-101"]):
        sections, refs = select_requirements(material, reqs)
        text = "\n".join(sections.values())
        full = text + "\n".join(refs.values())
        assert text.count("**Limit.** 17") == text.count("**Unit.** Items.") == int("REQ-100" in reqs)
        assert full.count("**Limit.** 17") == full.count("**Unit.** Items.") == 1
        assert "Unrelated" not in full


def test_shared_rules_are_unique_per_prompt_and_reference_only_outside_assignment():
    files = mapped("## REQ-100: Search\n[API](../save/requirements.md#req-200) [rule](details/common.md#rule)\n"
                   "## REQ-101: Filter\n[rule](details/common.md)\n",
                   save="## REQ-200: Save\n[rule](../search/details/common.md#rule) ADR-1\n",
                   common="# Common\n## Rule\nOne limit: [X](../../../external.md#x-1). ADR-1\n## Other\nExtra detail.\n")
    files.append(("external.md", b"| ID | Source | Rule | Users |\n|---|---|---|---|\n"
                  b"| X-1 | guide/rule | External norm | [user](features/search/requirements.md#req-101) |\n"))
    material = requirement_material(files, ["REQ-100", "REQ-101", "REQ-200"],
                                    adrs={"ADR-1.md": b"---\nstatus: accepted\n---\nA decision.\n"},
                                    contracts={"guide/rule": b"Pinned excerpt."})
    for ids in (["REQ-100"], ["REQ-101"], ["REQ-100", "REQ-101", "REQ-200"]):
        sections, refs = select_requirements(material, ids)
        assert list(sections) == ids
        prompt = "\n".join(sections.values())
        full = prompt + "\n".join(refs.values())
        for text in ("One limit:", "External norm", "Pinned excerpt.", "A decision."):
            assert full.count(text) == 1
        assert ("One limit:" in prompt) == ("REQ-100" in ids)
        assert "External norm" not in prompt and "Pinned excerpt." not in prompt
        assert ("A decision." in prompt) == ("REQ-200" in ids)
        assert "Extra detail." not in prompt and full.count("Extra detail.") == 1
        assert ("Reference only" in prompt) == (ids == ["REQ-100"])
        assert prompt.count("## REQ-200: Save") == int("REQ-100" in ids)


@pytest.mark.parametrize("citation", ["ADR-9", "[fact](facts.md#f-9)", "[row](../../external.md#x-2)",
                                      "[section](details/rule.md#no)", "[api](../save/requirements.md#req-201)"])
def test_unresolved_rule_is_refused(citation):
    files = mapped(f"## REQ-100: Search\n{citation}\n", rule="# Rule\n")
    with pytest.raises(ValueError, match="broken link|Unknown ADR"):
        requirement_sections(files, ["REQ-100"])


def test_named_details_include_descendants_and_index_siblings_and_transitive_rules():
    files = mapped("## REQ-100: Search\n[rule](details/limits.md#max) [repeat](details/limits.md#units)\n"
                   "[row](../../external.md#x-1) ADR-1\n",
                   limits="# Limits\n## Parent\nNot cited.\n### Max\n25 items. [order](order.md)\n"
                          "#### Units\nPer page.\n### Other\nUnrelated.\n", order="# Order\nNewest first.\n")
    files.append(("external.md", b"| ID | Source | Rule | Users |\n|---|---|---|---|\n"
                  b"| X-1 | guide/rule | External norm | [user](features/search/requirements.md#req-100) |\n"))
    material = requirement_material(files, ["REQ-100"], contracts={"guide/rule": b"Pinned excerpt."},
                                    adrs={"ADR-1.md": b"---\nstatus: accepted\ndecision: |\n  A decision.\n"
                                                      b"  More text.\nconsequences: Longer wait.\n---\nOwner record.\n"})
    sections, refs = select_requirements(material, ["REQ-100"])
    prompt, disk = sections["REQ-100"], "\n".join(refs.values())
    for text in ("25 items.", "Per page.", "A decision.", "More text.", "External norm"):
        assert prompt.count(text) == 1 and text not in disk
    for text in ("Newest first.", "Pinned excerpt.", "Longer wait.", "Owner record.", "Not cited.", "Unrelated."):
        assert text not in prompt and disk.count(text) == 1


def test_an_external_row_brings_its_contract_delegation_once():
    files = mapped("## REQ-100: Search\n[a](../../external.md#x-1) [b](../../external.md#x-2)\n"
                   "## REQ-101: Filter\n[rule](details/rule.md)\n", rule="# Rule\n[a](../../../external.md#x-1)\n")
    files.append(("external.md", "| ID | Source | Rule | Users |\n|---|---|---|---|\n"
                  "| X-1 | guide/a | Norm A | [user](features/search/requirements.md#req-100) |\n"
                  "| X-2 | guide/b | Norm B | [user](features/search/requirements.md#req-100) |\n\n"
                  "위임: guide — 나머지는 계약을 따른다.\n위임: guide-two — 다른 계약이다.\n".encode()))
    material = requirement_material(files, ["REQ-100", "REQ-101"], adrs={}, contracts={"guide/a": b"A.", "guide/b": b"B."})
    for req, inline in (("REQ-100", True), ("REQ-101", False)):
        sections, refs = select_requirements(material, [req])
        prompt, disk = sections[req], "\n".join(refs.values())
        assert (prompt.count("나머지는 계약을 따른다."), disk.count("나머지는 계약을 따른다.")) == ((1, 0) if inline else (0, 1))
        assert "다른 계약이다" not in prompt + disk


def test_sections_append_transitively_linked_details_once():
    section = ("## REQ-100: Search\n- AC-100-1: Obey [limits](details/limits.md#max) and "
               "[again](./details/limits.md).\n")
    limits = "# Max\n25개. [order](order.md) [back](../requirements.md)\n"
    order = "# Order\nNewest first. [limits](limits.md)\n"
    files = mapped("# Search\n" + section, limits=limits, order=order, unused="# Unused\n")
    sections, refs = packet(files, "REQ-100")
    assert sections["REQ-100"] == section.rstrip("\n") + "\n\n### spec/features/search/details/limits.md#max\n\n" + limits
    assert "Newest first." in refs["001.md"] and "25개" not in "".join(refs.values())


def test_sections_follow_only_their_own_links():
    requirements = (
        "# Search\n"
        "## REQ-100: First\n[mine][a] [other feature](../save/details/other.md) [overview](index.md)\n"
        "`[code](details/code.md)` https://example.invalid/details/x.md\n"
        "```\n[fenced](details/fenced.md)\n```\n"
        "## REQ-101: Second\n[theirs](details/second.md)\n"
        "## REQ-102: Last\nNo links.\n\n"
        "[a]: details/first.md\n[b]: details/second.md\n"
    )
    files = mapped(requirements, first="# First\n", second="# Second\n", code="# C\n", fenced="# F\n")
    sections, refs = packet(files, "REQ-100", "REQ-101", "REQ-102", "REQ-200")
    assert "### spec/" not in "".join(sections.values())
    assert detail_headers(refs) == ["### spec/features/save/details/other.md",
                                    "### spec/features/search/details/first.md", "### spec/features/search/details/second.md"]
    assert sections["REQ-102"] == "## REQ-102: Last\nNo links.\n\n[a]: details/first.md\n[b]: details/second.md\n"
    assert sections["REQ-200"] == "## REQ-200: Save\nBody\n"


def test_sections_come_only_from_mapped_requirements_files():
    files = mapped("# Search\n## REQ-100: Search\n", example="# E\n## REQ-100: Copy\n## REQ-103: Stray\n")
    assert mapped_sections(files, ["REQ-100"]) == {"REQ-100": "## REQ-100: Search\n"}
    with pytest.raises(ValueError, match="Missing cited requirements: REQ-103"):
        requirement_sections(files, ["REQ-103"])


@pytest.mark.parametrize("details,fragment", [
    ({}, "broken link: details/limits.md"),
    ({"limits": "# L\n[gone](gone.md)\n"}, "broken link: gone.md"),
    ({"limits": "# L\n```\n"}, "details/limits.md: unclosed code fence"),
])
def test_sections_never_drop_a_linked_detail_silently(details, fragment):
    files = mapped("## REQ-100: Search\n[v](details/limits.md)\n", **details)
    with pytest.raises(ValueError, match=fragment):
        requirement_sections(files, ["REQ-100"])


def test_requirement_sections_need_a_feature_map():
    files = [item for item in mapped("## REQ-100: Search\n") if item[0] != "map.md"]
    with pytest.raises(ValueError, match="spec/map.md: missing feature map"):
        requirement_sections(files, ["REQ-100"])


def detail_headers(refs):
    return [
        refs[path].splitlines()[0].rsplit("#", 1)[0] for item, path, _ in
        (line.split("\t") for line in refs.get("index.tsv", "").splitlines()[1:]) if "/details/" in item
    ]


def indexed(files, req):
    return packet(files, req)[1]


def test_sections_match_inline_code_reference_labels():
    requirements = (
        "# Search\n"
        "## REQ-100: Shortcut\n"
        "- AC-100-1: 결과 수는 [`limits`]를 따른다.\n"
        "## REQ-101: Other code label\n"
        "- AC-101-1: 정렬은 [`ORDER`][]를 따르고 `[limits]`와 ``[`limits`]``는 예시다.\n"
        "## REQ-102: Full ref with code label\n"
        "- AC-102-1: [설명][`limits`] 참고.\n"
        "## REQ-103: Plain label\n"
        "- AC-103-1: [limits] 참고.\n\n"
        "[`limits`]: details/limits.md\n"
        "[`order`]: details/order.md\n"
        "[limits]: details/plain.md\n"
    )
    limits = "# Limits\n25개. [`extra`] 참고.\n\n[`extra`]: extra.md\n"
    files = mapped(requirements, limits=limits, order="# Order\n", plain="# Plain\n", extra="# Extra\n")
    sections = {req: indexed(files, req) for req in ("REQ-100", "REQ-101", "REQ-102", "REQ-103")}
    assert detail_headers(sections["REQ-100"]) == [
        "### spec/features/search/details/limits.md",
        "### spec/features/search/details/extra.md",
    ]
    assert "25개" in packet(files, "REQ-100")[1]["001.md"]
    assert detail_headers(sections["REQ-101"]) == ["### spec/features/search/details/order.md"]
    assert detail_headers(sections["REQ-102"]) == [
        "### spec/features/search/details/limits.md",
        "### spec/features/search/details/extra.md",
    ]
    assert detail_headers(sections["REQ-103"]) == ["### spec/features/search/details/plain.md"]


def test_sections_ignore_inline_link_text_and_full_ref_text_as_labels():
    requirements = (
        "# Search\n"
        "## REQ-100: Inline collision\n"
        "- AC-100-1: 결과 수는 [한도](details/limits.md)와 [`code`](details/limits.md \"[한도]\")를 따른다.\n"
        "## REQ-101: Reference user\n"
        "- AC-101-1: 비율은 [한도]와 [`code`]를 따른다.\n"
        "## REQ-102: Adjacent and full ref\n"
        "- AC-102-1: [0, 10) 범위에서 [한도](details/limits.md)[순서] 및 [한도][순서] 및 [![한도](details/img.md)][순서].\n\n"
        "[한도]: details/rate.md\n"
        "[`code`]: details/code.md\n"
        "[순서]: details/order.md\n"
    )
    files = mapped(
        requirements,
        limits="# Limits\n",
        rate="# Rate\n",
        code="# Code\n",
        order="# Order\n",
        img="# Img\n",
    )
    sections = {req: indexed(files, req) for req in ("REQ-100", "REQ-101", "REQ-102")}
    assert detail_headers(sections["REQ-100"]) == ["### spec/features/search/details/limits.md"]
    assert detail_headers(sections["REQ-101"]) == [
        "### spec/features/search/details/rate.md",
        "### spec/features/search/details/code.md",
    ]
    assert detail_headers(sections["REQ-102"]) == [
        "### spec/features/search/details/limits.md",
        "### spec/features/search/details/img.md",
        "### spec/features/search/details/order.md",
    ]


def test_sections_normalize_reference_labels_like_markdown():
    requirements = (
        "# Search\n"
        "## REQ-100: Spacing and case\n"
        "- AC-100-1: [result  limit], [설명][ Sort\tORDER ], [STRASSE][] 및 [wrapped\n"
        "  label] 참고.\n"
        "## REQ-101: Definitions\n"
        "Body\n\n"
        "[result limit]: details/limit.md\n"
        "[sort  order]: details/order.md\n"
        "[Straße]: details/street.md\n"
        "[Wrapped   Label]: details/wrapped.md\n"
        "[RESULT\tLIMIT]: details/shadowed.md\n"
    )
    files = mapped(requirements, limit="# Limit\n", order="# Order\n", street="# Street\n",
                    wrapped="# Wrapped\n", shadowed="# Shadowed\n")
    assert detail_headers(indexed(files, "REQ-100")) == [
        f"### spec/features/search/details/{name}.md"
        for name in ("limit", "order", "street", "wrapped")
    ]


@pytest.mark.parametrize(("body", "linked"), [
    (r"\[unrelated]", False),
    (r"\[unrelated\]", False),
    (r"[unrelated\]", False),
    (r"\[unrelated][]", False),
    (r"\\\[unrelated]", False),
    (r"`code\` [unrelated]", True),
    (r"\\[unrelated]", True),
    (r"\![unrelated]", True),
    (r"\[text][unrelated]", True),
    (r"\`[unrelated]\`", True),
])
def test_sections_honor_backslash_escapes(body, linked):
    requirements = (
        f"# Search\n## REQ-100: Cited\n{body}\n## REQ-101: Owner\n[unrelated]\n\n"
        "[unrelated]: details/unrelated.md\n"
    )
    files = mapped(requirements, unrelated="# Unrelated\n")
    expected = ["### spec/features/search/details/unrelated.md"] if linked else []
    assert detail_headers(indexed(files, "REQ-100")) == expected
