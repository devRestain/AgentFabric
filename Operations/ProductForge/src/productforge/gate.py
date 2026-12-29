"""Read-only specification readiness checks (ProductForge SPEC section 6).

Only the documented Markdown and flat question
front matter are accepted. A format that could conceal a requirement or blocking
question fails closed.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat


_ID = r"[1-9][0-9]*"
_REQ = re.compile(rf"# (REQ-({_ID})): (\S.*)")
_AC = re.compile(rf"- (AC-({_ID})-({_ID})): (\S.*)")
_VERIFY = re.compile(r" {2,}- Verify: (.*)")
_FIELDS = {"blocking", "requirement", "raised_by", "status", "answer"}


def _files(directory: Path) -> list[tuple[str, bytes]]:
    """Snapshot ordinary files without following links, in relative path order."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"{directory.name}/: missing directory or symbolic link")
    result = []

    def walk_error(error: OSError) -> None:
        raise error

    for parent, directories, files in os.walk(directory, onerror=walk_error):
        for name in directories + files:
            path = Path(parent) / name
            mode = path.lstat().st_mode
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise ValueError(f"{directory.name}/{path.relative_to(directory)}: "
                                 "expected ordinary file/directory, found link or special file")
        for name in files:
            path = Path(parent) / name
            result.append((path.relative_to(directory).as_posix(), path.read_bytes()))
    return sorted(result)


def _digest(files: list[tuple[str, bytes]]) -> str:
    digest = hashlib.sha256()
    for name, content in files:
        # Length framing prevents path/content boundaries from colliding. Hash
        # raw bytes, including line endings, and paths relative to spec/.
        path = name.encode("utf-8")
        digest.update(len(path).to_bytes(8, "big"))
        digest.update(path)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return "sha256:" + digest.hexdigest()


def spec_digest(project_dir: Path) -> str:
    """Hash all spec/ files by sorted relative path and exact file bytes.

    Missing directories, links and special files raise ValueError; filesystem
    read errors raise OSError. An empty spec/ has the SHA-256 of empty bytes.
    """
    return _digest(_files(project_dir / "spec"))


def _check_specs(files: list[tuple[str, bytes]], failures: list[str], *, allow_empty: bool = False) -> bool:
    """Check requirement grammar, returning whether any REQ or AC lacks coverage."""
    requirements: dict[str, list[str]] = {}
    criteria: dict[str, bool] = {}
    for name, content in files:
        if not name.endswith(".md"):
            continue
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            failures.append(f"spec/{name}: Markdown must be UTF-8")
            continue
        requirement = criterion = None
        fence = None
        for number, line in enumerate(lines, 1):
            location = f"spec/{name}:{number}"
            marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
            if fence is not None:
                if (marker and marker[1][0] == fence[0]
                        and len(marker[1]) >= len(fence) and not marker[2].strip()):
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            match = _REQ.fullmatch(line)
            if match:
                requirement, criterion = match[1], None
                if requirement in requirements:
                    failures.append(f"{location}: duplicate {requirement}")
                else:
                    requirements[requirement] = []
                continue
            match = _AC.fullmatch(line)
            if match:
                criterion = match[1]
                if requirement != f"REQ-{match[2]}":
                    failures.append(f"{location}: {criterion} has no matching parent REQ")
                elif criterion in criteria:
                    failures.append(f"{location}: duplicate {criterion}")
                else:
                    requirements[requirement].append(criterion)
                    criteria[criterion] = False
                continue
            match = _VERIFY.fullmatch(line)
            if match:
                if criterion not in criteria:
                    failures.append(f"{location}: Verify has no matching AC")
                elif criteria[criterion]:
                    failures.append(f"{location}: duplicate Verify for {criterion}")
                elif not match[1].strip().strip("` "):
                    failures.append(f"{location}: empty Verify for {criterion}")
                else:
                    criteria[criterion] = True
                continue
            # Reject near-matches instead of silently skipping malformed records.
            if re.match(r"\s*#{1,6}\s*REQ-", line):
                failures.append(f"{location}: malformed REQ heading; use '# REQ-<n>: <title>'")
                requirement = criterion = None
            elif re.match(r"\s*[-*+]\s*AC-", line):
                failures.append(f"{location}: malformed AC; use '- AC-<n>-<m>: <criterion>'")
                criterion = None
            elif re.match(r"\s*[-*+]\s*Verify\s*:", line):
                failures.append(f"{location}: malformed Verify; indent '- Verify: <method>'")
            elif re.match(r"#\s", line):
                requirement = criterion = None
            elif line and not line[0].isspace():
                criterion = None
        if fence is not None:
            failures.append(f"spec/{name}: unclosed code fence")
    if not requirements and not allow_empty:
        failures.append("spec/: no requirements found")
    ac_gap = False
    for requirement, children in requirements.items():
        if not children:
            ac_gap = True
            failures.append(f"{requirement}: no acceptance criteria")
    for criterion, verified in criteria.items():
        if not verified:
            ac_gap = True
            failures.append(f"{criterion}: missing non-empty Verify")
    return ac_gap


def _text_scalar(value: str) -> str:
    """Read a plain, JSON-quoted or YAML single-quoted one-line string."""
    if value.startswith('"'):
        decoded = json.loads(value)
        if not isinstance(decoded, str):
            raise ValueError("expected a string")
        return decoded
    if value.startswith("'"):
        if not value.endswith("'") or "'" in value[1:-1].replace("''", ""):
            raise ValueError("invalid single-quoted string")
        return value[1:-1].replace("''", "'")
    if (not value or value in {"null", "~", "true", "false"}
            or value[0] in "|>&*!{[" or " #" in value or ": " in value):
        raise ValueError("expected a non-empty plain or quoted string")
    return value


def _check_question(name: str, content: bytes, failures: list[str], *, unrelated: set[str] = frozenset()) -> None:
    location = f"questions/{name}"
    try:
        if not re.fullmatch(rf"Q-{_ID}\.md", name):
            raise ValueError("expected filename Q-<n>.md directly under questions/")
        lines = content.decode("utf-8").splitlines()
        if not lines or lines[0] != "---":
            raise ValueError("missing front matter opening ---")
        try:
            end = lines.index("---", 1)
        except ValueError:
            raise ValueError("missing front matter closing ---") from None
        fields = {}
        for line in lines[1:end]:
            if not line.strip():
                continue
            match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
            if not match:
                raise ValueError("expected flat 'key: value' front matter")
            key, value = match.groups()
            if key not in _FIELDS:
                raise ValueError(f"unknown front matter field {key}")
            if key in fields:
                raise ValueError(f"duplicate front matter field {key}")
            fields[key] = value
        if fields.keys() != _FIELDS:
            raise ValueError("missing front matter fields: " + ", ".join(sorted(_FIELDS - fields.keys())))
        if fields["blocking"] not in {"true", "false"}:
            raise ValueError("blocking must be true or false")
        if fields["status"] not in {"open", "answered"}:
            raise ValueError("status must be open or answered")
        # 'none' marks a question raised before any related requirement exists.
        if not re.fullmatch(rf"REQ-{_ID}|none", _text_scalar(fields["requirement"])):
            raise ValueError("requirement must be REQ-<n> or none")
        if not _text_scalar(fields["raised_by"]).strip():
            raise ValueError("raised_by must be non-empty")
        if fields["status"] == "open":
            if fields["answer"] != "null":
                raise ValueError("open question answer must be null")
        elif not _text_scalar(fields["answer"]).strip():
            raise ValueError("answered question needs a non-empty answer")
        if not any(line.strip() for line in lines[end + 1:]):
            raise ValueError("missing question text")
    except (ValueError, UnicodeDecodeError) as error:
        failures.append(f"{location}: {error}")
        return
    if (fields["blocking"] == "true" and fields["status"] == "open"
            and _text_scalar(fields["requirement"]) not in unrelated):
        failures.append(f"{location}: open blocking question ({fields['requirement']})")


def unrelated_requirements(files: dict[str, bytes], reached: set[str]) -> set[str]:
    """Only a REQ defined by a mapped feature outside the slice can exclude a question."""
    from productforge import spec_layout, specs

    layout = spec_layout.parse(files)
    return {match[1] for feat in layout.features if feat.id not in reached
            for rpath in feat.req_files
            for _, line in specs._markdown(files[rpath].decode().splitlines())[0]
            if (match := _REQ.fullmatch(line))}


def feature_criterion_id(feature: str) -> str:
    return f"feature-{feature}-pass"


def check_v2(project_dir: Path, *, integrated: dict | None, feature_results: dict[str, str],
             open_high_issues: int, outline_approved: bool, include_criteria: bool = False,
             required_feature_passes: list[str] | None = None, reached_features: list[str] | None = None,
             contract_references=None, adrs: dict[str, bytes] | None = None) -> dict:
    """Check readiness prerequisites before the Cycle method runs final review.

    Missing/malformed inputs fail closed. Requirement, structure and digest
    checks share one in-memory spec/ snapshot; digest is "" when unreadable.
    """
    from productforge import spec_graph_inputs, spec_layout, specs

    project_dir = Path(project_dir)
    questions_failures: list[str] = []
    verify_failures: list[str] = []
    feature_failures: dict[str, list[str]] = {}
    project_failures: list[str] = []
    review_failures: list[str] = []
    structure_failures: list[str] = []
    digest = ""
    features: list[str] | None = None
    untouched_features: set[str] = set()
    unrelated: set[str] = set()
    if project_dir.is_symlink():
        message = f"{project_dir.name}: project directory must not be a symbolic link"
        structure_failures.append(message)
        questions_failures.append(message)
        verify_failures.append(message)
    else:
        try:
            files = _files(project_dir / "spec")
        except (OSError, ValueError) as error:
            message = f"spec/: {error}"
            structure_failures.append(message)
            verify_failures.append(message)
        else:
            digest = _digest(files)
            structure_failures.extend(specs._outline_failures(files))
            try:
                graph = spec_graph_inputs.inputs(dict(files), spec_graph_inputs.decisions(project_dir) if adrs is None else adrs,
                                                 project_dir.name, contract_references)
                problems, _ = graph.check()
                if contract_references and not spec_layout.is_sliced(graph.files) and spec_layout.EXTERNAL_PATH not in graph.files:
                    structure_failures.append(f"spec/{spec_layout.EXTERNAL_PATH}: missing for the admitted external contracts")
                structure_failures.extend(map(spec_graph_inputs.location, problems))
            except (OSError, ValueError) as error:
                structure_failures.append(str(error))
            try:
                contents = dict(files)
                layout = spec_layout.parse(contents)
                features = [feat.id for feat in layout.features]
                untouched_features = layout.untouched_target_features()
                for feat in layout.features:
                    if feat.id not in untouched_features and not feat.req_files:
                        structure_failures.append(f"spec/{feat.document}: needs at least one REQ file before readiness")
                if reached_features is not None:
                    # Pass membership alone cannot classify verify-only preservation questions.
                    if (not isinstance(reached_features, list) or not isinstance(required_feature_passes, list)
                            or any(not isinstance(fid, str) for fid in reached_features + required_feature_passes)
                            or len(set(reached_features)) != len(reached_features)
                            or not set(required_feature_passes) <= set(reached_features)):
                        project_failures.append("invalid admitted question reach")
                    elif not structure_failures:
                        unrelated = unrelated_requirements(contents, set(reached_features))
            except (KeyError, ValueError):
                pass  # already reported by the structure checks
            _check_specs(files, verify_failures,
                         allow_empty=bool(untouched_features) and untouched_features == set(features or ()))
        questions = project_dir / "questions"
        if questions.exists() or questions.is_symlink():
            try:
                for name, content in _files(questions):
                    _check_question(name, content, questions_failures, unrelated=unrelated)
            except (OSError, ValueError) as error:
                questions_failures.append(f"questions/: {error}")
    if features is None:
        project_failures.append("feature results cannot be matched without a valid Outline feature table")
    elif not isinstance(feature_results, dict):
        project_failures.append("feature results are missing or invalid")
    elif required_feature_passes is not None and (
         not isinstance(required_feature_passes, list)
         or any(not isinstance(fid, str) or fid not in features or fid in untouched_features
                for fid in required_feature_passes)
         or len(set(required_feature_passes)) != len(required_feature_passes)):
        project_failures.append("required_feature_passes must name distinct mapped features with real criteria")
    else:
        required = features if required_feature_passes is None else required_feature_passes
        for feature in required:
            verdict = "untouched target" if feature in untouched_features else feature_results.get(feature, "no result")
            feature_failures[feature_criterion_id(feature)] = [] if verdict == "pass" else [
                f"feature {feature}: not passed ({verdict})",
            ]
    if type(open_high_issues) is not int or open_high_issues < 0:
        project_failures.append("open_high_issues must be a non-negative integer")
    elif open_high_issues:
        project_failures.append(f"{open_high_issues} open high-severity issue(s)")
    if not isinstance(integrated, dict):
        review_failures.append("integrated review is missing or invalid")
    else:
        if integrated.get("verdict") != "pass":
            review_failures.append("integrated review verdict must be pass")
        if not digest or integrated.get("digest") != digest:
            review_failures.append("integrated review digest does not match current spec digest")
    approval_failures = [] if outline_approved is True else ["the current Outline is not the approved one"]
    failures = list(dict.fromkeys([
        *verify_failures, *structure_failures, *questions_failures,
        *(message for messages in feature_failures.values() for message in messages),
        *project_failures, *review_failures, *approval_failures,
    ]))
    result = {"ready": not failures, "failures": failures, "digest": digest}
    if include_criteria:
        result["criterion_failures"] = {
            "gate-no-blocking-question": questions_failures,
            "gate-verify-acs": verify_failures,
            "gate-integrated-review": review_failures,
            "gate-structure": structure_failures + approval_failures + project_failures,
            **feature_failures,
        }
    return result
