#!/usr/bin/env python3
"""Build/check the static Sites publication; serve it only through OperationKit ExOps."""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import posixpath
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from collections.abc import Iterable, Mapping

from operationkit.arch_graph import ArchGraph, build_operation_graph, parse_js_assignment
from operationkit.sites import PublishedSite
from operationkit.wiki import (
    ASSETS, GRAPH_ASSETS, BuildError, DiagramRenderer, SpecificationExtension, WikiConfig,
    build as build_wiki, export_sources, graph_fallback, load_data,
)
from site_checks import Parsed, REMOTE_JS, SCHEME, css_loads_remote

ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "sites.json"
EXPORT_MANIFEST = "export-manifest.json"
_LEGACY_LABEL = '<strong>레거시 자료 — 갱신 중단, 추후 조정 예정</strong>'
_OP_ID = re.compile(r"[a-z][a-z0-9-]*")
_PRIVATE_PARTS = {"state", "states", "runtime", "runtimes", "credentials", ".git"}


def bounded(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if not relative or path.is_absolute() or any(part in {"..", ".git"} for part in path.parts):
        raise BuildError(f"invalid publication path: {relative}")
    target = root
    for part in path.parts:
        target /= part
        if target.is_symlink():
            raise BuildError(f"publication paths cannot be symlinks: {relative}")
    return target


def _load_module(operation_id: str, filename: str, label: str):
    module_path = bounded(ROOT, f"{operation_id}/{filename}")
    if not module_path.is_file():
        raise BuildError(f"{operation_id}: {label} require {operation_id}/{filename}")
    module_name = f"_sites_{filename.removesuffix('.py').strip('_')}_{operation_id.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise BuildError(f"{operation_id}: unable to load {operation_id}/{filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_diagrams(operation_id: str, requested: object) -> dict[str, DiagramRenderer]:
    """Load Operation-owned diagram renderers explicitly allowlisted in ``site.json``."""
    if not requested:
        return {}
    if (not isinstance(requested, list)
            or any(not isinstance(name, str) or not name for name in requested)
            or len(requested) != len(set(requested))):
        raise BuildError(f"{operation_id}: invalid diagram list")
    module = _load_module(operation_id, "_diagrams.py", "diagrams")
    available = getattr(module, "DIAGRAMS", None)
    if not isinstance(available, dict):
        raise BuildError(f"{operation_id}: _diagrams.py must define DIAGRAMS")
    renderers: dict[str, DiagramRenderer] = {}
    for name in requested:
        renderer = available.get(name)
        if not callable(renderer):
            raise BuildError(f"{operation_id}: unknown diagram {name}")
        renderers[name] = renderer
    return renderers


def load_adapter(operation_id: str, *, required: bool = False):
    """Load an optional Operation-owned adapter module from ``<operation_id>/_adapter.py``."""
    module_path = bounded(ROOT, f"{operation_id}/_adapter.py")
    if not module_path.is_file():
        if required:
            raise BuildError(f"{operation_id}: extension requires {operation_id}/_adapter.py")
        return None
    return _load_module(operation_id, "_adapter.py", "extension")


def load_graphs(operation_id: str, requested: object) -> dict:
    """Only allow named owner builders or the zero-code generic graph."""
    if (not isinstance(requested, list)
            or any(not isinstance(name, str) or not name.strip() for name in requested)
            or len(requested) != len(set(requested))):
        raise BuildError(f"{operation_id}: invalid graph list")
    if not requested:
        return {}
    adapter = load_adapter(operation_id)
    available = getattr(adapter, "GRAPHS", {})
    enrich = getattr(adapter, "enrich_graph", None)
    if not isinstance(available, Mapping) or (enrich is not None and not callable(enrich)):
        raise BuildError(f"{operation_id}: invalid graph adapter")

    def additive(config, data):
        graph = build_operation_graph(config, data)
        result = enrich(graph, config, data)
        if not isinstance(result, ArchGraph):
            raise BuildError(f"{operation_id}: enrich_graph must return ArchGraph")
        result.validate()
        for field in ("lanes", "node_kinds", "edge_kinds", "nodes", "edges"):
            records = {record.id: record for record in getattr(result, field)}
            if any(records.get(record.id) != record for record in getattr(graph, field)):
                raise BuildError(f"{operation_id}: enrich_graph must be additive ({field})")
        return result

    builders = {}
    for name in requested:
        if name in available:
            builder = available[name]
        elif callable(enrich):
            builder = additive
        elif name == "auto":
            builder = build_operation_graph
        else:
            raise BuildError(f"{operation_id}: unknown graph {name}")
        if not callable(builder):
            raise BuildError(f"{operation_id}: invalid graph builder {name}")
        builders[name] = builder
    return builders


def load_manifest() -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise BuildError("unsupported sites.json version")
    registered = manifest.get("operations")
    if (not isinstance(registered, list)
            or any(not isinstance(op, str) or not _OP_ID.fullmatch(op) for op in registered)
            or len(registered) != len(set(registered))):
        raise BuildError("registration must contain unique Operation IDs")
    frozen = manifest.setdefault("frozen", [])
    if (not isinstance(frozen, list)
            or any(not isinstance(op, str) or op not in registered for op in frozen)
            or len(frozen) != len(set(frozen))):
        raise BuildError("frozen must contain unique registered Operation IDs")
    return manifest


def load_entry(operation_id: str, *, frozen: bool = False) -> dict:
    entry = json.loads(bounded(ROOT, f"{operation_id}/site.json").read_text(encoding="utf-8"))
    return validate_entry(entry, operation_id, frozen=frozen)


def validate_entry(entry: dict, operation_id: str, *, frozen: bool = False) -> dict:
    if entry.get("id") != operation_id:
        raise BuildError("registration and Operation metadata disagree")
    if not _OP_ID.fullmatch(operation_id) or entry.get("owner") != operation_id:
        raise BuildError("Operation id and owner must match the lowercase URL namespace")
    if entry.get("surfaces") != {"landing": f"/{operation_id}/", "wiki": f"/{operation_id}/wiki/"}:
        raise BuildError(f"{operation_id}: advertise only the implemented landing and wiki")
    source_parts = PurePosixPath(entry["source_root"]).parts
    if len(source_parts) != 2 or source_parts[0] != "Operations":
        raise BuildError(f"{operation_id}: source_root must name its owning Operation")
    if frozen:
        return entry  # Hub metadata only; do not load the legacy wiki's build inputs.
    if entry.get("wiki_source") != {"path": f"{operation_id}/_source"}:
        raise BuildError("canonical wiki originals must live in their Sites namespace")
    bounded(ROOT, entry["wiki_source"]["path"])
    public_sources = tuple(entry["public_sources"])
    if len(public_sources) != len(set(public_sources)):
        raise BuildError(f"{operation_id}: duplicate public source")
    for relative in public_sources:
        path = PurePosixPath(relative)
        if any(part.lower() in _PRIVATE_PARTS or part.startswith(".") for part in path.parts):
            raise BuildError(f"runtime/private files are not public source: {relative}")
    wiki = entry["wiki"]
    load_diagrams(operation_id, wiki.get("diagrams", []))
    load_graphs(operation_id, wiki.get("graphs", []))
    if wiki.get("extension"):
        load_adapter(operation_id, required=True)
    return entry


def configuration(entry: dict, repo_root: Path) -> WikiConfig:
    operation_id = entry["id"]
    validate_entry(entry, operation_id)
    operation_root = bounded(repo_root, entry["source_root"])
    if not operation_root.is_dir():
        raise BuildError(f"{operation_id}: owner source directory not found: {operation_root}")
    source_path = bounded(ROOT, entry["wiki_source"]["path"])
    public_sources = tuple(entry["public_sources"])
    for relative in public_sources:
        bounded(operation_root, relative)
    wiki = entry["wiki"]
    extension: SpecificationExtension | None = None
    if wiki.get("extension"):
        adapter = load_adapter(operation_id, required=True)
        builder = getattr(adapter, "build_extension", None)
        if not callable(builder):
            raise BuildError(f"{operation_id}: _adapter.py must define build_extension")
        extension = builder(wiki["extension"], operation_root)
    return WikiConfig(
        operation_id=operation_id, title=entry["title"], operation_root=operation_root,
        source=source_path,
        groups=tuple((label, tuple(slugs)) for label, slugs in wiki["groups"]),
        documents={key: (value["path"], value["title"]) for key, value in wiki.get("documents", {}).items()},
        labels=wiki.get("labels", {}), public_sources=public_sources,
        source_base=wiki.get("source_base", "."), extension=extension,
        diagrams=load_diagrams(operation_id, wiki.get("diagrams", [])),
        purpose_map=tuple(wiki.get("purpose_map", [])),
        graphs=load_graphs(operation_id, wiki.get("graphs", [])),
    )


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def page(title: str, body: str, prefix: str = "", *, head: str = "", scripts: str = "") -> bytes:
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="theme-color" content="#f5f6f3">
<title>{esc(title)}</title><link rel="stylesheet" href="{prefix}assets/wiki.css"><link rel="stylesheet" href="{prefix}assets/site.css">{head}</head>
<body class="wiki site"><a class="skip" href="#content">본문으로</a>
<header class="site-header"><a href="{prefix}index.html" translate="no">AgentFabric</a><span>Operation이 소유하는 설명과 근거</span></header>
<main id="content" class="site-main">{body}</main>
<footer class="site-footer">정적 설명 사이트입니다. 실행 중인 서비스의 성공이나 배포 상태를 표시하지 않습니다.</footer>{scripts}</body></html>
'''.encode("utf-8")


def landing(entry: dict, *, frozen: bool) -> bytes:
    purposes = []
    for item in entry["wiki"].get("purpose_map", []):
        purposes.append(
            f'<details class="purpose-step"><summary>{esc(item["purpose"])}</summary>'
            f'<p>{esc(item["explanation"])}</p><p><a href="wiki/{esc(item["page"])}.html">위키에서 흐름 읽기</a> · '
            f'<a href="source/{esc(item["source"])}.html">선별된 근거 문서·코드 읽기</a></p></details>'
        )
    legacy_notice = f'<p class="availability">{_LEGACY_LABEL}</p>\n' if frozen else ''
    body = f'''<nav class="breadcrumb" aria-label="위치"><a href="../index.html">AgentFabric</a> › <span aria-current="page">{esc(entry["title"])}</span></nav>
<h1 translate="no">{esc(entry["title"])}</h1><p class="lead">{esc(entry["summary"])}</p>
{legacy_notice}<p class="availability">{esc(entry["availability"])}</p>
<p class="entry-link"><a href="wiki/index.html">{esc(entry["title"])} 기술 위키 읽기</a></p>
<h2>하고 싶은 일에서 근거까지</h2><p>질문을 펼치면 쉬운 설명, 처리 흐름, 선별된 근거 문서·코드를 차례로 볼 수 있습니다.</p>
<section class="purpose-map" aria-label="목적과 근거 연결">{"".join(purposes)}</section>
<h2>이곳과 실행 화면의 차이</h2><p>위키는 Operation의 소스와 문서를 바탕으로 동작을 설명하며 구현과 계획을 구분합니다. 실행·변경 요청은 소유 Operation의 ExOps가 처리합니다. 이 페이지는 Owner·State·Vault에 접근하지 않으며, 실행되지 않은 콘솔을 연결하지 않습니다.</p>
<p><a href="wiki/status.html">현재 상태와 확인 범위</a>를 먼저 읽으면 구현, 계획, 실제 관찰을 구별할 수 있습니다.</p>'''
    return page(f"{entry['title']} · AgentFabric", body, "../")


def operation_exports(operation: str) -> dict[str, dict]:
    return json.loads(bounded(ROOT, f"{operation}/{EXPORT_MANIFEST}").read_bytes())["files"]


def build(
    repo_root: Path, operation: str | None = None, *, refreeze: bool = False, for_check: bool = False,
) -> tuple[dict[str, bytes], dict[str, str], list[WikiConfig]]:
    manifest = load_manifest()
    outputs: dict[str, bytes] = {}
    owners: dict[str, str] = {}
    configs = []

    def add(relative: str, content: bytes, owner: str):
        bounded(ROOT, relative)
        if relative in outputs:
            raise BuildError(f"duplicate publication path: {relative}")
        outputs[relative], owners[relative] = content, owner

    registered = manifest["operations"]
    if operation is not None and operation not in registered:
        raise BuildError(f"Operation is not registered: {operation}")
    frozen = set(manifest["frozen"])
    if refreeze and operation not in frozen:
        raise BuildError("--refreeze requires --operation <id> naming one frozen Operation")
    retained = frozen - {operation} if refreeze else frozen
    include_hub = operation is None and not for_check
    selected = [operation] if operation else registered
    rows = []
    entries = []
    for operation_id in selected:
        keep_published = operation_id in retained
        if keep_published and not include_hub:
            continue
        entry = load_entry(operation_id, frozen=keep_published)
        if include_hub:
            entries.append(entry)
            label = '<br>' + _LEGACY_LABEL if operation_id in frozen else ''
            rows.append(f'<tr><th scope="row"><a href="{operation_id}/index.html" translate="no">{esc(entry["title"])}</a></th>'
                        f'<td>{esc(entry["summary"])}{label}</td><td><a href="{operation_id}/wiki/index.html">기술 위키</a></td></tr>')
        if keep_published:
            continue
        config = configuration(entry, repo_root)
        configs.append(config)
        base = config.operation_id
        add(f"{base}/index.html", landing(entry, frozen=base in frozen), base)
        for relative, content in build_wiki(config).items():
            add(f"{base}/wiki/{relative}", content, base)
        for relative, content in export_sources(config).items():
            add(f"{base}/source/{relative}", content, base)
        published = {relative: {"owner": owner, "sha256": hashlib.sha256(outputs[relative]).hexdigest()}
                     for relative, owner in sorted(owners.items()) if owner == base}
        outputs[f"{base}/{EXPORT_MANIFEST}"] = (json.dumps({"version": 1, "files": published}, ensure_ascii=False, indent=2) + "\n").encode()
    if for_check:
        return outputs, owners, configs  # Published links and assets were already checked.
    if not include_hub:
        _admit_graph_outputs(outputs)
        return outputs, owners, configs
    # Only a full build consults live topology for the published hub.
    from _hub_graph import build_hub_graph
    graph = build_hub_graph(repo_root, manifest, entries)
    architecture = '''<nav class="breadcrumb" aria-label="위치"><a href="index.html">AgentFabric</a> › <span aria-current="page">구조 지도</span></nav>
<h1>구조 지도</h1><p>공개 소스의 정적 구조와 의존 관계입니다. 실행 상태나 배포 성공을 뜻하지 않습니다. 노드를 선택해 근거를 읽거나 표로 보세요.</p>'''
    architecture += '<section class="arch-graph-host" aria-label="구조 지도">' + graph_fallback(graph, id_prefix="hub-graph") + '</section>'
    add("architecture.html", page("구조 지도 · AgentFabric", architecture,
        head='<link rel="stylesheet" href="assets/arch-graph.css">',
        scripts='<script src="assets/arch-graph-data.js"></script><script src="assets/arch-graph.js"></script>'), "agentfabric")
    for name in ("arch-graph.css", "arch-graph.js"):
        add(f"assets/{name}", (GRAPH_ASSETS / name).read_bytes(), "agentfabric")
    payload = graph.to_js_assignment("AGENTFABRIC_ARCH_GRAPH").encode("utf-8")
    if len(payload) >= 100000:
        raise BuildError("hub architecture graph must be smaller than 100 KB")
    add("assets/arch-graph-data.js", payload, "agentfabric")
    body = '''<h1>무엇을 만드는지,<br>코드가 어떻게 이어지는지.</h1>
<p class="lead">AgentFabric은 각자의 목적과 권한을 가진 Operation이 함께 일하는 환경입니다. 여기서는 실행 버튼 대신, 목적에서 실제 구현까지 이어지는 길을 읽습니다.</p>
<p class="entry-link"><a href="architecture.html">전체 구조 지도와 코드 의존 관계 읽기</a></p>
<h2>Operation을 고르세요</h2><div class="table-wrap"><table class="operation-index"><thead><tr><th>Operation</th><th>무엇을 하나요</th><th>처음 읽을 곳</th></tr></thead><tbody>''' + "".join(rows) + '''</tbody></table></div>
<h2>같은 사이트, 다른 소유자</h2><p>이곳은 기존 게시물을 보존하는 레거시 사이트입니다. 동결된 위키는 게시 시점의 자료이며, Operation에 위키 유지 의무는 없습니다.</p>
<p>페이지의 “구현됨”은 코드의 범위를 뜻합니다. 실행 중·전달 성공·검토 완료는 각 Operation의 별도 근거가 있어야 합니다. 이 사이트는 비공개 tailnet 열람을 위한 정적 문서이며, 인터넷 공개나 서비스 기동을 자동으로 설정하지 않습니다.</p>'''
    add("index.html", page("AgentFabric · 목적에서 구현까지", body), "agentfabric")
    add("assets/wiki.css", (ASSETS / "wiki.css").read_bytes(), "agentfabric")
    add("assets/site.css", (ROOT / "content/site.css").read_bytes(), "agentfabric")
    published = {relative: {"owner": owner, "sha256": hashlib.sha256(outputs[relative]).hexdigest()}
                 for relative, owner in sorted(owners.items()) if owner == "agentfabric"}
    outputs[EXPORT_MANIFEST] = (json.dumps({"version": 1, "operations": registered, "files": published}, ensure_ascii=False, indent=2) + "\n").encode()
    _admit_graph_outputs(outputs, {path for op in retained for path in operation_exports(op)})
    return outputs, owners, configs


def _inspect_asset(relative: str, content: bytes, parsed: dict[str, Parsed], graphs: dict | None = None) -> list[str]:
    failures = []
    if relative.endswith("/arch-graph-data.js"):
        try:
            hub = relative == "assets/arch-graph-data.js"
            if not hub and not re.fullmatch(r"[a-z][a-z0-9-]*/wiki/assets/arch-graph-data\.js", relative):
                raise ValueError("invalid graph publication location")
            payload = parse_js_assignment(content.decode("utf-8"),
                "AGENTFABRIC_ARCH_GRAPH" if hub else "OPERATION_ARCH_GRAPHS")
            if not hub and (not payload or any(not key.strip() for key in payload)):
                raise ValueError("graph names must be nonempty")
            decoded = [ArchGraph.from_dict(value) for value in ([payload] if hub else payload.values())]
            if graphs is not None:
                graphs[relative] = decoded
        except (ValueError, TypeError) as error:
            failures.append(f"{relative}: invalid graph data: {error}")
    elif relative.endswith(".html"):
        parser = Parsed()
        parser.feed(content.decode("utf-8"))
        parsed[relative] = parser
    elif relative.endswith(".css") and css_loads_remote(content.decode("utf-8")):
        failures.append(f"{relative}: remote CSS resource")
    elif relative.endswith(".js") and not relative.endswith("/search-index.js") and REMOTE_JS.search(content.decode("utf-8")):
        failures.append(f"{relative}: network-capable script")
    return failures


def _validate_graph_links(graphs: dict, parsed: dict[str, Parsed], available: set[str] | dict[str, bytes | None]) -> list[str]:
    failures = []
    for relative, records in graphs.items():
        # Payload URLs are page-relative, NEVER relative to the assets directory.
        base = "" if relative == "assets/arch-graph-data.js" else relative.removesuffix("assets/arch-graph-data.js")
        for graph in records:
            for node in graph.nodes:
                for url in node.links.values():
                    path, _, anchor = url.partition("#")
                    target = posixpath.normpath(posixpath.join(base, unquote(path)))
                    if target not in available or target == EXPORT_MANIFEST or target.endswith("/" + EXPORT_MANIFEST):
                        failures.append(f"{relative}: graph {node.id}: unpublished target {url}")
                        continue
                    if anchor:
                        if target not in parsed:
                            if target.endswith(".html"):
                                content = available.get(target) if isinstance(available, dict) else None
                                if content is None:
                                    content = bounded(ROOT, target).read_bytes()
                                parser = Parsed()
                                parser.feed(content.decode("utf-8"))
                                parsed[target] = parser
                        if target not in parsed or unquote(anchor) not in parsed[target].ids:
                            failures.append(f"{relative}: graph {node.id}: missing anchor {url}")
    return failures


def _admit_graph_outputs(outputs: dict[str, bytes], retained: Iterable[str] = ()) -> None:
    graphs = {}
    failures = []
    for relative, content in outputs.items():
        if relative.endswith("/arch-graph-data.js"):
            failures.extend(_inspect_asset(relative, content, {}, graphs))
    available = dict.fromkeys(retained) | outputs
    failures.extend(_validate_graph_links(graphs, {}, available))
    if failures:
        raise BuildError("\n".join(failures))


def _validate_html_documents(parsed: dict[str, Parsed], available: set[str] | dict[str, bytes | None], graphs: dict | None = None) -> list[str]:
    failures = _validate_graph_links(graphs or {}, parsed, available)
    for relative, parser in parsed.items():
        failures.extend(f"{relative}: {v}" for v in parser.violations)
        failures.extend(f"{relative}: duplicate id {v}" for v in parser.duplicate_ids)
        if any(SCHEME.match(url.strip()) for _, url in parser.loads):
            failures.append(f"{relative}: remote resource load")
        if any(css_loads_remote(style) for style in parser.styles) or any(s.strip() for s in parser.scripts):
            failures.append(f"{relative}: inline executable or remote style")
        for _, url in parser.links:
            if SCHEME.match(url):
                continue
            path, _, anchor = url.partition("#")
            target = posixpath.normpath(posixpath.join(posixpath.dirname(relative), unquote(path))) if path else relative
            if target.endswith("/"):
                target += "index.html"
            if target not in available:
                failures.append(f"{relative}: unpublished target {url} (build shared hub once before scoped checks)")
            elif anchor and target in parsed and unquote(anchor) not in parsed[target].ids:
                failures.append(f"{relative}: missing anchor {url}")
    return failures


def check_published(operation: str | None = None) -> tuple[list[str], int, list[str]]:
    """Verify published artifacts, manifests, digests, and links in the published tree."""
    manifest = load_manifest()
    registered = manifest["operations"]
    if operation is not None and operation not in registered:
        raise BuildError(f"Operation is not registered: {operation}")
    selected = [operation] if operation else registered

    site = PublishedSite(ROOT)
    root_manifest = json.loads(bounded(ROOT, EXPORT_MANIFEST).read_bytes())
    failures: list[str] = []
    if root_manifest.get("operations", []) != registered:
        failures.append("export-manifest.json: operations list differs from sites.json")

    expected: dict[str, dict] = {}
    if operation is None:
        expected.update(root_manifest["files"])
        for required_page in ("index.html", "architecture.html"):
            if required_page not in expected:
                failures.append(f"hub: missing required published surface {required_page}")
    for op in selected:
        if op not in manifest["frozen"]:
            load_entry(op)
        files = operation_exports(op)
        for required_page in (f"{op}/index.html", f"{op}/wiki/index.html"):
            if required_page not in files:
                failures.append(f"{op}: missing required published surface {required_page}")
        expected.update(files)

    parsed: dict[str, Parsed] = {}
    graphs = {}
    for relative, record in sorted(expected.items()):
        path = bounded(ROOT, relative)
        if not path.is_file():
            failures.append(f"{relative}: missing published file")
            continue
        content = path.read_bytes()
        digest = record.get("sha256")
        if not isinstance(digest, str) or hashlib.sha256(content).hexdigest() != digest:
            failures.append(f"{relative}: sha256 mismatch against export manifest")
        failures.extend(_inspect_asset(relative, content, parsed, graphs))

    failures.extend(_validate_html_documents(parsed, set(site.files), graphs))
    return failures, len(expected), selected


def check(outputs: dict[str, bytes], configs: list[WikiConfig]) -> list[str]:
    """Compare unfrozen output and run source-dependent adapter checks."""
    failures = []
    parsed: dict[str, Parsed] = {}
    parse_pages = any(config.extension is not None for config in configs)
    for relative, content in outputs.items():
        path = bounded(ROOT, relative)
        if not path.is_file() or path.read_bytes() != content:
            failures.append(f"{relative}: missing or stale (run make build)")
        if parse_pages and relative.endswith(".html"):
            _inspect_asset(relative, content, parsed)
    for config in configs:
        if config.extension is None:
            continue
        data = load_data(config)
        pages = [p for name, p in parsed.items() if name.startswith(f"{config.operation_id}/wiki/")]
        ids = set().union(*(p.ids for p in pages)) if pages else set()
        for rows in data.acceptance.values():
            for acceptance, _ in rows:
                if acceptance not in ids:
                    failures.append(f"{config.operation_id}: missing acceptance {acceptance}")
        adapter = load_adapter(config.operation_id, required=False)
        pub_check = getattr(adapter, "check_publication", None) if adapter is not None else None
        if callable(pub_check):
            failures.extend(pub_check(config, data, parsed))
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operation", help="build/check only this Operation namespace")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--refreeze", action="store_true", help="regenerate one frozen --operation (one-time owner approval required)")
    args = parser.parse_args(argv)
    repo_root = REPO_ROOT.resolve()
    try:
        if args.check:
            failures, published_count, selected = check_published(args.operation)
            if not failures:
                outputs, _, configs = build(repo_root, args.operation, for_check=True)
                failures.extend(check(outputs, configs))
            if failures:
                print("\n".join(failures), file=sys.stderr)
                return 1
            print(
                f"sites-check: {len(selected)} Operations, {published_count} published files; "
                "manifests, SHA-256, links and local assets verified; "
                f"source freshness verified for {len(configs)} unfrozen Operations"
            )
            return 0
        outputs, owners, configs = build(repo_root, args.operation, refreeze=args.refreeze)
        if not outputs:
            print(f"sites: {args.operation} is frozen; published files left unchanged")
            return 0
        frozen = set(load_manifest()["frozen"])
        manifests = [relative for relative in outputs if relative.endswith(EXPORT_MANIFEST)]
        for relative_manifest in manifests:
            old = bounded(ROOT, relative_manifest)
            if old.exists():
                prior = json.loads(old.read_text())["files"]
                for relative in prior.keys() - outputs.keys():
                    expected_owner = relative_manifest.split("/")[0] if "/" in relative_manifest else "agentfabric"
                    if expected_owner != "agentfabric" and not relative.startswith(expected_owner + "/"):
                        raise BuildError("prior manifest crosses an Operation namespace")
                    if relative_manifest == EXPORT_MANIFEST and frozen.intersection(PurePosixPath(relative).parts[:1]):
                        continue  # Only an Operation's own manifest may prune its frozen files.
                    bounded(ROOT, relative).unlink(missing_ok=True)
        for relative, content in sorted(outputs.items(), key=lambda item: item[0].endswith(EXPORT_MANIFEST)):
            path = bounded(ROOT, relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.read_bytes() != content:
                path.write_bytes(content)
        print(f"sites: {len(configs)} Operations, {len(owners)} published files in {ROOT}")
        return 0
    except (BuildError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"sites failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
