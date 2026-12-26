#!/usr/bin/env python3
"""Start, wait for, check, resume and close one investigation window (see ../SKILL.md)."""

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
import uuid
from contextlib import contextmanager
from pathlib import Path

GUIDE = Path(__file__).resolve().parent.parent / "references" / "window.md"
ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_ID = 26  # hc names hold 32 characters: inv-<id>-w
MAX_LIVE = 3
MAX_NOTE_BYTES = 200_000
MAX_CONCLUSION_LINES = 10
MAX_CONTEXT_FILES = 9
MAX_CONTEXT_BYTES = 48_000
MAX_WAIT_SECONDS = 2 * 3600
FILE_TOOLS = ("Read", "Write", "Edit")
WEB_TOOLS = ("WebSearch", "WebFetch")
LOCAL_HOSTS = ("127.0.0.1", "[::1]", "*.ts.net", "*.local")  # WebFetch itself refuses names without a dot
KINDS = {
    "research": {"model": "claude-sonnet-5-6", "effort": "high", "tools": FILE_TOOLS + WEB_TOOLS},
    "reason": {"model": "claude-opus-5-6", "effort": "high", "tools": FILE_TOOLS},
}
CONTEXT_ROWS = ("환경", "구현", "결정", "계약", "소유자")
# A reminder, not a boundary: every research query can leave the machine.
PRIVATE_RE = re.compile(r"/home/|/Users/|[\w-]+\.ts\.net|[\w.+-]+@[\w-]+\.\w|(?i:fd7a:115c:a1e0:)|"
                        r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
                        r"(?:\.\d{1,3}){2}\b")
HEADINGS = ("결론", "결정 후보", "전제와 빠진 정보", "근거", "반론과 불확실성", "출처")
OWNER_HEADING = "소유자 발언"
SKETCH_RE = re.compile(r"sketch-[a-z0-9-]+\.(?:md|html)")
FOLLOW_UP = "메인 세션의 후속 질문입니다. 소유자의 말이 아닙니다.\n\n"
FIRST_TASK = "brief.md와 context/INDEX.md를 읽고 조사한 뒤 note.md를 작성하세요."
# A sketch opens in the owner's browser; this policy blocks scripts and every request there.
SKETCH_HEAD = ("<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
               "<meta name=\"viewport\" content=\"width=device-width\">"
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
    deny = ["Edit(./brief.md)", "Edit(./context/**)"]
    if "WebFetch" in KINDS[kind]["tools"]:
        deny += [f"WebFetch(domain:{host})" for host in LOCAL_HOSTS]
    return {"permissions": {"defaultMode": "dontAsk", "allow": allow, "deny": deny}, "includeGitInstructions": False}


def command(kind: str, session: str) -> list[str]:
    """The launch without its prompt; a resumed window reuses it with --resume."""
    choice = KINDS[kind]
    return ["claude", "--restricted", "--safe-mode", "--strict-mcp-config", "--permission-mode", "dontAsk",
            "--tools", ",".join(choice["tools"]), "--settings", json.dumps(settings(kind)),
            "--append-system-prompt-file", str(GUIDE), "--model", choice["model"], "--effort", choice["effort"],
            "--session-id", session]


def _context(source: Path) -> dict[str, bytes]:
    """Read the context folder; INDEX.md must account for every checklist row and file."""
    files = {}
    paths = sorted(source.iterdir())
    if len(paths) > MAX_CONTEXT_FILES or sum(path.lstat().st_size for path in paths) > MAX_CONTEXT_BYTES:
        raise ValueError(f"context is limited to {MAX_CONTEXT_FILES} files and {MAX_CONTEXT_BYTES} bytes")
    for path in paths:
        if not stat.S_ISREG(path.lstat().st_mode) or path.suffix != ".md":
            raise ValueError(f"context holds only .md files: {path.name}")
        files[path.name] = path.read_bytes()
    if "INDEX.md" not in files:
        raise ValueError("context/INDEX.md is missing")
    index = files["INDEX.md"].decode("utf-8")
    rows = {cells[0]: cells[1:] for line in index.splitlines()
            if line.startswith("|") and len(cells := [cell.strip() for cell in line.strip().strip("|").split("|")]) == 4 and cells[0] != "점검" and cells[0].strip("-: ")}
    if missing := [name for name in CONTEXT_ROWS if not all(rows.get(name, [""]))]:
        raise ValueError("context/INDEX.md needs a filled row for: " + ", ".join(missing))
    named = {name.strip(" `") for row in rows.values() if not row[0].startswith("없음:") for name in row[0].split(",")}
    if wrong := sorted(named ^ (set(files) - {"INDEX.md"})):
        raise ValueError("context/INDEX.md rows and files differ: " + ", ".join(wrong))
    if "## 확인하지 못한 것" not in index:
        raise ValueError("context/INDEX.md needs the section ## 확인하지 못한 것")
    return files


def _digest(files: dict[str, bytes]) -> str:
    return hashlib.sha256(b"".join(name.encode() + b"\0" + hashlib.sha256(data).digest()
                                   for name, data in sorted(files.items()))).hexdigest()


def _refuse_private(kind: str, *texts: bytes) -> None:
    if kind == "research" and (found := PRIVATE_RE.search("\n".join(text.decode("utf-8") for text in texts))):
        raise ValueError(f"describe this instead of naming it, because research can leave the machine: {found[0]}")


def _live() -> dict[str, str]:
    """Addresses of open windows of every root, with their names."""
    return {row["address"]: row["name"] for row in _hc("ls").get("terminals", [])
            if row.get("state") == "live" and (row.get("name") or "").startswith("inv-")}


def _room() -> list[str]:
    names = sorted(_live().values())
    if len(names) >= MAX_LIVE:
        raise ValueError(f"{MAX_LIVE} windows are already open: {', '.join(names)}")
    return names


@contextmanager
def _locked(root: Path):
    with open(root.resolve() / ".lock", "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(record_path: Path) -> dict:
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if "context_sha256" not in record:
        raise ValueError("this window has no context folder; start a new one and put its kept note in the context")
    return record


def _save(record_path: Path, record: dict) -> None:
    part = record_path.with_suffix(".part")
    part.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(part, record_path)  # a waiting reader never sees half a record


def _launch(window_id: str, folder: Path, argv: list[str]) -> str:
    name = f"inv-{window_id}"
    started = _hc("run", "--bg", "--no-notify", "--json", "--name", name, "--cwd", str(folder), "--", *argv)
    if not started.get("address"):
        raise ValueError(f"hc did not report the address of {name}")
    return started["address"]


def start(root: Path, window_id: str, kind: str, brief: Path, context: Path) -> dict:
    folder, record_path = _paths(root, window_id)
    text = brief.read_bytes()
    if not text.decode("utf-8").strip():
        raise ValueError("the brief is empty")
    files = _context(context)
    _refuse_private(kind, text, *files.values())
    folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _locked(root):
        if folder.exists() or record_path.exists():
            raise ValueError(f"window {window_id} already exists; choose a new id")
        others = _room()
        record = {"id": window_id, "kind": kind, "argv": command(kind, str(uuid.uuid4())), "turn": 0, "address": None,
                  "keep": False, "note_sha256": None, "brief_sha256": hashlib.sha256(text).hexdigest(),
                  "context_sha256": _digest(files)}
        try:
            folder.mkdir(mode=0o700)
            (folder / "context").mkdir(mode=0o700)
            (folder / "brief.md").write_bytes(text)
            for name, data in files.items():
                (folder / "context" / name).write_bytes(data)
            # Kept beside the folder, where the window cannot write.
            _save(record_path, record)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        try:
            record["address"] = _launch(window_id, folder, [*record["argv"], "--", FIRST_TASK])
        except (ValueError, subprocess.TimeoutExpired):
            started = [row for row in _hc("ls", "--all")["terminals"]
                       if row.get("name") == f"inv-{window_id}" and row.get("cwd") == str(folder)]
            if not started:  # hc answers and shows nothing, so the id stays free
                shutil.rmtree(folder)
                record_path.unlink()
                raise
            record["address"] = started[0]["address"]
        _save(record_path, record)
    return {"window": f"inv-{window_id}", "address": record["address"], "folder": str(folder), "also_open": others}


def _resume(folder: Path, record: dict, *prompt: str) -> None:
    """Relaunch a closed window with its own session and the same limits."""
    _room()
    _forget(record)
    argv = ["--resume" if part == "--session-id" else part for part in record["argv"]]
    record.update(address=_launch(record["id"], folder, [*argv, *prompt]), turn=0)


def _forget(record: dict) -> None:
    """Remove this window's finished terminal, which still holds the name."""
    if any(row.get("address") == record["address"] and row.get("state") != "live"
           for row in _hc("ls", "--all").get("terminals", [])):
        _hc("rm", record["address"], "--json")


def ask(root: Path, window_id: str, question: Path) -> dict:
    """Send a follow-up and remember the turn, so wait cannot return the earlier note."""
    folder, record_path = _paths(root, window_id)
    text = question.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("the question is empty")
    with _locked(root):
        record = _load(record_path)
        _refuse_private(record["kind"], text.encode())
        if record["address"] not in _live():
            _resume(folder, record, "--", FOLLOW_UP + text)
        else:
            now = _hc("get", record["address"])
            if (now.get("status") or {}).get("state") == "working":
                raise ValueError(f"inv-{window_id} is still working; wait for it first")
            record["turn"] = now["turn"]
            _hc("send", record["address"], FOLLOW_UP + text)
        _save(record_path, record)
    return {"window": f"inv-{window_id}", "address": record["address"]}


def reopen(root: Path, window_id: str) -> dict:
    """Bring a window back for the owner; wait leaves it open until close."""
    folder, record_path = _paths(root, window_id)
    with _locked(root):
        record = _load(record_path)
        if record["address"] not in _live():
            _resume(folder, record)
        _save(record_path, record | {"keep": True})
    return {"window": f"inv-{window_id}", "address": record["address"]}


def _end(record_path: Path, record: dict) -> None:
    if not record["address"]:
        raise ValueError(f"the launch of inv-{record['id']} was never confirmed; look for it in hc ls --all")
    if record["address"] in _live():
        _hc("kill", record["address"], "--json")
        for _ in range(20):
            if record["address"] not in _live():
                break
            time.sleep(0.5)
        else:
            raise ValueError(f"inv-{record['id']} is still running at {record['address']}")
    _forget(record)
    _save(record_path, record | {"keep": False})


def close(root: Path, window_id: str) -> dict:
    """End the window; its folder, checked notes and session stay."""
    _, record_path = _paths(root, window_id)
    with _locked(root):
        _end(record_path, json.loads(record_path.read_text(encoding="utf-8")))
    return {"closed": f"inv-{window_id}"}


def wait(root: Path, window_id: str) -> dict:
    """Check the note once the asked turn is finished, then close the window unless the owner is using it."""
    _, record_path = _paths(root, window_id)
    name = f"inv-{window_id}"
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        address = _load(record_path)["address"]
        _hc("wait", address, "--timeout", "600")
        now = _hc("get", address)
        state = (now.get("status") or {}).get("state")
        if now.get("state") != "live":
            raise ValueError(f"{name} ended before the note was checked")
        if state in ("blocked", "error"):
            raise ValueError(f"{name} is {state}: see hc read {address}")
        with _locked(root):  # a follow-up sent meanwhile moved the turn or the address
            record = _load(record_path)
            if state in ("done", "idle") and record["address"] == address and now.get("turn", 0) > record["turn"]:
                result = _check(root, window_id)
                if not record["keep"]:
                    _end(record_path, _load(record_path))
                return result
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
    with _locked(root):
        return _check(root, window_id)


def _check(root: Path, window_id: str) -> dict:
    folder, record_path = _paths(root, window_id)
    record = _load(record_path)
    for path in folder.iterdir():
        if path.name == "context" and not path.is_symlink():
            continue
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
    if _digest(_context(folder / "context")) != record["context_sha256"]:
        raise ValueError("the window changed its context")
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
    premises = re.findall(r"(?m)^- (.*)$", sections["전제와 빠진 정보"])
    if not premises or any(not re.match(r"\[(?:확인|가정|모름|모순)\]", point) for point in premises):
        raise ValueError("start every premise with [확인], [가정], [모름] or [모순]")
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
            "conclusion": sections["결론"], "candidates": sections["결정 후보"],
            "premises": [point for point in premises if not point.startswith("[확인]")]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="window.py", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("start", "ask", "wait", "check", "reopen", "close"):
        sub = commands.add_parser(name)
        sub.add_argument("--root", type=Path, required=True)
        sub.add_argument("--id", required=True)
        if name == "start":
            sub.add_argument("--kind", choices=sorted(KINDS), required=True)
            sub.add_argument("--brief", type=Path, required=True)
            sub.add_argument("--context", type=Path, required=True)
        if name == "ask":
            sub.add_argument("--question", type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.action == "start":
            result = start(args.root, args.id, args.kind, args.brief, args.context)
        elif args.action == "ask":
            result = ask(args.root, args.id, args.question)
        else:
            result = {"wait": wait, "check": check, "reopen": reopen, "close": close}[args.action](args.root, args.id)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"investigation-window: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
