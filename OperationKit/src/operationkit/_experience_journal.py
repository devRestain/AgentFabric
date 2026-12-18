"""Private, caller-owned Experience sender journal (adapted from ProductForge #84)."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

from . import _mailbox_cli as cli
from . import mailbox as m
from .canonical import canonical, sha256

MAX_UNRESOLVED = 512
_DB = "sender.sqlite3"
_UTC = timedelta(0)
_OID = r"[0-9a-f]{40}"
_HEX = r"[0-9a-f]{64}"
_DIGEST = "sha256:" + _HEX
_VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
_REASON = r"[a-zA-Z][a-zA-Z0-9_]{0,47}"
_UNRESOLVED = ("ready", "active", "published", "held_uncertain")
_STATES = (*_UNRESOLVED, "held_unsent", "admitted", "rejected")
_SKEW = "mailbox publication clock is ahead of the allowed skew"
_HUB = "lemnosisland"
MAX_INBOX = 512
_STATUS = "json_extract(CAST(body AS TEXT),'$.status')"
_OCCURRED = "json_extract(CAST(body AS TEXT),'$.occurred_at')"


class CorruptJournal(ValueError):
    """A journal value failed integrity or strict decoding; never repair it here."""


class _MissingObject(ValueError):
    pass


def _match(value: Any, pattern: str) -> str:
    if type(value) is not str or not re.fullmatch(pattern, value):
        raise CorruptJournal("invalid journal field")
    return value


def _keys(value: Any, *keys: str) -> dict:
    if type(value) is not dict or value.keys() != set(keys):
        raise CorruptJournal("unexpected journal fields")
    return value


def _list(value: Any) -> list:
    if type(value) is not list:
        raise CorruptJournal("invalid journal list")
    return value


def _json(raw: bytes) -> Any:
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=lambda _: float("nan"))
        # Exact encoding rejects duplicates, trailing data and alternate spellings.
        if json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8") == raw:
            return value
    except (ValueError, RecursionError):
        pass
    raise CorruptJournal("invalid canonical journal JSON")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _bytes(value: Any) -> bytes:
    try:
        if type(value) is str:
            raw = base64.b64decode(value, validate=True)
            if _b64(raw) == value:
                return raw
    except ValueError:
        pass
    raise CorruptJournal("invalid journal bytes")


def _time(value: datetime) -> str:
    if value.utcoffset() != _UTC:
        raise ValueError("Experience clock requires aware UTC")
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _date_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if _time(parsed) == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise CorruptJournal("invalid journal time")


def _safe_path(value: Any) -> str:
    path = _match(value, r"(?=.{1,512}$)[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
    if {".", "..", ".git"}.intersection(path.lower().split("/")):
        raise CorruptJournal("invalid journal path")
    return path


def _repo(value: Any) -> str:
    if type(value) is not str or not value or any(c in value for c in "\0\r\n"):
        raise CorruptJournal("invalid repo pin")
    return value


def _origin(value: Any) -> m.Origin:
    fields = _keys(value, "repo_id", "operation_id", "principal", "instance")
    if any(type(v) is not str for v in fields.values()):
        raise CorruptJournal("invalid origin fields")
    try:
        return m.Origin(**fields)
    except ValueError:
        raise CorruptJournal("invalid origin pins") from None


def _occupied(value: Any) -> m.Occupied:
    row = _keys(value, "commit", "blob", "mode", "origin", "quarantined")
    mode = _match(row["mode"], r"[0-7]{6}")
    if type(row["quarantined"]) is not bool or (not row["quarantined"] and mode != "100644"):
        raise CorruptJournal("invalid occupancy mode or quarantine")
    return m.Occupied(_match(row["commit"], _OID), _match(row["blob"], _OID), mode,
                      _origin(row["origin"]), row["quarantined"])


def encode_checkpoint(value: m.Checkpoint) -> bytes:
    """Freeze the original path index, including occupied and skipped quarantine slots."""
    return canonical({"repo_id": value.repo_id, "genesis": value.genesis, "commit": value.commit,
                      "ref": value.ref, "occupied": {path: asdict(entry) for path, entry in value.occupied.items()},
                      "skipped": sorted(value.skipped)})


def decode_checkpoint(raw: bytes) -> m.Checkpoint:
    row = _keys(_json(raw), "repo_id", "genesis", "commit", "ref", "occupied", "skipped")
    repo = _repo(row["repo_id"])
    genesis, commit = _match(row["genesis"], _OID), _match(row["commit"], _OID)
    skipped = [_match(oid, _OID) for oid in _list(row["skipped"])]
    if type(row["occupied"]) is not dict or skipped != sorted(set(skipped)) or genesis in skipped:
        raise CorruptJournal("invalid occupancy index")
    occupied = {_safe_path(path): _occupied(entry) for path, entry in row["occupied"].items()}
    if any(e.origin.repo_id != repo or e.quarantined != (e.commit in skipped) for e in occupied.values()):
        raise CorruptJournal("occupancy pins disagree")
    return m.Checkpoint(repo, genesis, commit, occupied, frozenset(skipped), row["ref"])


def encode_prepared(value: m.Prepared) -> bytes:
    """Freeze the exact signed commit intent without applying current writer codecs."""
    return canonical({"origin": asdict(value.origin), "base": value.base, "commit": value.commit,
                      "files": [{"path": path, "raw": _b64(raw), "digest": sha256(raw)}
                                for path, raw in value.files]})


def decode_prepared(raw: bytes) -> m.Prepared:
    row = _keys(_json(raw), "origin", "base", "commit", "files")
    files = {}
    for file in _list(row["files"]):
        file = _keys(file, "path", "raw", "digest")
        path, body = _safe_path(file["path"]), _bytes(file["raw"])
        if sha256(body) != file["digest"] or path in files:
            raise CorruptJournal("prepared file pins disagree")
        frame = _keys(_json(body), "envelope", "payload")
        if type(frame["envelope"]) is not dict or type(frame["payload"]) is not dict:
            raise CorruptJournal("invalid prepared frame")
        payload = canonical(frame["payload"])
        if (frame["envelope"].get("payload_digest") != "sha256:" + sha256(payload)
                or type(frame["envelope"].get("payload_size_bytes")) is not int
                or frame["envelope"]["payload_size_bytes"] != len(payload)):
            raise CorruptJournal("prepared payload pins disagree")
        files[path] = body
    base, commit = _match(row["base"], _OID), _match(row["commit"], _OID)
    if not files or base == commit:
        raise CorruptJournal("invalid prepared commit")
    return m.Prepared(_origin(row["origin"]), base, commit, tuple(files.items()))


def _reason(code: Any, fallback: str) -> str:
    return code if type(code) is str and re.fullmatch(_REASON, code) else fallback


def _kit_code(exc: m.MailboxError, *, age: bool = False) -> str:
    if exc.code == "UNSUPPORTED_CONTRACT":
        return "unsupported_codec"
    if age and (exc.code == "EXPIRED" or (exc.code == "INVALID_PAYLOAD" and str(exc) == _SKEW)):
        return "expired"
    return _reason(exc.code, "INVALID_PAYLOAD")


@dataclass(frozen=True, slots=True)
class _Intent:
    id: str
    policy: dict
    paths: dict[str, str]  # publication path -> private proof key
    lineage: tuple[tuple[m.Checkpoint, m.Prepared], ...]

    @property
    def prepared(self) -> m.Prepared:
        return self.lineage[-1][1]

    def encode(self) -> dict:
        return {"policy": self.policy, "paths": self.paths,
                "lineage": [{"base": _json(encode_checkpoint(base)), "prepared": _json(encode_prepared(prepared))}
                            for base, prepared in self.lineage]}

    @classmethod
    def decode(cls, key: str, value: Any) -> _Intent:
        row = _keys(value, "policy", "paths", "lineage")
        _policy(row["policy"])
        paths = row["paths"]
        if type(paths) is not dict:
            raise CorruptJournal("invalid intent path index")
        for path, key_pin in paths.items():
            _safe_path(path)
            _match(key_pin, _HEX)
        lineage = []
        seen = set()
        for node in _list(row["lineage"]):
            node = _keys(node, "base", "prepared")
            base = decode_checkpoint(canonical(node["base"]))
            prepared = decode_prepared(canonical(node["prepared"]))
            if (base.commit != prepared.base or base.repo_id != prepared.origin.repo_id
                    or paths.keys() != dict(prepared.files).keys() or prepared.commit in seen
                    or paths.keys() & base.occupied.keys()
                    or (lineage and ((base.genesis, base.ref) != (lineage[0][0].genesis, lineage[0][0].ref)
                                    or (prepared.origin, prepared.files) != (lineage[0][1].origin, lineage[0][1].files)))):
                raise CorruptJournal("intent lineage pins disagree")
            seen.add(prepared.commit)
            lineage.append((base, prepared))
        if not lineage or lineage[0][1].commit != key or len(set(paths.values())) != len(paths):
            raise CorruptJournal("invalid intent identity")
        return cls(key, row["policy"], paths, tuple(lineage))


def _policy(value: Any) -> dict:
    row = _keys(value, "digest", "extractor", "redaction")
    _match(row["digest"], _HEX)
    if any(type(row[k]) is not str or not row[k] for k in ("extractor", "redaction")):
        raise CorruptJournal("invalid policy pins")
    return row


def _private(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    if not mode(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise CorruptJournal("journal and stores must be owner-private and not symlinks")
    return info


def _stamp(kind: str, key: str, raw: bytes) -> str:
    return sha256(kind.encode() + b"\0" + key.encode() + b"\0" + raw)


def _account(key: str, row: dict) -> dict:
    _keys(row, "identity", "event", "proof_digest", "occurred_at", "candidate", "policy", "interop", "status", "reason",
          "intent", "path", "source", "result")
    if sha256(canonical(row["identity"])) != key or row["status"] not in _STATES:
        raise CorruptJournal("invalid proof identity or state")
    _match(row["event"], _HEX)
    _match(row["proof_digest"], _DIGEST)
    _date_time(row["occurred_at"])
    _match(row["interop"], _VERSION)
    _policy(row["policy"])
    if row["reason"] is not None:
        _match(row["reason"], _REASON)
    if row["candidate"] is not None:
        candidate = _json(_bytes(row["candidate"]))
        if [candidate.get(k) for k in ("owner_operation_id", "source_instance_id", "source_event_id", "source_revision")] != row["identity"]:
            raise CorruptJournal("frozen candidate identity changed")
    elif row["status"] != "held_unsent":
        raise CorruptJournal("missing immutable candidate")
    if row["intent"] is not None:
        _match(row["intent"], _OID)
        _safe_path(row["path"])
    elif row["path"] is not None or row["status"] in ("active", "published", "admitted", "rejected"):
        raise CorruptJournal("missing intent link")
    if row["source"] is not None:
        _occupied(row["source"])
    elif row["status"] in ("published", "admitted", "rejected"):
        raise CorruptJournal("missing publication pin")
    if row["result"] is not None:
        result = _keys(row["result"], "path", "entry", "bytes")
        _safe_path(result["path"])
        _occupied(result["entry"])
        _json(_bytes(result["bytes"]))
    if (row["result"] is not None) != (row["status"] in ("admitted", "rejected")):
        raise CorruptJournal("invalid result state")
    return row


class Journal:
    """Indexed active sets; immutable lifetime evidence is checked when read, not swept."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def _decode(self, kind: str, key: str, raw: bytes, checksum: str) -> Any:
        if type(raw) is not bytes or _stamp(kind, key, raw) != checksum:
            raise CorruptJournal("journal checksum mismatch")
        value = _json(raw)
        return _account(key, value) if kind == "proof" else value

    def get(self, kind: str, key: str) -> Any:
        row = self.db.execute("SELECT body,checksum FROM journal WHERE kind=? AND key=?", (kind, key)).fetchone()
        return self._decode(kind, key, *row) if row is not None else None

    def put(self, kind: str, key: str, value: Any) -> None:
        raw = canonical(value)
        self.db.execute("INSERT OR REPLACE INTO journal VALUES (?,?,?,?)", (kind, key, raw, _stamp(kind, key, raw)))

    def meta(self, key: str) -> Any:
        return self.get("meta", key)

    def set(self, key: str, value: Any) -> None:
        self.put("meta", key, value)

    @contextmanager
    def transaction(self, deadline: float) -> Iterator[None]:
        with self.db:
            _busy(self.db, deadline)
            self.db.execute("BEGIN IMMEDIATE")
            yield
            _busy(self.db, deadline)

    def rows(self, kind: str, *states: str, limit: int = MAX_UNRESOLVED) -> Iterator[tuple[str, Any]]:
        sql = "SELECT key,body,checksum FROM journal WHERE kind=?"
        if states:
            if kind != "proof":
                raise ValueError("status index is for proofs")
            sql += f" AND {_STATUS} IN (" + ",".join("?" for _ in states) + ")"
            sql += f" ORDER BY {_OCCURRED},key"
        elif kind == "inbox":
            sql += f" ORDER BY {_OCCURRED},key"
        for key, raw, checksum in self.db.execute(sql + " LIMIT ?", (kind, *states, limit)):
            yield key, self._decode(kind, key, raw, checksum)

    def count(self, kind: str, *states: str) -> int:
        sql = "SELECT count(*) FROM journal WHERE kind=?"
        if states:
            sql += f" AND {_STATUS} IN (" + ",".join("?" for _ in states) + ")"
        return self.db.execute(sql, (kind, *states)).fetchone()[0]

    def tally(self, code: str, delta: int = 1) -> None:
        old = self.get("count", code)
        if old is not None and (type(old) is not int or old < 1):
            raise CorruptJournal("invalid journal counter")
        new = (old or 0) + delta
        if new < 0:
            raise CorruptJournal("journal counter underflow")
        if new:
            self.put("count", code, new)
        else:
            self.delete("count", code)

    def delete(self, kind: str, key: str) -> None:
        self.db.execute("DELETE FROM journal WHERE kind=? AND key=?", (kind, key))

    def save_proof(self, key: str, row: dict) -> None:
        _account(key, row)

        def counts(record: dict) -> Counter[str]:
            state, code = record["status"], record["reason"]
            result: Counter[str] = Counter()
            if state == "admitted":
                result["admitted"] += 1
            if code:
                result[f"rejected({code})" if state == "rejected" else code] += 1
            if state.startswith("held_") or (state == "published" and code is not None):
                result["@held"] += 1
            if state == "published" and code is None:
                result["awaiting_result"] += 1
            return result

        delta = counts(row)
        old = self.get("proof", key)
        if old is not None:
            delta.subtract(counts(old))
        for code, n in delta.items():
            if n:
                self.tally(code, n)
        self.put("proof", key, row)

    def checkpoint(self, stream: str, binding: m.Binding) -> m.Checkpoint | None:
        value = self.meta(stream)
        if value is None:
            return None
        cp = decode_checkpoint(canonical(value))
        if (cp.repo_id, cp.genesis, cp.ref) != (binding.repo_id, binding.genesis, binding.ref) or any(
                entry.origin.operation_id != binding.operation_id for entry in cp.occupied.values()):
            raise CorruptJournal("checkpoint binding pins disagree")
        return cp

    def save_checkpoint(self, stream: str, binding: m.Binding, checkpoint: m.Checkpoint) -> None:
        prior = self.checkpoint(stream, binding)
        if (checkpoint.repo_id, checkpoint.genesis, checkpoint.ref) != (binding.repo_id, binding.genesis, binding.ref):
            raise CorruptJournal("checkpoint stream pins disagree")
        if prior and (not prior.skipped <= checkpoint.skipped
                      or any(checkpoint.occupied.get(p) != e for p, e in prior.occupied.items())):
            raise CorruptJournal("checkpoint would replace original occupancy")
        self.set(stream, _json(encode_checkpoint(checkpoint)))

    def active(self, binding: m.Binding) -> _Intent | None:
        key = self.meta("active")
        if key is None:
            return None
        intent = self.intent(key, binding)
        for path, proof_key in intent.paths.items():
            row = self.get("proof", proof_key)
            if row is None or (row["intent"], row["path"], row["status"]) != (key, path, "active"):
                raise CorruptJournal("active intent and proof index disagree")
        return intent

    def intent(self, key: str, binding: m.Binding) -> _Intent:
        intent = _Intent.decode(_match(key, _OID), self.get("intent", key))
        base = intent.lineage[0][0]
        if (base.repo_id, base.genesis, base.ref, intent.prepared.origin.operation_id) != (
                binding.repo_id, binding.genesis, binding.ref, binding.operation_id):
            raise CorruptJournal("intent binding pins disagree")
        return intent

    def begin_intent(self, intent: _Intent) -> None:
        if self.meta("active") is not None or self.get("intent", intent.id) is not None:
            raise CorruptJournal("duplicate active or historical intent")
        self.put("intent", intent.id, intent.encode())
        self.set("active", intent.id)
        self.set("observation", "absent")
        for path, key in intent.paths.items():
            row = self.get("proof", key)
            row.update(status="active", path=path, intent=intent.id)
            self.save_proof(key, row)

    def end_intent(self, intent: _Intent, *, state: str, reason: str | None = None,
                   additions: dict[str, m.Addition] | None = None) -> None:
        for path, key in intent.paths.items():
            row = self.get("proof", key)
            row.update(status=state, reason=reason, source=asdict(additions[path].entry) if additions else None)
            self.save_proof(key, row)
        self.set("active", None)

    def failure(self, condition: str, code: str, *, immediate: bool = False, occurrence: bool = False) -> None:
        old = self.get("incident", condition)
        if old is None or old["code"] != code or (occurrence and old["sent"]):
            old = {"id": "experience." + uuid4().hex, "code": code, "count": 0, "sent": False, "immediate": immediate}
        old["count"] += 1
        old["immediate"] |= immediate
        self.put("incident", condition, old)

    def notices(self) -> list[tuple[str, dict]]:
        return [(key, row) for key, row in self.rows("incident")
                if not row["sent"] and (row["immediate"] or row["count"] >= 3)]

    def confirm(self, condition: str, incident: str) -> None:
        row = self.get("incident", condition)
        if row and row["id"] == incident:
            row["sent"] = True
            self.put("incident", condition, row)


def _busy(db: sqlite3.Connection, deadline: float) -> None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise m.ToolError("Experience journal deadline spent")
    db.execute(f"PRAGMA busy_timeout={int(min(0.05, remaining) * 1000)}")


@contextmanager
def open_db(state_dir: Path, *, deadline: float, write: bool = True) -> Iterator[Journal]:
    _private(state_dir, directory=True)
    path = state_dir / _DB
    if write and not path.exists(follow_symlinks=False):
        if (state_dir / "stores").exists(follow_symlinks=False):
            raise CorruptJournal("journal missing beside an existing store")
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
        except FileExistsError:
            pass
    _private(path, directory=False)
    # Never follow a redirected SQLite sidecar. This sender uses DELETE journaling.
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists(follow_symlinks=False):
            info = sidecar.lstat()
            if (suffix != "-journal" or not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise CorruptJournal("invalid SQLite sidecar")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=0)) as db:
        _busy(db, deadline)
        db.execute("PRAGMA trusted_schema=OFF")
        journal = Journal(db)
        version, = db.execute("PRAGMA user_version").fetchone()
        if write:
            if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise CorruptJournal("unexpected journal mode")
            db.execute("PRAGMA synchronous=FULL")
        if write and version == 0:
            with journal.transaction(deadline):
                version, = db.execute("PRAGMA user_version").fetchone()
                if version == 0:
                    if ((state_dir / "stores").exists(follow_symlinks=False)
                            or db.execute("SELECT name FROM sqlite_schema LIMIT 1").fetchone() is not None):
                        raise CorruptJournal("unrecognized unversioned journal")
                    db.execute("CREATE TABLE journal (kind TEXT, key TEXT, body BLOB NOT NULL, checksum TEXT NOT NULL,"
                               " PRIMARY KEY(kind,key)) WITHOUT ROWID")
                    db.execute(f"CREATE INDEX work ON journal(kind,{_STATUS},{_OCCURRED},key)")
                    db.execute(f"CREATE INDEX inbox ON journal(kind,{_OCCURRED},key) WHERE kind='inbox'")
                    db.execute("PRAGMA user_version=2")
                    version = 2
        if not write and version == 0 and path.stat().st_size == 0:
            raise FileNotFoundError(path)
        if version != 2:
            raise CorruptJournal("unsupported sender journal format")
        yield journal


@contextmanager
def writer_lock(state_dir: Path) -> Iterator[None]:
    path = state_dir / "sender.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _private(path, directory=False)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with cli.inherited_lock(fd):
            yield
    finally:
        os.close(fd)


def capture(j: Journal, key: str, pins: dict, deadline: float) -> str:
    """Atomically retain a locator or record the conflict against its original pins."""
    with j.transaction(deadline):
        old = j.get("event", key)
        identity = {k: pins[k] for k in ("source_digest", "occurred_at", "locator_digest")}
        if old is not None:
            if old["identity"] == identity and not old["conflict"]:
                return "captured"
            if not old["conflict"]:
                old["conflict"] = True
                j.put("event", key, old)
                j.tally("capture_conflict")
            return "capture_conflict"
        if j.count("inbox") >= MAX_INBOX:
            return "inbox_capacity"
        j.put("event", key, {"identity": identity, "conflict": False})
        j.put("inbox", key, pins | {"deferrals": 0})
        return "captured"