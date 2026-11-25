#!/usr/bin/env python3
"""Build/check the static Sites publication; serve it only through OperationKit ExOps."""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import os
import posixpath
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from operationkit.sites import PublishedSite
from operationkit.wiki import (
    ASSETS, BuildError, DiagramRenderer, SpecificationExtension, WikiConfig,
    build as build_wiki, export_sources, load_data,
)
from site_checks import Parsed, REMOTE_JS, SCHEME, css_loads_remote, normalize

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "sites.json"
EXPORT_MANIFEST = "export-manifest.json"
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


def load_manifest() -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise BuildError("unsupported sites.json version")
    registered = manifest.get("operations")
    if (not isinstance(registered, list)
            or len(registered) != len(set(registered))
            or any(not isinstance(op, str) or not _OP_ID.fullmatch(op) for op in registered)):
        raise BuildError("registration must contain unique Operation IDs")
    return manifest


def load_entry(operation_id: str) -> dict:
    entry = json.loads(bounded(ROOT, f"{operation_id}/site.json").read_text(encoding="utf-8"))
    return validate_entry(entry, operation_id)


def validate_entry(entry: dict, operation_id: str) -> dict:
    if entry.get("id") != operation_id:
        raise BuildError("registration and Operation metadata disagree")
    if not _OP_ID.fullmatch(operation_id) or entry.get("owner") != operation_id:
        raise BuildError("Operation id and owner must match the lowercase URL namespace")
    if entry.get("surfaces") != {"landing": f"/{operation_id}/", "wiki": f"/{operation_id}/wiki/"}:
        raise BuildError(f"{operation_id}: advertise only the implemented landing and wiki")
    source_parts = PurePosixPath(entry["source_root"]).parts
    if len(source_parts) != 2 or source_parts[0] != "Operations":
        raise BuildError(f"{operation_id}: source_root must name its owning Operation")
    if entry.get("wiki_source") != {"root": "sites", "path": f"{operation_id}/_source"}:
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
    if wiki.get("extension"):
        load_adapter(operation_id, required=True)
    return entry


def configuration(entry: dict, fabric_root: Path) -> WikiConfig:
    operation_id = entry["id"]
    validate_entry(entry, operation_id)
    operation_root = bounded(fabric_root, entry["source_root"])
    if not operation_root.is_dir():
        raise BuildError(f"{operation_id}: owner source checkout not found: {operation_root}")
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
        source_base=wiki.get("source_base", "docs/wiki"), extension=extension,
        diagrams=load_diagrams(operation_id, wiki.get("diagrams", [])),
        purpose_map=tuple(wiki.get("purpose_map", [])),
    )


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def page(title: str, body: str, prefix: str = "") -> bytes:
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="theme-color" content="#f5f6f3">
<title>{esc(title)}</title><link rel="stylesheet" href="{prefix}assets/wiki.css"><link rel="stylesheet" href="{prefix}assets/site.css"></head>
<body class="wiki site"><a class="skip" href="#content">본문으로</a>
<header class="site-header"><a href="{prefix}index.html" translate="no">AgentFabric</a><span>Operation이 소유하는 설명과 근거</span></header>
<main id="content" class="site-main">{body}</main>
<footer class="site-footer">정적 설명 사이트입니다. 실행 중인 서비스의 성공이나 배포 상태를 표시하지 않습니다.</footer></body></html>
'''.encode("utf-8")


def landing(entry: dict) -> bytes:
    purposes = []
    for item in entry["wiki"].get("purpose_map", []):
        purposes.append(
            f'<details class="purpose-step"><summary>{esc(item["purpose"])}</summary>'
            f'<p>{esc(item["explanation"])}</p><p><a href="wiki/{esc(item["page"])}.html">위키에서 흐름 읽기</a> · '
            f'<a href="source/{esc(item["source"])}.html">선별된 근거 코드 읽기</a></p></details>'
        )
    body = f'''<nav class="breadcrumb" aria-label="위치"><a href="../index.html">AgentFabric</a> › <span aria-current="page">{esc(entry["title"])}</span></nav>
<h1 translate="no">{esc(entry["title"])}</h1><p class="lead">{esc(entry["summary"])}</p>
<p class="availability">{esc(entry["availability"])}</p>
<p class="entry-link"><a href="wiki/index.html">{esc(entry["title"])} 기술 위키 읽기</a></p>
<h2>하고 싶은 일에서 코드까지</h2><p>질문을 펼치면 쉬운 설명, 실제 처리 흐름, 그 근거인 코드를 차례로 볼 수 있습니다.</p>
<section class="purpose-map" aria-label="목적과 코드 연결">{"".join(purposes)}</section>
<h2>이곳과 실행 화면의 차이</h2><p>위키는 소스에 구현된 동작을 설명합니다. 실행·변경 요청은 소유 Operation의 ExOps가 처리합니다. 이 페이지는 Owner·State·Vault에 접근하지 않으며, 실행되지 않은 콘솔을 연결하지 않습니다.</p>
<p><a href="wiki/status.html">현재 구현과 확인 범위</a>를 먼저 읽으면 구현, 계획, 실제 관찰을 구별할 수 있습니다.</p>'''
    return page(f"{entry['title']} · AgentFabric", body, "../")


def build(fabric_root: Path, operation: str | None = None) -> tuple[dict[str, bytes], dict[str, str], list[WikiConfig]]:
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
    selected = [operation] if operation else registered
    rows = []
    for operation_id in selected:
        entry = load_entry(operation_id)
        config = configuration(entry, fabric_root)
        configs.append(config)
        base = config.operation_id
        add(f"{base}/index.html", landing(entry), base)
        for relative, content in build_wiki(config).items():
            add(f"{base}/wiki/{relative}", content, base)
        for relative, content in export_sources(config).items():
            add(f"{base}/source/{relative}", content, base)
        rows.append(f'<tr><th scope="row"><a href="{base}/index.html" translate="no">{esc(config.title)}</a></th>'
                    f'<td>{esc(entry["summary"])}</td><td><a href="{base}/wiki/index.html">기술 위키</a></td></tr>')
        published = {relative: {"owner": owner, "sha256": hashlib.sha256(outputs[relative]).hexdigest()}
                     for relative, owner in sorted(owners.items()) if owner == base}
        outputs[f"{base}/{EXPORT_MANIFEST}"] = (json.dumps({"version": 1, "files": published}, ensure_ascii=False, indent=2) + "\n").encode()
    if operation is not None:
        return outputs, owners, configs
    body = '''<h1>무엇을 만드는지,<br>코드가 어떻게 이어지는지.</h1>
<p class="lead">AgentFabric은 각자의 목적과 권한을 가진 Operation이 함께 일하는 환경입니다. 여기서는 실행 버튼 대신, 목적에서 실제 구현까지 이어지는 길을 읽습니다.</p>
<h2>Operation을 고르세요</h2><div class="table-wrap"><table class="operation-index"><thead><tr><th>Operation</th><th>무엇을 하나요</th><th>처음 읽을 곳</th></tr></thead><tbody>''' + "".join(rows) + '''</tbody></table></div>
<h2>같은 사이트, 다른 소유자</h2><p>각 Operation은 자신의 설명과 공개 근거를 책임집니다. 기술 위키는 모두 제공하고, 사용 화면·상태 화면·콘솔은 실제 구현과 연결이 있을 때만 추가합니다.</p>
<p>페이지의 “구현됨”은 코드의 범위를 뜻합니다. 실행 중·전달 성공·검토 완료는 각 Operation의 별도 근거가 있어야 합니다. 이 사이트는 비공개 tailnet 열람을 위한 정적 문서이며, 인터넷 공개나 서비스 기동을 자동으로 설정하지 않습니다.</p>'''
    add("index.html", page("AgentFabric · 목적에서 구현까지", body), "agentfabric")
    add("assets/wiki.css", (ASSETS / "wiki.css").read_bytes(), "agentfabric")
    add("assets/site.css", (ROOT / "content/site.css").read_bytes(), "agentfabric")
    published = {relative: {"owner": owner, "sha256": hashlib.sha256(outputs[relative]).hexdigest()}
                 for relative, owner in sorted(owners.items()) if owner == "agentfabric"}
    outputs[EXPORT_MANIFEST] = (json.dumps({"version": 1, "operations": registered, "files": published}, ensure_ascii=False, indent=2) + "\n").encode()
    return outputs, owners, configs


def _inspect_asset(relative: str, content: bytes, parsed: dict[str, Parsed]) -> list[str]:
    failures = []
    if relative.endswith(".html"):
        parser = Parsed()
        parser.feed(content.decode("utf-8"))
        parsed[relative] = parser
    elif relative.endswith(".css") and css_loads_remote(content.decode("utf-8")):
        failures.append(f"{relative}: remote CSS resource")
    elif relative.endswith(".js") and not relative.endswith("/search-index.js") and REMOTE_JS.search(content.decode("utf-8")):
        failures.append(f"{relative}: network-capable script")
    return failures


def _validate_html_documents(parsed: dict[str, Parsed], available: set[str] | dict[str, bytes]) -> list[str]:
    failures = []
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
    """Verify committed publication artifacts and manifests without requiring owner source checkouts."""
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
    for op in selected:
        load_entry(op)
        op_manifest = json.loads(bounded(ROOT, f"{op}/{EXPORT_MANIFEST}").read_bytes())
        files = op_manifest["files"]
        for required_page in (f"{op}/index.html", f"{op}/wiki/index.html"):
            if required_page not in files:
                failures.append(f"{op}: missing required published surface {required_page}")
        expected.update(files)

    parsed: dict[str, Parsed] = {}
    for relative, record in sorted(expected.items()):
        path = bounded(ROOT, relative)
        if not path.is_file():
            failures.append(f"{relative}: missing published file")
            continue
        content = path.read_bytes()
        digest = record.get("sha256")
        if not isinstance(digest, str) or hashlib.sha256(content).hexdigest() != digest:
            failures.append(f"{relative}: sha256 mismatch against export manifest")
        failures.extend(_inspect_asset(relative, content, parsed))

    failures.extend(_validate_html_documents(parsed, set(site.files)))
    return failures, len(expected), selected


def check(outputs: dict[str, bytes], configs: list[WikiConfig]) -> list[str]:
    failures = []
    parsed: dict[str, Parsed] = {}
    available = dict(outputs)
    root_manifest = ROOT / EXPORT_MANIFEST
    if EXPORT_MANIFEST not in outputs and root_manifest.is_file():
        for relative in json.loads(root_manifest.read_text())["files"]:
            path = bounded(ROOT, relative)
            if path.is_file():
                available.setdefault(relative, path.read_bytes())
    for relative, content in outputs.items():
        path = bounded(ROOT, relative)
        if not path.is_file() or path.read_bytes() != content:
            failures.append(f"{relative}: missing or stale (run make build)")
        failures.extend(_inspect_asset(relative, content, parsed))
    failures.extend(_validate_html_documents(parsed, available))
    for config in configs:
        if config.extension is None:
            continue
        data = load_data(config)
        pages = [p for name, p in parsed.items() if name.startswith(f"{config.operation_id}/wiki/")]
        ids = set().union(*(p.ids for p in pages))
        text = normalize(" ".join(" ".join(p.text) for p in pages))
        for cap in config.extension.capabilities:
            if f"{config.operation_id}/wiki/{cap.lower()}.html" not in parsed:
                failures.append(f"{config.operation_id}: missing capability page {cap}")
        for rows in data.acceptance.values():
            for acceptance, _ in rows:
                if acceptance not in ids:
                    failures.append(f"{config.operation_id}: missing acceptance {acceptance}")
        for record in data.records:
            if record.name in {"goal", "accept", "blocker", "decision", "evidence"} and record.fields.get("id") not in ids:
                failures.append(f"{config.operation_id}: missing state record {record.fields.get('id')}")
            elif record.name == "handoff" and normalize(record.fields.get("action", "")) not in text:
                failures.append(f"{config.operation_id}: missing handoff line {record.line}")
    for config in configs:
        adapter = load_adapter(config.operation_id, required=False)
        owner_check = getattr(adapter, "check_owner_root", None) if adapter is not None else None
        if callable(owner_check):
            failures.extend(owner_check(config.operation_root))
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric-root", type=Path, default=os.environ.get("AGENTFABRIC_ROOT"),
                        help="explicit AgentFabric checkout for approved owner code/spec exports")
    parser.add_argument("--operation", help="build/check only this Operation namespace")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--require-sources", action="store_true",
                        help="fail --check if any selected Operation's owner source_root is absent")
    args = parser.parse_args(argv)
    if not args.check and args.fabric_root is None:
        parser.error("--fabric-root or AGENTFABRIC_ROOT is required for make build")
    try:
        if args.check:
            failures, published_count, selected = check_published(args.operation)
            checked_sources: list[str] = []
            skipped_sources: list[str] = []
            if args.fabric_root is not None:
                fabric_root = args.fabric_root.resolve()
                for op in selected:
                    entry = load_entry(op)
                    op_root = bounded(fabric_root, entry["source_root"])
                    if op_root.is_dir():
                        checked_sources.append(op)
                    else:
                        skipped_sources.append(op)
                        if args.require_sources:
                            failures.append(f"{op}: owner source checkout not found: {op_root}")
                if not failures and checked_sources:
                    if args.operation is None and not skipped_sources:
                        outputs, _, configs = build(fabric_root, None)
                        failures.extend(check(outputs, configs))
                    else:
                        for op in checked_sources:
                            outputs, _, configs = build(fabric_root, op)
                            failures.extend(check(outputs, configs))
            elif args.require_sources:
                failures.append("--require-sources requires --fabric-root or AGENTFABRIC_ROOT")
            if failures:
                print("\n".join(failures), file=sys.stderr)
                return 1
            if checked_sources and not skipped_sources:
                source_note = f"source freshness verified for {', '.join(checked_sources)}"
            elif checked_sources:
                source_note = (
                    f"source freshness verified for {', '.join(checked_sources)}; "
                    f"skipped absent checkouts: {', '.join(skipped_sources)}"
                )
            elif skipped_sources:
                source_note = f"source freshness skipped (absent checkouts: {', '.join(skipped_sources)})"
            else:
                source_note = "source freshness skipped (no --fabric-root)"
            print(
                f"sites-check: {len(selected)} Operations, {published_count} published files; "
                f"manifests, SHA-256, links and local assets checked ({source_note})"
            )
            return 0
        outputs, owners, configs = build(args.fabric_root.resolve(), args.operation)
        manifests = [relative for relative in outputs if relative.endswith(EXPORT_MANIFEST)]
        for relative_manifest in manifests:
            old = bounded(ROOT, relative_manifest)
            if old.exists():
                prior = json.loads(old.read_text())["files"]
                for relative in prior.keys() - outputs.keys():
                    expected_owner = relative_manifest.split("/")[0] if "/" in relative_manifest else "agentfabric"
                    if expected_owner != "agentfabric" and not relative.startswith(expected_owner + "/"):
                        raise BuildError("prior manifest crosses an Operation namespace")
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
