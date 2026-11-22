from dataclasses import replace
from pathlib import Path

import pytest

from operationkit.wiki import BuildError, WikiConfig, build, export_sources, markdown_ids


@pytest.fixture
def wiki(tmp_path: Path) -> WikiConfig:
    owner = tmp_path / "owner"
    source = tmp_path / "sites" / "sample" / "_source"
    owner.mkdir()
    source.mkdir(parents=True)
    (source / "index.md").write_text("# 작은 수신기\n\n[[usage]]를 먼저 읽으세요.\n\n{{map}}\n")
    (source / "usage.md").write_text("# 사용법\n\n## 결과\n\n[근거](README.md#근거)를 읽습니다.\n\n{{sources}}\n")
    (owner / "README.md").write_text("# 근거\n\n<script>alert('not executed')</script>\n\n[private](credentials/key)\n")
    return WikiConfig(
        operation_id="sample", title="작은 수신기", operation_root=owner, source=source,
        groups=(("시작하기", ("index", "usage")),), source_base=".",
        documents={"GUIDE": ("README.md", "근거 설명")}, public_sources=("README.md",),
        purpose_map=({"purpose": "무엇이 남나요?", "explanation": "접수 영수증을 남깁니다.",
                      "page": "usage", "source": "README.md"},),
    )


def test_generic_wiki_has_no_knowledgeos_capability_requirements(wiki):
    outputs = build(wiki)
    assert set(outputs) == {"index.html", "usage.html", "assets/wiki.css", "assets/wiki.js", "assets/search-index.js"}
    index = outputs["index.html"].decode()
    assert "KnowledgeOS" not in index
    assert "C12" not in index
    assert '<a href="../../index.html">AgentFabric</a>' in index
    assert '<details class="purpose-step"' in index
    assert "../source/README.md.html" in index
    assert "OPERATION_WIKI_INDEX" in outputs["assets/search-index.js"].decode()
    assert outputs == build(wiki)


def test_exported_source_is_escaped_non_transitive_text(wiki):
    outputs = export_sources(wiki)
    assert set(outputs) == {"README.md.html"}
    page = outputs["README.md.html"].decode()
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert '[private](credentials/key)' in page
    assert 'href="credentials/key"' not in page
    assert 'id="근거"' in page
    assert 'href="../wiki/index.html"' in page


def test_unapproved_source_link_fails_closed(wiki):
    (wiki.source / "usage.md").write_text("# 사용법\n\n[secret](credentials/key)\n")
    with pytest.raises(BuildError, match="not approved"):
        build(wiki)


def test_source_symlink_is_not_exported(wiki):
    target = wiki.operation_root / "target.md"
    target.write_text("not an approved path")
    (wiki.operation_root / "README.md").unlink()
    (wiki.operation_root / "README.md").symlink_to(target)
    with pytest.raises(BuildError, match="symlinks"):
        export_sources(wiki)


def test_generic_wiki_cannot_use_unconfigured_acceptance_extension(wiki):
    (wiki.source / "usage.md").write_text("# 사용법\n\n{{acceptance:C1}}\n")
    with pytest.raises(BuildError, match="extension"):
        build(wiki)


def test_broken_wiki_anchor_is_reported(wiki):
    (wiki.source / "index.md").write_text("# 개요\n\n[[usage#missing]]\n")
    with pytest.raises(BuildError, match="no anchor"):
        build(wiki)


def test_navigation_requires_unique_safe_slugs(wiki):
    with pytest.raises(BuildError, match="unique"):
        build(replace(wiki, groups=(("시작", ("index", "index", "usage")),)))


def test_source_heading_anchors_follow_markdown_normalization(wiki):
    (wiki.operation_root / "README.md").write_text("# 근거\n\n## [사용법](another.md)\n\n## [사용법](another.md)\n")
    page = export_sources(wiki)["README.md.html"].decode()
    for anchor in markdown_ids((wiki.operation_root / "README.md").read_text()):
        assert f'id="{anchor}"' in page


def test_specification_extension_is_explicit_and_preserves_acceptance(wiki):
    from types import SimpleNamespace
    from operationkit.wiki import SpecificationExtension

    documents = {
        "CAPABILITIES": ("capabilities.md", "기능 명세"),
        "TRACE": ("trace.md", "인수 연결"),
        "STATE": ("state.md", "소유 상태"),
    }
    (wiki.operation_root / "capabilities.md").write_text(
        "# 기능\n\n## Capability summary\n\n"
        "| C1 | Receive | Owner | Receiver | Receipt |\n\n"
        "## C1 Receive\n\n- **RCV-1** A receipt is durable.\n"
    )
    (wiki.operation_root / "trace.md").write_text("| RCV-1 | `receiver.py` | `test_receive` |\n")
    (wiki.operation_root / "state.md").write_text("/goal source-controlled state\n")
    (wiki.source / "usage.md").write_text("# 사용법\n\n{{acceptance:C1}}\n\n{{state:goals}}\n")
    extension = SpecificationExtension(
        ("C1",), lambda line, number: SimpleNamespace(
            name="goal", fields={"id": "g1", "phase": "development", "state": "active", "action": "접수 구현"}, line=number
        )
    )
    configured = replace(
        wiki, documents=documents, extension=extension,
        public_sources=(*wiki.public_sources, "capabilities.md", "trace.md", "state.md"),
    )
    output = build(configured)["usage.html"].decode()
    assert 'id="RCV-1"' in output
    assert 'id="g1"' in output
    assert "receiver.py" in output
    assert "test_receive" in output
