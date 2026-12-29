"""Gather pinned inputs for the otherwise repository-independent specification graph."""
from dataclasses import dataclass
from pathlib import Path

from productforge import config, records, spec_graph, spec_layout, spec_references
from productforge.spec_admission import _ProjectTree, project_spec_files


@dataclass
class GraphInputs:
    files: dict[str, bytes]
    story_files: dict[str, bytes]
    contracts: dict[str, bytes]
    contract_names: set[str]

    def build(self) -> spec_graph.Graph:
        return spec_graph.build(self.files, story_files=self.story_files, contracts=self.contracts)

    def check(self) -> tuple[list[spec_graph.Problem], list[spec_graph.Note]]:
        return spec_graph.check(self.files, story_files=self.story_files, contracts=self.contracts,
                                sliced=spec_layout.is_sliced(self.files), contract_names=self.contract_names)


def committed(worktree: Path, project: str, commit: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
    tree = _ProjectTree(worktree, project, commit)
    return dict(project_spec_files(tree)), records.tree_files(tree)


def committed_stories(worktree: Path, project: str, commit: str) -> dict[str, bytes]:
    return records.tree_files(_ProjectTree(worktree, project, commit))


def stories(project_dir: Path) -> dict[str, bytes]:
    return records.directory_files(project_dir)


def inputs(files: dict[str, bytes], story_files: dict[str, bytes], project: str,
           pin: spec_references.ContractReferences | None = None, *, root: Path | None = None) -> GraphInputs:
    contracts, names = spec_references.graph_contracts(
        root or config.repo_root(), project, pin, spec_graph.external_pointers(files),
    )
    return GraphInputs(files, story_files, contracts, names)


def feature_view(files: dict[str, bytes], worktree: Path, project: str, base: str, feature: str,
                 own: dict[str, bytes], references=()) -> dict[str, bytes]:
    """Overlay the committed feature and any verified peer trees actually supplied to its nodes."""
    layout = spec_layout.parse(files)
    peers: dict[str, dict[str, bytes]] = {}
    commits: dict[str, _ProjectTree] = {}
    for ref in references:
        path = ref["path"].removeprefix("spec/")
        fid = layout.feature_of_path(path) if ref["path"].startswith("spec/") else None
        if fid and fid != feature and ref["commit"] != base:
            commit = ref["commit"]
            if commit not in commits:
                commits[commit] = _ProjectTree(worktree, project, commit)
            tree = commits[commit]
            if tree.files.get(ref["path"], (None, None))[1] != ref["blob"]:
                raise ValueError(f"Reference does not match its pinned Git blob: {ref['path']}")
            peers.setdefault(fid, {})[path] = tree.blob(ref["path"])
    prefixes = tuple(layout.feature_prefix(fid) for fid in [feature, *peers])
    own_prefix = layout.feature_prefix(feature)
    return {**{path: raw for path, raw in files.items() if not path.startswith(prefixes)},
            **{path: raw for peer in peers.values() for path, raw in peer.items()},
            **{own_prefix + name: raw for name, raw in own.items()}}


def feature_owner(graph: spec_graph.Graph, finding: spec_graph.Problem | spec_graph.Note) -> str | None:
    node = graph.nodes.get(finding.node)
    if node is not None and node.feature:
        return node.feature
    if graph.layout is not None:
        return graph.layout.feature_of_path(finding.path)
    return None


def location(finding: spec_graph.Problem | spec_graph.Note) -> str:
    path = finding.path if finding.path.startswith(f"{records.DIRECTORY}/") else f"spec/{finding.path}"
    return f"{path}:{finding.line}: {finding.message}"
