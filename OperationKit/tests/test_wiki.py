import re
import tempfile
import unittest
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from operationkit.arch_graph import (
    ArchGraph, ArchGraphBuilder, build_operation_graph, parse_js_assignment,
)
from operationkit.wiki import (
    GRAPH_ASSETS, BuildError, SpecificationExtension, StateColumn, StateTable, WikiConfig,
    build, export_sources, graph_fallback, markdown_ids,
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

    def graph_fixture(self, links=None):
        builder = ArchGraphBuilder("test", "공개 구조 <예시>", "정적 추출")
        builder.add_lane(id="code", label="구현", order=0)
        builder.add_node_kind(id="module", label="모듈", tone="accent")
        builder.add_edge_kind(id="imports", label="가져옴", style="dashed")
        builder.add_node(id="a", label="접수 <A>", lane="code", kind="module", status="implemented",
                         links=links if links is not None else {"wiki": "usage.html#결과", "source": "../source/README.md.html#근거"},
                         metrics={"lines": 3}, detail={"symbols": ["receive"]})
        builder.add_node(id="b", label="의존 B", lane="code", kind="module", status="contract")
        builder.add_edge(id="ab", source="a", target="b", kind="imports", evidence="README.md:1")
        return builder.build()

    def test_graph_auto_opt_in_fallback_data_and_page_specific_assets(self):
        wiki = self.make_wiki()
        original = build(wiki)
        (wiki.source / "index.md").write_text("# 구조\n\n{{graph:auto}}\n")
        config = replace(wiki, graphs={"auto": build_operation_graph})
        outputs = build(config)
        self.assertEqual(set(outputs) - set(original),
                         {"assets/arch-graph.css", "assets/arch-graph.js", "assets/arch-graph-data.js"})
        index, usage = outputs["index.html"].decode(), outputs["usage.html"].decode()
        self.assertIn('class="arch-graph-host"', index)
        self.assertIn('data-graph-key="auto"', index)
        self.assertIn('class="arch-graph-fallback" open', index)
        self.assertIn('<caption>노드와 공개 근거</caption>', index)
        self.assertIn('<caption>연결 관계와 추출 근거</caption>', index)
        self.assertIn('href="../source/README.md.html"', index)
        for asset in ("arch-graph.css", "arch-graph.js", "arch-graph-data.js"):
            self.assertIn('"assets/' + asset + '"', index)
            self.assertNotIn(asset, usage)
        payload = parse_js_assignment(outputs["assets/arch-graph-data.js"].decode(), "OPERATION_ARCH_GRAPHS")
        self.assertEqual(set(payload), {"auto"})
        self.assertEqual(ArchGraph.from_dict(payload["auto"]).scope, "operation:sample")
        self.assertEqual(outputs, build(config))

    def test_unused_graph_allowlist_is_byte_identical_and_never_called(self):
        wiki = self.make_wiki()
        original = build(wiki)

        def unused(_config, _data):
            self.fail("unused graph builder was called")

        self.assertEqual(original, build(replace(wiki, graphs={"unused": unused})))
        self.assertFalse(any("arch-graph" in name for name in original))

    def test_graph_builder_called_once_and_fallback_ids_are_unique(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 구조\n\n## graph-auto-node-0\n\n{{graph:auto}}\n\n{{graph:auto}}\n")
        calls = []

        def graph(config, data):
            calls.append((config, data))
            return self.graph_fixture()

        config = replace(wiki, graphs={"auto": graph})
        outputs = build(config)
        self.assertEqual(len(calls), 1)
        index = outputs["index.html"].decode()
        self.assertEqual(index.count('data-graph-key="auto"'), 2)
        self.assertIn('href="usage.html#결과"', index)
        self.assertIn('href="../source/README.md.html#근거"', index)
        self.assertIn('접수 &lt;A&gt;', index)

        class Links(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids, self.hrefs = [], []

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if "id" in values:
                    self.ids.append(values["id"])
                if tag == "a" and "href" in values:
                    self.hrefs.append(values["href"])

        parsed = Links()
        parsed.feed(index)
        self.assertEqual(len(parsed.ids), len(set(parsed.ids)))
        self.assertTrue(any(href.startswith("#graph-auto") for href in parsed.hrefs))
        self.assertTrue(all(href[1:] in parsed.ids for href in parsed.hrefs if href.startswith("#") and href != "#"))

    def test_graphs_reject_unknown_builder_invalid_return_and_unpublished_links(self):
        wiki = self.make_wiki()
        (wiki.source / "index.md").write_text("# 구조\n\n{{graph:auto}}\n")
        with self.assertRaisesRegex(BuildError, "not enabled"):
            build(wiki)
        with self.assertRaisesRegex(BuildError, "return ArchGraph"):
            build(replace(wiki, graphs={"auto": lambda _config, _data: {}}))
        for links, error in (
            ({"wiki": "missing.html"}, "unknown wiki page"),
            ({"wiki": "usage.html#missing"}, "has no anchor"),
            ({"source": "../source/private.py.html"}, "not approved"),
            ({"source": "README.md"}, "viewer URL"),
            ({"source": "../source/README.md.html#missing"}, "has no anchor"),
        ):
            with self.subTest(links=links), self.assertRaisesRegex(BuildError, error):
                build(replace(wiki, graphs={"auto": lambda _config, _data, links=links: self.graph_fixture(links)}))
        (wiki.source / "index.md").write_text("# 구조\n\n{{graph:disabled}}\n")
        with self.assertRaisesRegex(BuildError, "not enabled"):
            build(replace(wiki, graphs={"auto": build_operation_graph}))

    def test_graph_config_validation_and_empty_graph(self):
        wiki = self.make_wiki()
        for invalid in (("auto",), {"auto": None}, {"": lambda c, d: None}, {"  ": lambda c, d: None}, {7: lambda c, d: None}):
            with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                replace(wiki, graphs=invalid)
        empty = ArchGraph("empty", "빈 지도")
        fragment = graph_fallback(empty)
        self.assertIn("노드 0개", fragment)
        self.assertIn("<table>", fragment)
        with self.assertRaises(BuildError):
            graph_fallback(empty, id_prefix='bad"prefix')

    def test_graph_assets_are_offline_domain_agnostic_and_external_only(self):
        javascript = (GRAPH_ASSETS / "arch-graph.js").read_text()
        stylesheet = (GRAPH_ASSETS / "arch-graph.css").read_text()
        remote_js = re.compile(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|\bimport\s*\(|importScripts", re.I)
        remote_css = re.compile(r"url\(\s*['\"]?\s*(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)|@import", re.I)
        self.assertIsNone(remote_js.search(javascript))
        self.assertIsNone(remote_css.search(stylesheet))
        self.assertIsNone(re.search(r"KnowledgeOS|HermesTrace|LemnosIsland|Temporal|CoreRelease|\bCore\b|\bCapability\b", javascript + stylesheet))
        self.assertNotIn("innerHTML", javascript)
        self.assertIn("normalize('NFC')", javascript)
        self.assertIn("aria-live", javascript)
        self.assertIn("pointerdown", javascript)
        self.assertIn("prefers-color-scheme: dark", stylesheet)
        self.assertIn("899.98px", stylesheet)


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
