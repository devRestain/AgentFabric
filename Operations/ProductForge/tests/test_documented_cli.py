"""Documented `python -m productforge.<module> <command> --flag` calls must match the real parsers."""

from __future__ import annotations

import asyncio
from importlib import import_module
import inspect
from pathlib import Path
import re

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


def _help(module: str, command: str, capsys) -> tuple[int, str]:
    """Help of `command`, or of its first word when the second is an argument rather than a subcommand."""
    words = command.split()
    while True:
        code = 0
        try:
            called = import_module(f"productforge.{module}").main([*words, "--help"])
            if inspect.iscoroutine(called):
                asyncio.run(called)
        except SystemExit as exc:
            code = exc.code or 0
        output = capsys.readouterr().out
        if code == 0 or len(words) == 1:
            return code, output
        words = words[:1]


def test_documented_commands_and_flags_exist(capsys) -> None:
    calls = documented_calls()
    assert ("admission", "show") in calls
    problems = []
    for (module, command), flags in sorted(calls.items()):
        code, output = _help(module, command, capsys)
        if code != 0:
            problems.append(f"productforge.{module} {command}: no such command")
            continue
        problems += [f"productforge.{module} {command} {flag}: no such option"
                     for flag in sorted(flags) if not re.search(rf"(?<![\w-]){flag}(?![\w-])", output)]
    assert not problems, "\n".join(problems)
