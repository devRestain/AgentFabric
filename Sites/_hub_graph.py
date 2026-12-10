"""Thin, read-only hub topology collector; no Operation code is imported."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from operationkit.arch_graph import ArchGraphBuilder, IGNORE_DIRECTORIES, scan_python_sources
from operationkit.wiki import BuildError

_PRIVATE = {name.lower() for name in IGNORE_DIRECTORIES} | {"state", "runtime", "vault", "secret"}


def _path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise BuildError("hub: invalid source path")
    parts = PurePosixPath(relative)
    if parts.is_absolute() or str(parts) != relative or any(
        part == ".." or part.startswith(".") or part.lower() in _PRIVATE
        or part.endswith((".pem", ".key")) for part in parts.parts
    ):
        raise BuildError(f"hub: private/unsafe source path: {relative}")
    target = root
    for part in parts.parts:
        target /= part
        if target.is_symlink():
            raise BuildError(f"hub: symlink source path: {relative}")
    return target


def _python(root: Path, relative: str, *, recursive: bool = False) -> list[str]:
    folder = _path(root, relative)
    if not folder.is_dir():
        return []
    found = []
    for child in sorted(folder.iterdir()):
        name = child.name
        if child.is_symlink():
            raise BuildError(f"hub: symlink source path: {relative}/{name}")
        if (name.startswith(".") or name.lower() in _PRIVATE or name == "tests"
                or name.startswith("test_") or name.endswith("_test.py")):
            continue
        candidate = f"{relative}/{name}"
        safe = _path(root, candidate)
        if safe.is_file() and safe.suffix == ".py":
            found.append(candidate)
        elif safe.is_dir() and recursive:
            found.extend(_python(root, candidate, recursive=True))
    return found


def _adoption_label(adoption: dict) -> str:
    if adoption.get("format", 1) == 1:
        return adoption.get("core_release_version", "unknown")
    if adoption["format"] == 2:
        profiles = adoption["profiles"]
        return " · ".join([f"kernel {adoption['kernel']}",
                           *(f"{name} {profiles[name]['range']}" for name in sorted(profiles))])
    return "unknown"


def build_hub_graph(repo_root: Path, manifest: dict, entries: list[dict]):
    b = ArchGraphBuilder("agentfabric-hub", "AgentFabric 구조 지도", "정적 소스 구조 · 실행 상태 아님")
    for order, (lane, label) in enumerate((("core", "Core 계약"), ("kit", "공유 구현"), ("ops", "Operation"))):
        b.add_lane(id=lane, label=label, order=order)
    for kind, label, tone in (("summary", "계약 묶음", "accent"), ("module", "Python 모듈", "default"), ("operation", "Operation", "ok")):
        b.add_node_kind(id=kind, label=label, tone=tone)
    for kind, label in (("imports", "가져오기"), ("derives", "생성"), ("adopts_core", "Core 채택"), ("uses_kit", "공유 구현 사용")):
        b.add_edge_kind(id=kind, label=label)

    def read(relative):
        path = _path(repo_root, relative)
        if not path.is_file():
            b.add_notice(f"optional source absent: {relative}")
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise BuildError(f"hub: expected JSON object: {relative}")
        return value

    def scan(paths, **kwargs):
        try:
            result = scan_python_sources(repo_root, paths, **kwargs)
        except ValueError as error:
            raise BuildError(f"hub: {error}") from error
        for notice in result.notices:
            b.add_notice(notice)
        return result

    def edge(source, target, kind, evidence, label=""):
        identity = f"{kind}:{source}->{target}" + (f"@{evidence}" if kind == "imports" else "")
        b.add_edge(id=identity, source=source, target=target, kind=kind, evidence=evidence, label=label)

    catalog = read("Core/contracts/catalog.json")
    release = read("Core/release/manifest.json")
    for record in release.get("files", []):
        _path(repo_root, "Core/" + record["path"])
    profiles = release.get("profiles") or {
        name: {"version": record["version"], "status": record["status"]}
        for name, record in catalog.get("profiles", {}).items()
    }
    b.add_node(id="core:catalog", label="Core catalog", lane="core", kind="summary", status="contract",
               metrics={"version": release.get("core_release_version", catalog.get("core_release_version", "unknown")),
                        "files": len(release.get("files", []))},
               detail={"digest": release.get("release_digest", ""), "profiles": profiles})
    types = catalog.get("types") or {}
    semantic = catalog.get("semantic_bundle") or {}
    for section in ("types", "semantic_bundle", "generated_sources"):
        if not catalog.get(section):
            b.add_notice(f"optional catalog section absent: {section}")
    terms = semantic.get("terms") or []
    dimensions = {}
    for term in terms:
        dimensions.setdefault(term.get("dimension", "unknown"), []).append(term.get("id", "unknown"))
    dimensions = {key: sorted(values) for key, values in sorted(dimensions.items())}
    groups = {
        "schemas": ({"schemas": len(types)}, {"names": sorted(types)}),
        "ontology": ({"dimensions": len(dimensions), "terms": len(terms), "relations": len(semantic.get("relations", []))},
                     {"dimensions": dimensions}),
        "ownership": ({}, {}),
    }
    # Group generated contracts, never expand every schema/term into a flat node.
    generated = {}
    for record in catalog.get("generated_sources") or []:
        relative = record["path"]
        _path(repo_root, "Core/" + relative)
        group = "ownership" if relative.startswith("contracts/") else relative.split("/")[0]
        generated.setdefault(group, []).append(relative)
    for group, paths in sorted(generated.items()):
        metrics, detail = groups.get(group, ({}, {}))
        b.add_node(id=f"core:{group}", label=group, lane="core", kind="summary", status="generated",
                   metrics=metrics, detail={**detail, "outputs": sorted(paths)})
        edge("core:catalog", f"core:{group}", "derives", "Core/contracts/catalog.json:generated_sources")
    tools = scan(_python(repo_root, "Core/tools"))
    b.add_node(id="core:tools", label="Core tools", lane="core", kind="summary", status="implemented",
               metrics={"modules": len(tools.modules)}, detail={"files": [m.path for m in tools.modules]})

    # Initializers are packaging, not standalone hub modules; scan only retained nodes.
    kit = scan(path for path in _python(repo_root, "OperationKit/src/operationkit")
               if PurePosixPath(path).name != "__init__.py")
    kit_names = {}
    for module in kit.modules:
        kit_names[module.module] = "kit:" + module.path
        b.add_node(id=kit_names[module.module], label=module.module, lane="kit", kind="module", status="implemented",
                   metrics=module.metrics)
    for item in kit.edges:
        edge("kit:" + item.source, "kit:" + item.target, "imports", item.evidence)

    by_id = {entry["id"]: entry for entry in entries}
    if len(by_id) != len(entries) or set(by_id) != set(manifest["operations"]):
        raise BuildError("hub: duplicate or missing registered metadata")
    for op in sorted(manifest["operations"]):
        entry = by_id[op]
        source = entry["source_root"]
        if len(PurePosixPath(source).parts) != 2 or not source.startswith("Operations/"):
            raise BuildError("hub: source_root must name an Operation")
        _path(repo_root, source)
        for relative in entry["public_sources"]:
            _path(repo_root, f"{source}/{relative}")
        adoption = read(f"{source}/config/core-adoption.json")
        sources = scan(_python(repo_root, f"{source}/src", recursive=True), external_prefixes=("operationkit",))
        if not sources.modules:
            b.add_notice(f"{op}: no Python implementation modules")
        node = f"op:{op}"
        b.add_node(id=node, label=entry["title"], subtitle=entry["summary"], owner=op, lane="ops", kind="operation",
                   status="implemented" if sources.modules else "contract" if adoption else "planned",
                   metrics={"modules": len(sources.modules), "public_sources": len(entry["public_sources"])},
                   links={"page": f"{op}/index.html", "wiki": f"{op}/wiki/index.html"})
        if adoption:
            edge(node, "core:catalog", "adopts_core", f"{source}/config/core-adoption.json", _adoption_label(adoption))
        references = {}
        for ref in sources.external_imports:
            name = ref.module
            while name and name not in kit_names:
                name = name.rpartition(".")[0]
            if name:
                references.setdefault(kit_names[name], set()).add(ref.evidence)
            else:
                b.add_notice(f"{op}: unresolved shared import {ref.module} ({ref.evidence})")
        for target, evidence in sorted(references.items()):
            edge(node, target, "uses_kit", ", ".join(sorted(evidence)))

    if _path(repo_root, "Host").is_dir():
        host = scan(_python(repo_root, "Host", recursive=True))
        if host.modules:
            b.add_lane(id="host", label="호스트 도구", order=3)
            for module in host.modules:
                b.add_node(id="host:" + module.path, label=module.path, lane="host", kind="module", status="implemented", metrics=module.metrics)
            for item in host.edges:
                edge("host:" + item.source, "host:" + item.target, "imports", item.evidence)
    else:
        b.add_notice("optional source absent: Host")
    return b.build()
