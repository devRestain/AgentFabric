"""Documented `python -m productforge.<module> <command> --flag` calls must match the real parsers."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "SPEC.md", *sorted((ROOT / ".agents/skills").glob("*/SKILL.md")),
        *sorted((ROOT / "worker-skills").glob("*/SKILL.md")), *sorted((ROOT / "director/blacksmith").glob("*.md"))]
# A call inside backticks or a code line: module, command, then the rest of that line.
CALL = re.compile(r"productforge\.([a-z_]+)[ \t]+([a-z][a-z-]*(?:[ \t]+[a-z][a-z-]*)?)([^\n`]*)")


def documented_calls() -> dict[tuple[str, str], set[str]]:
    calls: dict[tuple[str, str], set[str]] = {}
    for doc in DOCS:
        text = doc.read_text(encoding="utf-8").replace("\\\n", " ")
        for module, command, rest in CALL.findall(text):
            if (ROOT / "src/productforge" / f"{module}.py").is_file():
                calls.setdefault((module, command), set()).update(re.findall(r"(?<![\w-])--[a-z][a-z-]*", rest))
    return calls


def _help(module: str, command: str) -> subprocess.CompletedProcess[str]:
    """Help of `command`, or of its first word when the second is an argument rather than a subcommand."""
    words = command.split()
    while True:
        result = subprocess.run([sys.executable, "-m", f"productforge.{module}", *words, "--help"],
                                capture_output=True, text=True, timeout=120, cwd=ROOT)
        if result.returncode == 0 or len(words) == 1:
            return result
        words = words[:1]


def test_documented_commands_and_flags_exist() -> None:
    calls = documented_calls()
    assert ("admission", "show") in calls
    problems = []
    for (module, command), flags in sorted(calls.items()):
        result = _help(module, command)
        if result.returncode != 0:
            problems.append(f"productforge.{module} {command}: no such command")
            continue
        problems += [f"productforge.{module} {command} {flag}: no such option"
                     for flag in sorted(flags) if not re.search(rf"(?<![\w-]){flag}(?![\w-])", result.stdout)]
    assert not problems, "\n".join(problems)
