"""Acceptance parsing and exact-commit Specs reads."""

import os
import subprocess

import pytest

from productforge.acceptance import cited, load_spec_files, parse_acceptance, requirement_sections

SPEC = """# Example
## REQ-3: Save work
- AC-3-1: Save the document.
  - Verify: `save document` exits 0 and shows `Saved` in the `list` view.
- AC-3-2: Show the saved title.
  - Verify: The title appears in the list.
"""


def parse(text=SPEC):
    return parse_acceptance([("behavior.md", text.encode())])


def test_command_split_and_observable_criterion():
    criteria = parse()
    assert criteria["AC-3-1"] == {
        "id": "AC-3-1", "req": "REQ-3", "text": "Save the document.",
        "verify": "`save document` exits 0 and shows `Saved` in the `list` view.",
        "command": "save document", "expected": "exits 0 and shows `Saved` in the `list` view.",
    }
    assert criteria["AC-3-2"]["command"] is None
    assert criteria["AC-3-2"]["expected"] == "The title appears in the list."


@pytest.mark.parametrize("verify,command,expected", [
    ("`make test`", "make test", ""),
    ("  `make test`  exits 0.  ", "make test", "exits 0."),
    ("``echo `date` `` yields a date with `digits`.", "echo `date` ", "yields a date with `digits`."),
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
    (SPEC.replace("`save document` exits 0 and shows `Saved` in the `list` view.", "``"), "empty Verify"),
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


def test_cited_deduplicates_in_plan_order_and_reports_missing():
    criteria = parse()
    value = {"tasks": [{"ac": ["AC-3-2", "AC-3-1"]}, {"ac": ["AC-3-1"]}]}
    result = cited(value, criteria)
    assert list(result) == ["AC-3-2", "AC-3-1"]
    result["AC-3-1"]["text"] = "changed"
    assert criteria["AC-3-1"]["text"] == "Save the document."
    value["tasks"].append({"ac": ["AC-9-1", "AC-9-2"]})
    with pytest.raises(ValueError) as error:
        cited(value, criteria)
    assert "AC-9-1" in str(error.value) and "AC-9-2" in str(error.value)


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
    files = [
        ("a.md", ("# Before" + newline + section + "## Notes" + newline + "Excluded").encode()),
        ("nested/b.md", other.encode()),
        ("ignored.bin", b"\xff"),
    ]
    assert requirement_sections(files, ["REQ-2", "REQ-1", "REQ-2"]) == {
        "REQ-2": other, "REQ-1": section,
    }
    assert list(requirement_sections(files, ["REQ-2", "REQ-1"])) == ["REQ-2", "REQ-1"]


@pytest.mark.parametrize("heading", ["# Boundary", "## Boundary", "## REQ-2: Next"])
def test_requirement_section_ends_at_next_top_level_heading(heading):
    section = "## REQ-1: Title\nBody\n### Nested\nMore\n"
    assert requirement_sections([("a.md", (section + heading + "\nExcluded").encode())], ["REQ-1"]) == {"REQ-1": section}


def test_requirement_sections_reject_missing_duplicate_or_invalid_sources():
    with pytest.raises(ValueError, match="REQ-8, REQ-9"):
        requirement_sections([("a.md", SPEC.encode())], ["REQ-8", "REQ-9"])
    with pytest.raises(ValueError, match="Missing cited requirements: REQ-3"):
        requirement_sections([("a.md", ("```\n" + SPEC + "```\n").encode())], ["REQ-3"])
    with pytest.raises(ValueError, match="duplicate REQ-3"):
        requirement_sections([("a.md", SPEC.encode()), ("b.md", SPEC.encode())], ["REQ-3"])
    with pytest.raises(ValueError, match="UTF-8"):
        requirement_sections([("a.md", b"\xff")], ["REQ-1"])
    with pytest.raises(ValueError, match="unclosed code fence"):
        requirement_sections([("a.md", (SPEC + "```\n").encode())], ["REQ-3"])
    with pytest.raises(ValueError, match="Missing cited requirements"):
        requirement_sections([("a.md", SPEC.replace("## REQ-3", "### REQ-3").encode())], ["REQ-3"])
