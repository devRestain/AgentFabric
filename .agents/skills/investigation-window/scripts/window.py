#!/usr/bin/env python3
"""Start, wait for and check one investigation window (see ../SKILL.md)."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

GUIDE = Path(__file__).resolve().parent.parent / "references" / "window.md"
ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_ID = 26  # hc names hold 32 characters: inv-<id>-w
MAX_LIVE = 3
MAX_NOTE_BYTES = 200_000
MAX_CONCLUSION_LINES = 10
MAX_WAIT_SECONDS = 2 * 3600
FILE_TOOLS = ("Read", "Write", "Edit")
WEB_TOOLS = ("WebSearch", "WebFetch")
LOCAL_HOSTS = ("127.0.0.1", "[::1]", "*.ts.net", "*.local")  # WebFetch itself refuses names without a dot
KINDS = {
    "research": {"model": "claude-sonnet-5-6", "effort": "high", "tools": FILE_TOOLS + WEB_TOOLS},
    "reason": {"model": "claude-opus-5-6", "effort": "high", "tools": FILE_TOOLS},
}
HEADINGS = ("결론", "결정 후보", "근거", "반론과 불확실성", "출처")
OWNER_HEADING = "소유자 발언"
SKETCH_RE = re.compile(r"sketch-[a-z0-9-]+\.(?:md|html)")
FIRST_TASK = "brief.md를 읽고 조사한 뒤 note.md를 작성하세요."
# A sketch opens in the owner's browser; this policy blocks scripts and every request there.
SKETCH_HEAD = ("<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
               "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
               "style-src 'unsafe-inline'; img-src data:; form-action 'none'\">")


def _hc(*args: str) -> dict:
    done = subprocess.run(["hc", *args], capture_output=True, text=True, check=False, timeout=900)
    try:
        value = json.loads(done.stdout)
    except ValueError:
        value = {}
    if done.returncode or not isinstance(value, dict):
        raise ValueError(f"hc {args[0]} failed: {(done.stderr or done.stdout).strip()[:300]}")
    return value


def _paths(root: Path, window_id: str) -> tuple[Path, Path]:
    if not ID_RE.fullmatch(window_id) or len(window_id) > MAX_ID or window_id.endswith("-w"):
        raise ValueError(f"id must be lowercase words joined by '-', at most {MAX_ID} characters, not ending in -w")
    root = root.resolve()
    return root / window_id, root / f"{window_id}.json"


def settings(kind: str) -> dict:
    """Deny by default; file rules cover only the window's working directory."""
    # Claude Code checks Write calls against Edit rules and ignores Write(path) rules.
    allow = ["Read(./**)", "Edit(./**)", *(tool for tool in KINDS[kind]["tools"] if tool not in FILE_TOOLS)]
    deny = ["Edit(./brief.md)"]
    if "WebFetch" in KINDS[kind]["tools"]:
        deny += [f"WebFetch(domain:{host})" for host in LOCAL_HOSTS]
    return {"permissions": {"defaultMode": "dontAsk", "allow": allow, "deny": deny}, "includeGitInstructions": False}


def command(kind: str) -> list[str]:
    choice = KINDS[kind]
    return ["claude", "--restricted", "--safe-mode", "--strict-mcp-config", "--permission-mode", "dontAsk",
            "--tools", ",".join(choice["tools"]), "--settings", json.dumps(settings(kind)),
            "--append-system-prompt-file", str(GUIDE), "--model", choice["model"], "--effort", choice["effort"],
            "--", FIRST_TASK]


def _save(record_path: Path, record: dict) -> None:
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def start(root: Path, window_id: str, kind: str, brief: Path) -> dict:
    folder, record_path = _paths(root, window_id)
    text = brief.read_bytes()
    if not text.decode("utf-8").strip():
        raise ValueError("the brief is empty")
    folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder.parent / ".lock", "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        live = [row["name"] for row in _hc("ls").get("terminals", [])
                if row.get("state") == "live" and re.fullmatch(r"inv-.*(?<!-w)", row.get("name") or "")]
        if len(live) >= MAX_LIVE:
            raise ValueError(f"{MAX_LIVE} windows are already open: {', '.join(live)}")
        if folder.exists() or record_path.exists():
            raise ValueError(f"window {window_id} already exists; choose a new id")
        folder.mkdir(mode=0o700)
        (folder / "brief.md").write_bytes(text)
        argv = command(kind)
        # Kept beside the folder, where the window cannot write.
        record = {"id": window_id, "kind": kind, "argv": argv, "turn": 0, "address": None, "note_sha256": None,
                  "brief_sha256": hashlib.sha256(text).hexdigest()}
        _save(record_path, record)
        name = f"inv-{window_id}"
        try:
            started = _hc("run", "--bg", "--json", "--name", name, "--cwd", str(folder), "--", *argv)
        except ValueError:
            if all(row.get("name") != name for row in _hc("ls").get("terminals", [])):
                shutil.rmtree(folder)  # nothing started, so the id stays free
                record_path.unlink()
            raise
        if not started.get("address"):
            raise ValueError(f"the launch result is unknown; look for {name} in hc ls before using a new id")
        _save(record_path, record | {"address": started["address"]})
    return {"window": f"inv-{window_id}", "address": started["address"], "folder": str(folder)}


def ask(root: Path, window_id: str, question: Path) -> dict:
    """Send a follow-up and remember the turn, so wait cannot return the earlier note."""
    _, record_path = _paths(root, window_id)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    text = question.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("the question is empty")
    now = _hc("get", f"inv-{window_id}")
    if (now.get("status") or {}).get("state") == "working":
        raise ValueError(f"inv-{window_id} is still working; wait for it first")
    _save(record_path, record | {"turn": now["turn"]})
    _hc("send", f"inv-{window_id}", text)
    return {"window": f"inv-{window_id}", "after_turn": now["turn"]}


def wait(root: Path, window_id: str) -> dict:
    """Return once the window finished the asked turn; fail when it needs a person or ended."""
    _, record_path = _paths(root, window_id)
    asked = json.loads(record_path.read_text(encoding="utf-8"))["turn"]
    name = f"inv-{window_id}"
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        _hc("wait", name, "--timeout", "600")
        now = _hc("get", name)
        state = (now.get("status") or {}).get("state")
        if now.get("state") != "live":
            raise ValueError(f"{name} ended before the note was checked")
        if state in ("blocked", "error"):
            raise ValueError(f"{name} is {state}: see hc read {name}")
        if state in ("done", "idle") and now.get("turn", 0) > asked:
            return check(root, window_id)
        time.sleep(2)  # still starting: hc reports idle before the first turn
    raise ValueError(f"{name} did not finish within {MAX_WAIT_SECONDS // 3600} hours: see hc read {name}")


def _sections(text: str) -> dict[str, str]:
    names: list[str] = []
    bodies: list[list[str]] = []
    fence = ""
    for line in text.splitlines():
        mark = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                fence = ""
        elif mark:
            fence = mark[1]
        elif heading := re.fullmatch(r"## (.+?)\s*", line):
            names.append(heading[1])
            bodies.append([])
            continue
        if bodies:
            bodies[-1].append(line)
    if [name for name in names if name != OWNER_HEADING] != list(HEADINGS) or OWNER_HEADING in names[:-1]:
        raise ValueError("note.md headings must be: " + ", ".join(HEADINGS))
    sections = {name: "\n".join(body).strip() for name, body in zip(names, bodies)}
    if empty := [name for name in HEADINGS if not sections[name]]:
        raise ValueError("note.md has empty sections: " + ", ".join(empty))
    return sections


def _check_sketch(path: Path) -> None:
    if path.suffix != ".html":
        return
    text = path.read_text(encoding="utf-8")
    if not text.startswith(SKETCH_HEAD) or re.search(r"(?i)<meta|<base|https?:|<script", text[len(SKETCH_HEAD):]):
        raise ValueError(f"{path.name} must start with the given head and use no scripts, links or outside resources")


def check(root: Path, window_id: str) -> dict:
    """Check the folder and note, and keep the checked version where the window cannot change it."""
    folder, record_path = _paths(root, window_id)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    for path in folder.iterdir():
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"unexpected entry in the window folder: {path.name}")
        if path.stat().st_size > MAX_NOTE_BYTES:
            raise ValueError(f"{path.name} is larger than {MAX_NOTE_BYTES} bytes")
        if SKETCH_RE.fullmatch(path.name):
            _check_sketch(path)
        elif path.name not in ("brief.md", "note.md"):
            raise ValueError(f"unexpected file in the window folder: {path.name}")
    if hashlib.sha256((folder / "brief.md").read_bytes()).hexdigest() != record["brief_sha256"]:
        raise ValueError("the window changed its brief")
    if not (folder / "note.md").is_file():
        raise ValueError("note.md is missing")
    content = (folder / "note.md").read_bytes()
    sections = _sections(content.decode("utf-8"))
    if len([line for line in sections["결론"].splitlines() if line.strip()]) > MAX_CONCLUSION_LINES:
        raise ValueError(f"the conclusion is longer than {MAX_CONCLUSION_LINES} lines")
    rows = re.findall(r"(?m)^- (S[0-9]+): (.+)$", sections["출처"])
    sources = dict(rows)
    if len(sources) != len(rows):
        raise ValueError("a source ID is used twice")
    cited = set(re.findall(r"\[(S[0-9]+)\]", "\n".join(sections[name] for name in HEADINGS[:-1])))
    if missing := sorted(cited - set(sources)):
        raise ValueError("citations without a source: " + ", ".join(missing))
    if record["kind"] == "research":
        if not cited:
            raise ValueError("a research note must cite its sources")
        if bad := sorted(key for key in cited if not re.search(r"https?://\S+", sources[key])):
            raise ValueError("sources without a URL: " + ", ".join(bad))
    points = re.findall(r"(?m)^- (.*)$", sections["근거"])
    if not points or any(not re.match(r"\[(?:사실|추론|모름)\]", point) for point in points):
        raise ValueError("start every evidence point with [사실], [추론] or [모름]")
    if not re.search(r"(?m)^\|.*\|\s*$", sections["결정 후보"]):
        raise ValueError("the decision candidates must be a table")
    digest = hashlib.sha256(content).hexdigest()
    kept = folder.parent / f"{window_id}.{digest[:12]}.md"
    kept.write_bytes(content)
    sketches = []
    for path in sorted(folder.glob("sketch-*")):
        data = path.read_bytes()
        copy = folder.parent / f"{window_id}.{hashlib.sha256(data).hexdigest()[:12]}.{path.name}"
        copy.write_bytes(data)
        sketches.append(str(copy))
    changed = record.get("note_sha256") != digest
    _save(record_path, record | {"note_sha256": digest})
    return {"note": str(kept), "sha256": digest, "changed": changed, "kind": record["kind"],
            "sources": len(cited), "sketches": sketches,
            "owner_words": OWNER_HEADING in sections,
            "conclusion": sections["결론"], "candidates": sections["결정 후보"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="window.py", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("start", "ask", "wait", "check"):
        sub = commands.add_parser(name)
        sub.add_argument("--root", type=Path, required=True)
        sub.add_argument("--id", required=True)
        if name == "start":
            sub.add_argument("--kind", choices=sorted(KINDS), required=True)
            sub.add_argument("--brief", type=Path, required=True)
        if name == "ask":
            sub.add_argument("--question", type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.action == "start":
            result = start(args.root, args.id, args.kind, args.brief)
        elif args.action == "ask":
            result = ask(args.root, args.id, args.question)
        else:
            result = {"wait": wait, "check": check}[args.action](args.root, args.id)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"investigation-window: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
