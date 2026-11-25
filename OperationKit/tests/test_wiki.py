import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from operationkit.wiki import (
    BuildError, SpecificationExtension, StateColumn, StateTable, WikiConfig,
    build, export_sources, markdown_ids,
)
from operationkit.wiki_svg import SvgCanvas, clip_edge, fit_text, format_number, text_width


class WikiTest(unittest.TestCase):
    def make_wiki(self) -> WikiConfig:
        tempdir = tempfile.TemporaryDirectory(prefix="operationkit-wiki-")
        self.addCleanup(tempdir.cleanup)
        tmp_path = Path(tempdir.name)
        owner = tmp_path / "owner"
        source = tmp_path / "sites" / "sample" / "_source"
        owner.mkdir()
        source.mkdir(parents=True)
        (source / "index.md").write_text("# 작은 수신기\n\n[[usage]]를 먼저 읽으세요.\n\n{{map}}\n")
        (source / "usage.md").write_text("# 사용법\n\n## 결과\n\n[근거](README.md#근거)를 읽습니다.\n\n{{sources}}\n")
        (owner / "README.md").write_text(
            "# 근거\n\n<script>alert('not executed')</script>\n\n[private](credentials/key)\n"
        )
        return WikiConfig(
            operation_id="sample",
            title="작은 수신기",
            operation_root=owner,
            source=source,
            groups=(("시작하기", ("index", "usage")),),
            documents={"GUIDE": ("README.md", "근거 설명")},
            public_sources=("README.md",),
            purpose_map=({
                "purpose": "무엇이 남나요?",
                "explanation": "접수 영수증을 남깁니다.",
                "page": "usage",
                "source": "README.md",
            },),
        )

    def test_generic_wiki_requires_no_specification_extension(self):
        wiki = self.make_wiki()
        self.assertEqual(wiki.source_base, ".")
        outputs = build(wiki)
        self.assertEqual(
            set(outputs),
            {"index.html", "usage.html", "assets/wiki.css", "assets/wiki.js", "assets/search-index.js"},
        )
        index = outputs["index.html"].decode()
        self.assertIn('<a href="../../index.html">AgentFabric</a>', index)
        self.assertIn('<details class="purpose-step"', index)
        self.assertIn("../source/README.md.html", index)
        self.assertIn("OPERATION_WIKI_INDEX", outputs["assets/search-index.js"].decode())
        self.assertEqual(outputs, build(wiki))

    def test_exported_source_is_escaped_non_transitive_text(self):
        wiki = self.make_wiki()
        outputs = export_sources(wiki)
        self.assertEqual(set(outputs), {"README.md.html"})
        page = outputs["README.md.html"].decode()
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("[private](credentials/key)", page)
        self.assertNotIn('href="credentials/key"', page)
        self.assertIn('id="근거"', page)
        self.assertIn('href="../wiki/index.html"', page)

    def test_unapproved_source_link_fails_closed(self):
        wiki = self.make_wiki()
        (wiki.source / "usage.md").write_text("# 사용법\n\n[secret](credentials/key)\n")
        with self.assertRaisesRegex(BuildError, "not approved"):
            build(wiki)

    def test_source_symlink_is_not_exported(self):
        wiki = self.make_wiki()
        target = wiki.operation_root / "target.md"
        target.write_text("not an approved path")
        (wiki.operation_root / "README.md").unlink()
        (wiki.operation_root / "README.md").symlink_to(target)
        with self.assertRaisesRegex(BuildError, "symlinks"):
            export_sources(wiki)

    def test_generic_wiki_cannot_use_unconfigured_acceptance_extension(self):
        wiki = self.make_wiki()
        (wiki.source / "usage.md").write_text("# 사용법\n\n{{acceptance:FEAT-A}}\n")
        with self.assertRaisesRegex(BuildError, "extension"):
            build(wiki)

    def test_broken_wiki_anchor_is_reported(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 개요\n\n[[usage#missing]]\n")
        with self.assertRaisesRegex(BuildError, "no anchor"):
            build(wiki)

    def test_navigation_requires_unique_safe_slugs(self):
        wiki = self.make_wiki()
        with self.assertRaisesRegex(BuildError, "unique"):
            build(replace(wiki, groups=(("시작", ("index", "index", "usage")),)))

    def test_source_heading_anchors_follow_markdown_normalization(self):
        wiki = self.make_wiki()
        (wiki.operation_root / "README.md").write_text("# 근거\n\n## [사용법](another.md)\n\n## [사용법](another.md)\n")
        page = export_sources(wiki)["README.md.html"].decode()
        for anchor in markdown_ids((wiki.operation_root / "README.md").read_text()):
            self.assertIn(f'id="{anchor}"', page)

    def test_specification_extension_is_explicit_and_preserves_acceptance(self):
        wiki = self.make_wiki()
        documents = {
            "SPECS": ("specs.md", "요구 명세"),
            "LINKS": ("links.md", "추적 연결"),
            "LEDGER": ("ledger.md", "상태 원장"),
        }
        (wiki.operation_root / "specs.md").write_text(
            "# 명세\n\n## Feature overview\n\n"
            "| FEAT-A | Receive | Owner |\n\n"
            "## FEAT-A Receive\n\n- **REQ-1** A receipt is durable.\n"
        )
        (wiki.operation_root / "links.md").write_text("| REQ-1 | `receiver.py` | `test_receive` |\n")
        (wiki.operation_root / "ledger.md").write_text("/task id=t1 status=active summary=접수 구현\n")
        (wiki.source / "usage.md").write_text("# 사용법\n\n{{acceptance:FEAT-A}}\n\n{{state:tasks}}\n")
        extension = SpecificationExtension(
            capabilities=("FEAT-A",),
            parse_state=lambda line, number: SimpleNamespace(
                name="task",
                fields={"id": "t1", "status": "active", "summary": "접수 구현"},
                line=number,
            ),
            acceptance_document="SPECS",
            trace_document="LINKS",
            state_document="LEDGER",
            capability_heading_pattern=re.compile(r"^## (FEAT-[A-Z]+) "),
            acceptance_pattern=re.compile(r"^- \*\*([A-Z]+-\d+)\*\* (.*)$"),
            state_tables={
                "tasks": StateTable(
                    record_name="task",
                    columns=(
                        StateColumn("ID", "id", "id"),
                        StateColumn("상태", "status", "badge"),
                        StateColumn("요약", "summary", "text"),
                    ),
                ),
            },
            summary_heading="Feature overview",
            summary_columns=("id", "name", "owner"),
        )
        configured = replace(
            wiki,
            documents=documents,
            extension=extension,
            public_sources=(*wiki.public_sources, "specs.md", "links.md", "ledger.md"),
        )
        output = build(configured)["usage.html"].decode()
        self.assertIn('id="REQ-1"', output)
        self.assertIn('id="t1"', output)
        self.assertIn("receiver.py", output)
        self.assertIn("test_receive", output)

    def test_injected_svg_diagram_renders_and_tracks_backlinks(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 작은 수신기\n\n{{svg:overview}}\n")

        def render_overview(data: dict) -> str:
            canvas = SvgCanvas("overview", 400, 120, "구성 개요")
            canvas.lane(10, 10, 380, 100, "흐름")
            canvas.box(30, 40, 140, 50, ["사용법"], "d-box-accent", href="usage.html")
            canvas.box(230, 40, 140, 50, ["결과"], "d-box-ok")
            canvas.edge([(170, 65), (230, 65)])
            return canvas.render()

        configured = replace(wiki, diagrams={"overview": render_overview})
        outputs = build(configured)
        index = outputs["index.html"].decode()
        usage = outputs["usage.html"].decode()
        self.assertIn('<figure class="diagram diagram-overview">', index)
        self.assertIn('href="usage.html"', index)
        self.assertIn('href="index.html"', usage)
        self.assertEqual(outputs, build(configured))

    def test_unregistered_svg_diagram_fails_closed(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 작은 수신기\n\n{{svg:overview}}\n")
        with self.assertRaisesRegex(BuildError, "not enabled"):
            build(wiki)

    def test_svg_link_to_unknown_page_fails_closed(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 작은 수신기\n\n{{svg:overview}}\n")

        def broken_svg(_data: dict) -> str:
            canvas = SvgCanvas("overview", 200, 100, "깨진 링크")
            canvas.box(20, 20, 120, 50, ["없음"], href="missing.html")
            return canvas.render()

        configured = replace(wiki, diagrams={"overview": broken_svg})
        with self.assertRaisesRegex(BuildError, "unknown page"):
            build(configured)

    def test_invalid_diagrams_config_rejected(self):
        wiki = self.make_wiki()
        with self.assertRaises(TypeError):
            replace(wiki, diagrams=("overview",))


class WikiSvgTest(unittest.TestCase):
    def test_svg_canvas_primitives_and_geometry(self):
        self.assertEqual(format_number(10.0), "10")
        self.assertEqual(format_number(10.26), "10.3")
        self.assertGreater(text_width("한글", "d-label"), text_width("ab", "d-label"))
        self.assertTrue(fit_text("매우 긴 제목 문자열 테스트", 40).endswith("…"))
        ax, ay = clip_edge(100, 100, 80, 40, 200, 100, gap=3.0)
        self.assertAlmostEqual(ax, 143.0)
        self.assertAlmostEqual(ay, 100.0)

        canvas = SvgCanvas("sample", 300, 180, "예시 다이어그램")
        canvas.lane(10, 10, 280, 160, "영역")
        canvas.rect(20, 40, 40, 16, cls="d-box-ok", rx=4)
        canvas.box(20, 70, 110, 50, ["노드 A", "보조"], cls="d-box-accent", tip="설명", href="usage.html")
        canvas.edge([(130, 95), (200, 95)], dashed=True)
        canvas.label(210, 95, "연결", anchor="start")
        svg = canvas.render()
        self.assertIn('viewBox="0 0 300 180"', svg)
        self.assertIn('class="d-lane"', svg)
        self.assertIn('class="d-box-ok"', svg)
        self.assertIn('class="d-edge d-edge-dashed"', svg)
        self.assertIn("<title>설명</title>", svg)
        self.assertEqual(svg, canvas.render())

    def test_box_overflow_rejected_unless_fit_enabled(self):
        canvas = SvgCanvas("overflow", 200, 100, "오버플로우")
        with self.assertRaises(ValueError):
            canvas.box(10, 10, 40, 40, ["이 문장은 상자보다 훨씬 깁니다"], fit=False)
        canvas.box(10, 10, 40, 40, ["이 문장은 상자보다 훨씬 깁니다"], fit=True)
        self.assertIn("…", canvas.render())


if __name__ == "__main__":
    unittest.main()
