"""Gather pinned inputs for the otherwise repository-independent specification graph."""
from dataclasses import dataclass
from pathlib import Path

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

    def check(self):
        return spec_graph.check(self.files, adrs=self.adrs, contracts=self.contracts,
                                sliced=bool(specs._sliced_map(self.files)), contract_names=self.contract_names)


def committed(worktree: Path, project: str, commit: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
    tree = _ProjectTree(worktree, project, commit)
    return dict(project_spec_files(tree)), {name: raw for _, name, raw in tree.records("decisions", "ADR")}


def decisions(project_dir: Path) -> dict[str, bytes]:
    return {name: raw for _, name, raw in specs._record_files(project_dir, "decisions", "ADR")}


def inputs(files: dict[str, bytes], adrs: dict[str, bytes], project: str, pin=None, *, root: Path | None = None) -> GraphInputs:
    contracts, names = spec_references.graph_contracts(
        root or config.repo_root(), project, pin, spec_graph.external_pointers(files),
    )
    return GraphInputs(files, adrs, contracts, names)


def feature_view(files: dict[str, bytes], worktree: Path, project: str, base: str, feature: str,
                 own: dict[str, bytes], references=()) -> dict[str, bytes]:
    """Overlay the committed feature and any verified peer trees actually supplied to its nodes."""
    peers: dict[str, dict[str, bytes]] = {}
    for ref in references:
        path = ref["path"].removeprefix("spec/")
        fid = specs.feature_of_spec_path(path) if ref["path"].startswith("spec/") else None
        if fid and fid != feature and ref["commit"] != base:
            tree = _ProjectTree(worktree, project, ref["commit"])
            if tree.files.get(ref["path"], (None, None))[1] != ref["blob"]:
                raise ValueError(f"Reference does not match its pinned Git blob: {ref['path']}")
            peers.setdefault(fid, {})[path] = tree.blob(ref["path"])
    prefixes = tuple(specs.feature_paths_prefix(fid) for fid in [feature, *peers])
    return {**{path: raw for path, raw in files.items() if not path.startswith(prefixes)},
            **{path: raw for peer in peers.values() for path, raw in peer.items()},
            **{specs.feature_paths_prefix(feature) + name: raw for name, raw in own.items()}}


def location(finding: spec_graph.Problem | spec_graph.Note) -> str:
    path = finding.path if finding.path.startswith("decisions/") else f"spec/{finding.path}"
    return f"{path}:{finding.line}: {finding.message}"
