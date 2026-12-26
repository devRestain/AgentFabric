"""Gather pinned inputs for the otherwise repository-independent specification graph."""
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterable

from productforge import config, spec_graph, spec_references, specs
from productforge.spec_admission import _ProjectTree, project_spec_files


@dataclass
class GraphInputs:
    files: dict[str, bytes]
    adrs: dict[str, bytes]
    contracts: dict[str, bytes]
    contract_names: set[str]

    def build(self) -> spec_graph.Graph:
        return spec_graph.build(self.files, adrs=self.adrs, contracts=self.contracts)

    def check(self) -> tuple[list[spec_graph.Problem], list[spec_graph.Note]]:
        return spec_graph.check(self.files, adrs=self.adrs, contracts=self.contracts,
                                sliced=bool(specs._sliced_map(self.files)), contract_names=self.contract_names)


def committed(worktree: Path, project: str, commit: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
    tree = _ProjectTree(worktree, project, commit)
    return dict(project_spec_files(tree)), _decision_documents(tree.records("decisions", "ADR"))


def committed_adrs(worktree: Path, project: str, commit: str) -> dict[str, bytes]:
    return _decision_documents(_ProjectTree(worktree, project, commit).records("decisions", "ADR"))


def decisions(project_dir: Path) -> dict[str, bytes]:
    return _decision_documents(specs._record_files(project_dir, "decisions", "ADR"))


def _decision_documents(records: Iterable[tuple[int, str, bytes]]) -> dict[str, bytes]:
    # The graph admits bare Markdown from already-filtered callers; Specs ADR status is front matter.
    return {name: raw for _, name, raw in records if raw.startswith((b"---\n", b"---\r\n"))}


def inputs(files: dict[str, bytes], adrs: dict[str, bytes], project: str,
           pin: spec_references.ContractReferences | None = None, *, root: Path | None = None) -> GraphInputs:
    contracts, names = spec_references.graph_contracts(
        root or config.repo_root(), project, pin, spec_graph.external_pointers(files),
    )
    return GraphInputs(files, adrs, contracts, names)


def feature_view(files: dict[str, bytes], worktree: Path, project: str, base: str, feature: str,
                 own: dict[str, bytes], references=()) -> dict[str, bytes]:
    """Overlay the committed feature and any verified peer trees actually supplied to its nodes."""
    peers: dict[str, dict[str, bytes]] = {}
    commits: dict[str, _ProjectTree] = {}
    for ref in references:
        path = ref["path"].removeprefix("spec/")
        fid = specs.feature_of_spec_path(path) if ref["path"].startswith("spec/") else None
        if fid and fid != feature and ref["commit"] != base:
            commit = ref["commit"]
            if commit not in commits:
                commits[commit] = _ProjectTree(worktree, project, commit)
            tree = commits[commit]
            if tree.files.get(ref["path"], (None, None))[1] != ref["blob"]:
                raise ValueError(f"Reference does not match its pinned Git blob: {ref['path']}")
            peers.setdefault(fid, {})[path] = tree.blob(ref["path"])
    prefixes = tuple(specs.feature_paths_prefix(fid) for fid in [feature, *peers])
    return {**{path: raw for path, raw in files.items() if not path.startswith(prefixes)},
            **{path: raw for peer in peers.values() for path, raw in peer.items()},
            **{specs.feature_paths_prefix(feature) + name: raw for name, raw in own.items()}}


def feature_owner(graph: spec_graph.Graph, finding: spec_graph.Problem | spec_graph.Note) -> str | None:
    node = graph.nodes.get(finding.node)
    if node is not None and node.kind == "page":
        return node.feature or None
    return specs.feature_of_spec_path(finding.path)


def location(finding: spec_graph.Problem | spec_graph.Note) -> str:
    path = finding.path if finding.path.startswith("decisions/") else f"spec/{finding.path}"
    return f"{path}:{finding.line}: {finding.message}"
