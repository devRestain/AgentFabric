"""ProductForge's private Experience sender journal and one-shot mailbox delivery."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from operationkit import mailbox as m
from operationkit.canonical import canonical, sha256

from .experience_types import (
    Candidate, Codec, Cursor, ExitCode, Hold, Proof, PublicationState, Report, RunState, Settings, Sources,
)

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
_CANDIDATE = "experience.candidate"


class CorruptJournal(ValueError):
    """A journal value failed integrity or strict decoding; never repair it here."""


class _IncompatibleJournal(ValueError):
    pass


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


def _day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise CorruptJournal("invalid journal day")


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
                      "occupied": {path: asdict(entry) for path, entry in value.occupied.items()},
                      "skipped": sorted(value.skipped)})


def decode_checkpoint(raw: bytes) -> m.Checkpoint:
    row = _keys(_json(raw), "repo_id", "genesis", "commit", "occupied", "skipped")
    repo = _repo(row["repo_id"])
    genesis, commit = _match(row["genesis"], _OID), _match(row["commit"], _OID)
    skipped = [_match(oid, _OID) for oid in _list(row["skipped"])]
    if type(row["occupied"]) is not dict or skipped != sorted(set(skipped)) or genesis in skipped:
        raise CorruptJournal("invalid occupancy index")
    occupied = {_safe_path(path): _occupied(entry) for path, entry in row["occupied"].items()}
    if any(e.origin.repo_id != repo or e.quarantined != (e.commit in skipped) for e in occupied.values()):
        raise CorruptJournal("occupancy pins disagree")
    return m.Checkpoint(repo, genesis, commit, occupied, frozenset(skipped))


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


def _proof(proof: Proof) -> dict:
    return {"identity": list(proof.identity), "category": proof.category.value,
            "occurred_at": _time(proof.occurred_at), "evaluation": proof.evaluation.value,
            "checkpoint": asdict(proof.checkpoint), "checkpoint_revision": proof.checkpoint_revision,
            "records": [asdict(pin) for pin in proof.records], "facts": [list(fact) for fact in proof.facts]}


def _cursor(cursor: Cursor) -> str:
    _json(cursor.json_text.encode("utf-8"))
    return cursor.json_text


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
    day: date
    policy: dict
    paths: dict[str, str]  # publication path -> private proof key
    lineage: tuple[tuple[m.Checkpoint, m.Prepared], ...]

    @property
    def prepared(self) -> m.Prepared:
        return self.lineage[-1][1]

    def encode(self) -> dict:
        return {"day": self.day.isoformat(), "policy": self.policy, "paths": self.paths,
                "lineage": [{"base": _json(encode_checkpoint(base)), "prepared": _json(encode_prepared(prepared))}
                            for base, prepared in self.lineage]}

    @classmethod
    def decode(cls, key: str, value: Any) -> _Intent:
        row = _keys(value, "day", "policy", "paths", "lineage")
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
                    or (lineage and (base.genesis != lineage[0][0].genesis
                                    or (prepared.origin, prepared.files) != (lineage[0][1].origin, lineage[0][1].files)))):
                raise CorruptJournal("intent lineage pins disagree")
            seen.add(prepared.commit)
            lineage.append((base, prepared))
        if not lineage or lineage[0][1].commit != key or len(set(paths.values())) != len(paths):
            raise CorruptJournal("invalid intent identity")
        return cls(key, _day(row["day"]), row["policy"], paths, tuple(lineage))


def _policy(value: Any) -> dict:
    row = _keys(value, "digest", "extractor", "redaction")
    _match(row["digest"], _HEX)
    if any(type(row[k]) is not str or not row[k] for k in ("extractor", "redaction")):
        raise CorruptJournal("invalid policy pins")
    return row


def _account(key: str, value: Any) -> dict:
    row = _keys(value, "proof", "candidate", "policy", "status", "reason", "changed", "intent", "path", "source", "result")
    proof = _keys(row["proof"], "identity", "category", "occurred_at", "evaluation", "checkpoint",
                  "checkpoint_revision", "records", "facts")
    if sha256(canonical(proof["identity"])) != key or type(row["changed"]) is not bool or row["status"] not in _STATES:
        raise CorruptJournal("invalid proof index")
    _date_time(proof["occurred_at"])
    _policy(row["policy"])
    if row["reason"] is not None:
        _match(row["reason"], _REASON)
    if row["candidate"] is not None:
        c = _keys(row["candidate"], "id", "event", "occurred_at", "bytes", "evidence")
        _date_time(c["occurred_at"])
        _bytes(c["bytes"])
        for item in _list(c["evidence"]):
            _keys(item, "artifact_id", "text")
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
        res = _keys(row["result"], "path", "entry", "bytes")
        _safe_path(res["path"])
        _occupied(res["entry"])
        _bytes(res["bytes"])
    if (row["result"] is not None) != (row["status"] in ("admitted", "rejected")):
        raise CorruptJournal("invalid result state")
    return row


def _private(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    if not mode(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise CorruptJournal("journal and stores must be private and not symlinks")
    return info


def _empty_first_init(path: Path) -> bool:
    return _private(path, directory=False).st_size == 0 and not (path.parent / "stores").exists(follow_symlinks=False)


def _stamp(kind: str, key: str, raw: bytes) -> str:
    return sha256(kind.encode() + b"\0" + key.encode() + b"\0" + raw)


class Journal:
    """Atomic source accounting on a single locked sender's SQLite connection."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.policy: dict

    def _get(self, kind: str, key: str) -> Any:
        row = self.db.execute("SELECT body FROM journal WHERE kind=? AND key=?", (kind, key)).fetchone()
        return _json(row[0]) if row is not None else None

    def _put(self, kind: str, key: str, value: Any) -> None:
        raw = canonical(value)
        self.db.execute("INSERT OR REPLACE INTO journal VALUES (?,?,?,?)", (kind, key, raw, _stamp(kind, key, raw)))

    def _rows(self, *states: str) -> Iterator[tuple[str, dict]]:
        # Cast durable UTF-8 JSON bytes explicitly (SQLite JSON functions take text).
        sql = "SELECT key,body FROM journal WHERE kind='proof'"
        if states:
            sql += " AND json_extract(CAST(body AS TEXT),'$.status') IN (" + ",".join("?" for _ in states) + ")"
        for key, raw in self.db.execute(sql, states):
            yield key, _json(raw)

    def _audit(self) -> None:
        if self.db.execute("PRAGMA user_version").fetchone() != (1,):
            raise CorruptJournal("unknown journal format")
        required = {"binding", "cursor", "pass", "active", "home", "hub", "day", "observation", "home_alert", "hub_alert"}
        meta = set()
        links = {}
        bases = {}
        for kind, key, raw, checksum in self.db.execute("SELECT kind,key,body,checksum FROM journal"):
            if type(raw) is not bytes or _stamp(kind, key, raw) != checksum:
                raise CorruptJournal("journal checksum mismatch")
            value = _json(raw)
            if kind == "proof":
                row = _account(key, value)
                if row["intent"] is not None:
                    links[key] = (row["intent"], row["path"], row["status"])
            elif kind == "intent":
                intent = _Intent.decode(key, value)
                base = intent.lineage[0][0]
                bases[key] = (base.repo_id, base.genesis, intent.prepared.origin, intent.paths)
            elif kind == "meta" and key in required:
                meta.add(key)
                if key in ("home", "hub") and value is not None:
                    decode_checkpoint(canonical(value))
                elif key == "day" and value is not None:
                    _day(value)
                elif key == "observation" and value is not None:
                    PublicationState(value)
                elif key == "active" and value is not None:
                    _match(value, _OID)
                elif key == "pass" and value is not None:
                    _keys(value, "at", "complete", "deferred_sources", "reasons")
                    _date_time(value["at"])
                    if (value["complete"] is not None and type(value["complete"]) is not bool
                            or type(value["deferred_sources"]) is not int or value["deferred_sources"] < 0):
                        raise CorruptJournal("invalid sweep status")
                    for code in _list(value["reasons"]):
                        _match(code, _REASON)
                elif key == "binding":
                    _keys(value, "owner", "instance", "eligible_from", "home", "hub")
                    _date_time(value["eligible_from"])
                    for name in ("home", "hub"):
                        repo, genesis = _list(value[name])
                        _repo(repo)
                        _match(genesis, _OID)
                elif key in ("home_alert", "hub_alert") and value is not None:
                    _match(value, _REASON)
            else:
                raise CorruptJournal("unknown journal row")
        if meta != required:
            raise CorruptJournal("missing journal metadata")
        binding = self._get("meta", "binding")
        active = self._get("meta", "active")
        if active is not None and active not in bases:
            raise CorruptJournal("missing active intent")
        for name, op in (("home", binding["owner"]), ("hub", _HUB)):
            cp = self.checkpoint(name)
            if cp and ([cp.repo_id, cp.genesis] != binding[name]
                       or any(entry.origin.operation_id != op for entry in cp.occupied.values())):
                raise CorruptJournal("checkpoint binding pins disagree")
        seen = set()
        for key, (repo, genesis, origin, paths) in bases.items():
            if ([repo, genesis] != binding["home"] or origin.operation_id != binding["owner"]
                    or origin.instance != binding["instance"]):
                raise CorruptJournal("intent binding pins disagree")
            for path, proof_key in paths.items():
                link = links.get(proof_key)
                if link is None or link[:2] != (key, path) or (link[2] == "active") != (key == active):
                    raise CorruptJournal("intent and proof index disagree")
                seen.add(proof_key)
        if seen != links.keys():
            raise CorruptJournal("historical intent link missing")

    def read_cursor(self) -> Cursor:
        return Cursor(canonical(self._get("meta", "cursor")).decode("utf-8"))

    def commit_cursor(self, cursor: Cursor) -> None:
        value = _json(_cursor(cursor).encode())
        with self.db:
            self._put("meta", "cursor", value)

    def commit_proof_and_candidate(self, proof: Proof, candidate_or_hold: Candidate | Hold, cursor: Cursor) -> None:
        self._account(proof, lambda: candidate_or_hold, cursor)

    def _account(self, proof: Proof, extract: Callable[[], Candidate | Hold], cursor: Cursor) -> None:
        body = _proof(proof)
        key = sha256(canonical(body["identity"]))
        value = _json(_cursor(cursor).encode())
        with self.db:
            old = self._get("proof", key)
            if old is None:
                if self.unresolved() >= MAX_UNRESOLVED:
                    raise ValueError("experience capacity exhausted")
                candidate = extract()
                frozen = ({"id": candidate.candidate_id, "event": candidate.event_id,
                           "occurred_at": _time(candidate.occurred_at), "bytes": _b64(candidate.candidate_bytes),
                           "evidence": [asdict(e) for e in candidate.evidence]} if isinstance(candidate, Candidate) else None)
                row = {"proof": body, "candidate": frozen, "policy": self.policy, "changed": False,
                       "status": "ready" if frozen else "held_unsent",
                       "reason": None if frozen else _reason(candidate.code, "extraction_hold"),
                       "intent": None, "path": None, "source": None, "result": None}
                self._put("proof", key, row)
            elif old["proof"] != body:
                old["changed"] = True
                if old["status"] == "ready":
                    old.update(status="held_unsent", reason="proof_changed")
                self._put("proof", key, old)
            self._put("meta", "cursor", value)

    def unresolved(self) -> int:
        return sum(1 for _ in self._rows(*_UNRESOLVED))

    def checkpoint(self, stream: str) -> m.Checkpoint | None:
        value = self._get("meta", stream)
        return decode_checkpoint(canonical(value)) if value is not None else None

    def save_checkpoint(self, stream: str, checkpoint: m.Checkpoint) -> None:
        prior = self.checkpoint(stream)
        if prior and (prior.repo_id != checkpoint.repo_id or prior.genesis != checkpoint.genesis
                      or not prior.skipped <= checkpoint.skipped
                      or any(checkpoint.occupied.get(p) != e for p, e in prior.occupied.items())):
            raise CorruptJournal("checkpoint would replace original occupancy")
        self._put("meta", stream, _json(encode_checkpoint(checkpoint)))
        self._put("meta", stream + "_alert", None)

    def active(self) -> _Intent | None:
        key = self._get("meta", "active")
        return self.intent(key) if key else None

    def intent(self, key: str) -> _Intent:
        return _Intent.decode(key, self._get("intent", key))

    def begin_intent(self, intent: _Intent) -> None:
        with self.db:
            if self.active() is not None or self._get("intent", intent.id) is not None:
                raise CorruptJournal("duplicate active or historical intent")
            self._put("intent", intent.id, intent.encode())
            self._put("meta", "active", intent.id)
            self._put("meta", "day", intent.day.isoformat())
            self._put("meta", "observation", PublicationState.ABSENT.value)
            for path, key in intent.paths.items():
                row = self._get("proof", key)
                row.update(status="active", path=path, intent=intent.id)
                self._put("proof", key, row)

    def end_intent(self, intent: _Intent, *, state: str, reason: str | None = None,
                   additions: dict[str, m.Addition] | None = None) -> None:
        for path, key in intent.paths.items():
            row = self._get("proof", key)
            row.update(status=state, reason=reason, source=asdict(additions[path].entry) if additions else None)
            self._put("proof", key, row)
        self._put("meta", "active", None)

    def report(self) -> Report:
        ready = unresolved = held = awaiting = 0
        oldest = None
        blocked = False
        reasons: Counter[str] = Counter()
        for _, row in self._rows():
            state, reason = row["status"], row["reason"]
            ready += state == "ready"
            awaiting += state == "published" and reason is None
            if state in _UNRESOLVED:
                unresolved += 1
                at = _date_time(row["proof"]["occurred_at"])
                oldest = at if oldest is None else min(oldest, at)
            is_held = state.startswith("held_") or row["changed"] or (state == "published" and reason is not None)
            held += is_held
            if state == "admitted":
                reasons["admitted"] += 1
            elif reason:
                reasons[f"rejected({reason})" if state == "rejected" else reason] += 1
            if row["changed"] and reason != "proof_changed":
                reasons["proof_changed"] += 1
        for stream in ("home", "hub"):
            alert = self._get("meta", stream + "_alert")
            if alert:
                reasons[alert] += 1
                blocked = True
        snap = self._get("meta", "pass")
        transient = snap["reasons"] if snap else ["no_snapshot"]
        reasons.update(transient)
        if awaiting:
            reasons["awaiting_result"] = awaiting
        day = self._get("meta", "day")
        observed = self._get("meta", "observation")
        home, hub = (self._get("meta", name) for name in ("home", "hub"))
        if held or blocked:
            state, exit_code = RunState.HELD, ExitCode.HELD
        elif transient or self.active() or unresolved > ready + awaiting:
            state, exit_code = RunState.DEFERRED, ExitCode.DEFERRED
        else:
            state, exit_code = RunState.OK, ExitCode.OK
        return Report(state, exit_code, ready, unresolved, held, oldest, tuple(sorted(reasons.items())),
                      _day(day) if day else None, home["commit"] if home else None, hub["commit"] if hub else None,
                      PublicationState(observed) if observed else None, snap["complete"] if snap else None,
                      snap["deferred_sources"] if snap else 0, _date_time(snap["at"]) if snap else None)


def _binding(s: Settings) -> dict:
    return {"owner": s.origin.operation_id, "instance": s.origin.instance, "eligible_from": _time(s.eligible_from),
            "home": [s.home.repo_id, s.home.genesis], "hub": [s.hub.repo_id, s.hub.genesis]}


@contextmanager
def _open_writer(s: Settings) -> Iterator[Journal]:
    s.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(s.state_dir, directory=True)
    fd = os.open(s.state_dir / "sender.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _private(s.state_dir / "sender.lock", directory=False)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = s.state_dir / _DB
        try:
            fresh = _empty_first_init(path)
        except FileNotFoundError:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            fresh = True
        with closing(sqlite3.connect(path, timeout=0)) as db:
            journal = Journal(db)
            if not fresh:
                _audit(journal)
                if journal._get("meta", "binding") != _binding(s):
                    raise _IncompatibleJournal
            db.execute("PRAGMA synchronous=FULL")
            if fresh:
                with db:
                    db.execute("BEGIN")
                    db.execute("CREATE TABLE journal (kind TEXT, key TEXT, body BLOB NOT NULL, checksum TEXT NOT NULL,"
                               " PRIMARY KEY (kind,key)) WITHOUT ROWID")
                    db.execute("PRAGMA user_version=1")
                    for key in ("cursor", "pass", "active", "home", "hub", "day", "observation", "home_alert", "hub_alert"):
                        journal._put("meta", key, None)
                    journal._put("meta", "binding", _binding(s))
            journal.policy = {"digest": s.policy_digest, "extractor": s.policy.extractor_version,
                              "redaction": s.policy.redaction_policy_version}
            yield journal
    finally:
        os.close(fd)


def _audit(journal: Journal) -> None:
    try:
        journal._audit()
    except (TypeError, ValueError, KeyError, RecursionError, AttributeError):
        raise CorruptJournal("invalid journal row") from None


def _simple(state: RunState, code: ExitCode, reason: str, *, held: int = 0) -> Report:
    return Report(state, code, held=held, reasons=((reason, 1),))


def _sqlite_error(exc: sqlite3.Error) -> Report:
    code = getattr(exc, "sqlite_errorcode", 0) & 0xff
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN,
                sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM):
        return _simple(RunState.DEFERRED, ExitCode.DEFERRED, "journal_unavailable")
    return _simple(RunState.HELD, ExitCode.HELD, "corrupt_journal", held=1)


def read_status(state_dir: Path) -> Report:
    """Read one consistent local snapshot; no lock creation, Git or recovery writes."""
    path = state_dir / _DB
    try:
        _private(state_dir, directory=True)
        if not _empty_first_init(path):
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                db.execute("BEGIN")
                journal = Journal(db)
                _audit(journal)
                return journal.report()
    except FileNotFoundError:
        pass
    except CorruptJournal:
        return _simple(RunState.HELD, ExitCode.HELD, "corrupt_journal", held=1)
    except sqlite3.Error as exc:
        return _sqlite_error(exc)
    except OSError:
        return _simple(RunState.DEFERRED, ExitCode.DEFERRED, "journal_unavailable")
    return _simple(RunState.DEFERRED, ExitCode.DEFERRED, "no_snapshot")


def _wire(row: dict, s: Settings, codecs: Codec, now: datetime) -> tuple[str, m.Frame]:
    stored = row["candidate"]
    payload = _bytes(stored["bytes"])
    try:
        p = _json(payload)
        if (type(p) is not dict or p["candidate_id"] != stored["id"] or p["source_event_id"] != stored["event"]
                or datetime.fromisoformat(p["occurred_at"]) != _date_time(stored["occurred_at"])
                or _date_time(stored["occurred_at"]) != _date_time(row["proof"]["occurred_at"])
                or p["content"]["evidence"] != stored["evidence"]):
            raise ValueError
        occurred = _time(datetime.fromisoformat(p["occurred_at"]))
        path = m.candidate_path(s.origin.instance, occurred, stored["id"])
        if p["classification"] not in ("public", "internal") or any(
                ref["classification"] not in ("public", "internal") for ref in p["evidence_references"]):
            raise m.MailboxError("unsafe Experience classification", code="FORBIDDEN")
        if len(payload) > s.pins.max_payload_bytes:
            raise ValueError
        rules = [rule for rule in s.home.tuples if rule["sender"] == "producer" and rule["payload_type"] == _CANDIDATE]
        if len(rules) != 1:
            raise ValueError
        token = m.path_token(s.origin.repo_id, path)
        envelope = {k: v for k, v in rules[0].items() if k != "sender"}
        envelope.update(schema_version=s.envelope_schema_version, contract_version=s.envelope_schema_version,
                        core_version=s.pins.core_version, core_digest=s.pins.core_digest,
                        message_id="msg." + token, request_id="req." + token, revision=1,
                        sender_operation_id=s.origin.operation_id, sender_principal_id=s.origin.principal,
                        recipient_operation_id=_HUB, resource_owner_operation_id=_HUB,
                        issued_at=now.isoformat().replace("+00:00", "Z"), ttl_seconds=s.home.limits["max_ttl_seconds"], hop_count=0,
                        payload_reference_id=stored["id"], payload_schema_version=p.get("schema_version"),
                        payload_size_bytes=len(payload), payload_digest="sha256:" + sha256(payload),
                        **{k: p[k] for k in ("classification", "idempotency_key", "semantic_version",
                                              "semantic_digest", "semantic_term_ids")})
    except m.MailboxError:
        raise
    except (KeyError, ValueError, TypeError, OverflowError):
        raise m.MailboxError("invalid frozen Experience candidate") from None
    raw = m.encode_frame(envelope, p, origin=s.origin, path=path, codecs=codecs,
                         tuples=s.home.tuples, limits=s.home.limits)
    frame = _decode(s.home, s.origin, path, raw, codecs)
    if frame.raw != raw or frame.payload_bytes != payload:
        raise m.MailboxError("Experience candidate bytes changed", code="DIGEST_MISMATCH")
    return path, frame


def _decode(binding: m.Binding, origin: m.Origin, path: str, raw: bytes, codecs: Codec) -> m.Frame:
    return m.decode_frame(raw, path=path, origin=origin, tuples=binding.tuples, limits=binding.limits, codecs=codecs)


def _check_candidate(s: Settings, row: dict, origin: m.Origin, frame: m.Frame, policy: dict) -> None:
    p = frame.payload
    if (row["changed"] or row["policy"] != policy or p.get("extractor_version") != policy["extractor"]
            or p.get("redaction_policy_version") != policy["redaction"]):
        raise m.MailboxError("Experience proof or policy approval changed",
                             code="proof_changed" if row["changed"] else "policy_changed")
    if (p.get("semantic_version"), p.get("semantic_digest"), p.get("semantic_term_ids")) != (
            s.pins.semantic_version, s.pins.semantic_digest, list(s.pins.semantic_term_ids)):
        raise m.MailboxError("Experience candidate semantic pins changed", code="SEMANTIC_PROFILE_UNKNOWN")
    s.check_frame(origin, frame)


def _object(binding: m.Binding, oid: str) -> None:
    answer = binding.git().require("cat-file", "--batch-check=%(objectname) %(objecttype)",
                                   data=(oid + "\n").encode("ascii"), max_output=128).strip()
    if answer == f"{oid} missing".encode("ascii"):
        raise _MissingObject
    if answer != f"{oid} commit".encode("ascii"):
        raise CorruptJournal("journaled Git object is not a commit")


def _retain(binding: m.Binding, prepared: m.Prepared) -> None:
    # The signed object must survive GC even when the remote never observed it.
    binding.git().require("update-ref", "--no-deref", "refs/mailbox/retained/" + prepared.commit, prepared.commit)


def _replacement_base(binding: m.Binding, trusted: m.Checkpoint, tip: str, budget: m.PassBudget) -> m.Checkpoint:
    # The callback receives an exact base OID, not Kit's checkpoint. Re-verify its
    # already fetched prefix locally; fetching again could observe a different tip.
    if tip == trusted.commit:
        return trusted
    maximum = 2 * budget.commits
    chain = binding.git().require("rev-list", "--first-parent", "--reverse", f"--max-count={maximum + 1}",
                                  f"{trusted.commit}..{tip}", "--", max_output=41 * (maximum + 1))
    commits = chain.decode("ascii").splitlines()
    if not commits or len(commits) > maximum or commits[-1] != tip:
        raise m.ToolError("replacement base prefix unavailable")
    for oid in commits:
        trusted, _ = m.verify_commit(binding, _match(oid, _OID), checkpoint=trusted)
    return trusted


class _Pass:
    def __init__(self, s: Settings, j: Journal, codecs: Codec, now: datetime):
        self.s, self.j, self.codecs, self.now = s, j, codecs, now
        self.today = now.date().isoformat()
        self.reasons: set[str] = set()
        self.complete: bool | None = None
        self.deferred_sources = 0

    def _defer(self, reason: str) -> None:
        self.reasons.add(reason)

    def collect(self, sources: Sources) -> None:
        s, j = self.s, self.j
        remaining = MAX_UNRESOLVED - j.unresolved()
        if remaining <= 0:
            self._defer("queue_capacity")
            return
        cursor = j.read_cursor()
        try:
            scan = sources.scan_sources(s.root, cursor, eligible_from=s.eligible_from, max_proofs=remaining)
            if len(scan.proofs) > remaining:
                raise ValueError("too many source proofs")
            last = Cursor() if scan.complete else scan.cursor
            _cursor(scan.cursor)
            for i, proof in enumerate(scan.proofs):
                j._account(proof, lambda: sources.extract(proof, s.origin, s.pins, s.policy),
                           last if i + 1 == len(scan.proofs) else cursor)
            if not scan.proofs:
                j.commit_cursor(last)
            self.complete, self.deferred_sources = scan.complete, len(scan.deferred)
            if scan.deferred or not scan.complete:
                self._defer("sources_pending")
        except (OSError, m.ToolError, ValueError):
            self._defer("source_unavailable")

    def store(self, stream: str, binding: m.Binding) -> bool:
        try:
            try:
                _private(binding.directory, directory=True)
            except FileNotFoundError:
                if self.j.checkpoint(stream) is not None or (stream == "home" and self.j.active()):
                    self.alert(stream, "missing_store")
                    return False
                binding.directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _private(binding.directory.parent, directory=True)
                m.init_store(binding.directory, tools=binding.tools)
            return True
        except (m.ToolError, OSError):
            self._defer(stream + "_unavailable")
            return False

    def alert(self, stream: str, reason: str) -> None:
        with self.j.db:
            self.j._put("meta", stream + "_alert", reason)
            if stream == "home":
                self.j._put("meta", "observation", PublicationState.UNOBSERVED.value)

    def fetch(self, stream: str, binding: m.Binding) -> m.VerifiedFetch | None:
        try:
            fetched = m.fetch_verified(binding, checkpoint=self.j.checkpoint(stream), budget=self.s.budget)
        except m.HistoryError:
            self.alert(stream, stream + "_history")
        except m.MailboxError as exc:
            self.alert(stream, _kit_code(exc))
        except (m.ToolError, OSError):
            self._defer(stream + "_unobserved")
        else:
            if not fetched.complete:
                self._defer(stream + "_budget")
            return fetched
        return None

    def observation(self, intent: _Intent, observed: m.Observation) -> PublicationState:
        s, j = self.s, self.j
        state = PublicationState(observed.status)
        fetched = observed.verified
        if observed.blocked_commit is not None:
            self.alert("home", "home_history")
            return PublicationState.UNOBSERVED
        if state is not PublicationState.UNOBSERVED and (not fetched or not fetched.complete):
            raise CorruptJournal("publication status lacks a complete checkpoint")
        additions = {}
        if state is PublicationState.PUBLISHED:
            for path, raw in intent.prepared.files:
                addition = m.read_addition(s.home, fetched.checkpoint, path)
                if addition is None or addition.entry.origin != intent.prepared.origin or addition.raw != raw:
                    raise m.ToolError("verified publication objects unavailable")
                additions[path] = addition
        with j.db:
            if fetched is not None:
                j.save_checkpoint("home", fetched.checkpoint)
            j._put("meta", "observation", state.value)
            if state is PublicationState.PUBLISHED:
                j.end_intent(intent, state="published", additions=additions)
            if state is PublicationState.CONFLICT:
                j.end_intent(intent, state="held_uncertain", reason="publication_conflict")
        if state is PublicationState.UNOBSERVED:
            self._defer("home_budget" if fetched and not fetched.complete else "home_unobserved")
        return state

    def reconcile(self, intent: _Intent, *, fresh: bool = False) -> None:
        s, j, prepared = self.s, self.j, intent.prepared
        absent = False
        try:
            # A missing retained object can itself break Git fetch negotiation.
            # Without observation this is a history hold, never proof of absence.
            for base, signed in intent.lineage:
                _object(s.home, base.commit)
                _object(s.home, signed.commit)
            observation = m.observe_publication(s.home, prepared, checkpoint=j.checkpoint("home"), budget=s.budget)
            absent = self.observation(intent, observation) is PublicationState.ABSENT
            if not absent:
                return
            if not fresh and j._get("meta", "day") == self.today:
                self._defer("daily_slot_used")
                return
            if prepared.origin != s.origin:
                raise m.MailboxError("prepared origin no longer active", code="FORBIDDEN")
            for path, raw in prepared.files:
                frame = _decode(s.home, prepared.origin, path, raw, self.codecs)
                row = j._get("proof", intent.paths[path])
                if frame.payload_bytes != _bytes(row["candidate"]["bytes"]):
                    raise CorruptJournal("candidate and intent disagree")
                _check_candidate(s, row, prepared.origin, frame, j.policy)
                if intent.policy != j.policy:
                    raise m.MailboxError("prepared policy approval changed", code="policy_changed")
                m.scan_files({path: raw}, scanner=s.scanner, limits=s.home.limits)
                # TTL already passed exact decoding; only age can fail here.
                try:
                    m.check_age(frame, s.clock(), s.home.limits)
                except m.MailboxError as exc:
                    raise m.MailboxError("unpublished frame age refused", code="expired" if exc.code == "INVALID_PAYLOAD"
                                         else _kit_code(exc, age=True)) from None
            trusted = observation.verified.checkpoint

            def persist(replacement: m.Prepared) -> None:
                base = _replacement_base(s.home, trusted, replacement.base, s.budget)
                if (replacement.origin, replacement.files) != (prepared.origin, prepared.files):
                    raise CorruptJournal("replacement changed immutable intent")
                _retain(s.home, replacement)
                current = j.active()
                next_intent = _Intent(current.id, current.day, current.policy, current.paths,
                                      (*current.lineage, (base, replacement)))
                with j.db:
                    j.save_checkpoint("home", base)
                    j._put("intent", next_intent.id, next_intent.encode())

            with j.db:
                j._put("meta", "day", self.today)
            result = m.publish(s.home, prepared, checkpoint=trusted, clock=s.clock, budget=s.budget,
                               reparent=m.Reparent(s.signing, self.codecs, s.scanner, persist))
            current = j.active()
            if current.prepared != result.prepared:
                raise CorruptJournal("Kit returned a non-journaled signed object")
            if self.observation(current, result.observation) is PublicationState.ABSENT:
                self._defer("publication_absent")
        except m.HistoryError:
            self.alert("home", "home_history")
        except (m.ToolError, OSError):
            with j.db:
                j._put("meta", "observation", PublicationState.UNOBSERVED.value)
            self._defer("home_unobserved")
        except _MissingObject:
            self.alert("home", "missing_prepared")
        except m.MailboxError as exc:
            with j.db:
                # Reload: Kit may have durably re-parented before the exception.
                j.end_intent(j.active(), state="held_unsent" if absent else "held_uncertain", reason=_kit_code(exc, age=absent))

    def select(self) -> None:
        s, j = self.s, self.j
        if j.active() is not None or j._get("meta", "day") == self.today:
            return
        ready = sorted(j._rows("ready"), key=lambda item: (item[1]["proof"]["occurred_at"],
                                                          item[1]["candidate"]["id"]))
        if not ready:
            return
        base = self.fetch("home", s.home)
        if base is None:
            return
        with j.db:
            j.save_checkpoint("home", base.checkpoint)
        if not base.complete:
            return
        files: dict[str, bytes] = {}
        paths: dict[str, str] = {}
        size = 0
        for key, row in ready:
            if len(files) == s.home.limits["max_commit_items"]:
                break
            try:
                path, frame = _wire(row, s, self.codecs, self.now)
                _check_candidate(s, row, s.origin, frame, j.policy)
                if path in base.checkpoint.occupied or path in files:
                    with j.db:
                        row.update(status="held_uncertain", reason="publication_conflict")
                        j._put("proof", key, row)
                    continue
                if size + len(frame.raw) > s.home.limits["max_commit_bytes"]:
                    break
                m.scan_files({path: frame.raw}, scanner=s.scanner, limits=s.home.limits)
            except m.MailboxError as exc:
                with j.db:
                    row.update(status="held_unsent", reason=_kit_code(exc))
                    j._put("proof", key, row)
                continue
            except (m.ToolError, OSError):
                self._defer("scanner_unavailable")
                return
            paths[path], files[path] = key, frame.raw
            size += len(frame.raw)
        if not files:
            return
        try:
            prepared = m.prepare_commit(s.home, base, files, signing=s.signing, codecs=self.codecs,
                                        scanner=s.scanner, now=s.clock())
            if prepared.origin != s.origin or dict(prepared.files) != files or prepared.base != base.tip:
                raise CorruptJournal("prepared intent pins disagree")
            _retain(s.home, prepared)
        except m.HistoryError:
            self.alert("home", "home_history")
            return
        except m.MailboxError as exc:
            with j.db:
                for key in paths.values():
                    row = j._get("proof", key)
                    row.update(status="held_unsent", reason=_kit_code(exc, age=True))
                    j._put("proof", key, row)
            return
        except (m.ToolError, OSError):
            self._defer("prepare_unavailable")
            return
        intent = _Intent(prepared.commit, self.now.date(), j.policy, paths, ((base.checkpoint, prepared),))
        j.begin_intent(intent)
        self.reconcile(intent, fresh=True)

    def results(self, *, poll: bool, index_only: bool = False) -> None:
        s, j = self.s, self.j
        fetched = self.fetch("hub", s.hub) if poll else None
        if poll and fetched is None:
            return
        hub = fetched.checkpoint if fetched else j.checkpoint("hub")
        home = j.checkpoint("home")
        if hub is None:
            return
        # Occupancy of this instance's result paths is the durable slot index.
        # Commit new occupancy and any accounting based on it together.
        with j.db:
            if fetched:
                j.save_checkpoint("hub", hub)
            if index_only or home is None or j._get("meta", "hub_alert") or j._get("meta", "home_alert"):
                return
            intents: dict[str, _Intent] = {}
            for key, row in list(j._rows("published", "held_uncertain")):
                if row["intent"] is None:
                    continue
                intent_id = row["intent"]
                if intent_id not in intents:
                    intents[intent_id] = j.intent(intent_id)
                intent = intents[intent_id]
                path = row["path"]
                slot = m.result_path(s.origin.operation_id, s.origin.instance, path)
                if slot not in hub.occupied or path not in home.occupied:
                    continue
                try:
                    result = m.read_addition(s.hub, hub, slot)
                    if result is None or result.entry.commit in s.hub.quarantined_commits:
                        raise m.MailboxError("result slot was quarantined", code="quarantined_result")
                    source = m.read_addition(s.home, home, path)
                    if (source is None or source.entry.origin != intent.prepared.origin
                            or source.entry.commit in s.home.quarantined_commits
                            or source.raw != dict(intent.prepared.files)[path]):
                        continue
                    if row["source"] is not None and _occupied(row["source"]) != source.entry:
                        raise CorruptJournal("source occupancy changed")
                    match, = m.read_results((result,), (source,), codecs=self.codecs, tuples=s.hub.tuples,
                                            limits=s.hub.limits, scanner=s.scanner)
                    s.check_frame(result.entry.origin, match.frame)
                except m.HistoryError:
                    raise
                except m.MailboxError as exc:
                    if row["status"] == "published":
                        row.update(reason=_kit_code(exc))
                        j._put("proof", key, row)
                    continue
                except (m.ToolError, OSError):
                    self._defer("result_unavailable")
                    continue
                p = match.frame.payload
                row.update(status=p["disposition"], reason=p.get("code"), source=asdict(source.entry),
                           result={"path": slot, "entry": asdict(result.entry), "bytes": _b64(result.raw)})
                j._put("proof", key, row)

    def run(self, sources: Sources) -> Report:
        j, s = self.j, self.s
        last_day = j._get("meta", "day")
        if last_day and self.today < last_day:
            self._defer("clock_rollback")
        else:
            self.collect(sources)
            home = self.store("home", s.home)
            hub = self.store("hub", s.hub)
            active = j.active()
            if active and hub:
                self.results(poll=True, index_only=True)  # Index early results even if home observation is lost.
            if home and active:
                self.reconcile(active)
            if home and j.active() is None and j._get("meta", "home_alert"):
                fetched = self.fetch("home", s.home)  # Re-verify from the trusted checkpoint.
                if fetched is not None:
                    with j.db:
                        j.save_checkpoint("home", fetched.checkpoint)
            if hub:
                self.results(poll=not active)
            if home and not j._get("meta", "home_alert"):
                self.select()
            if hub:
                self.results(poll=True)
        with j.db:
            j._put("meta", "pass", {"at": _time(self.now), "complete": self.complete,
                                    "deferred_sources": self.deferred_sources, "reasons": sorted(self.reasons)})
        return j.report()


def daily(settings: Settings, sources: Sources, *, now: datetime) -> Report:
    """Collect, reconcile and attempt at most one daily batch, under the writer lock."""
    s = settings
    try:
        _time(now)
        _time(s.eligible_from)
        if (not s.state_dir.is_absolute() or s.policy_digest != sha256(s.policy.raw)
                or not s.policy.extractor_version or not s.policy.redaction_policy_version
                or s.home.repo_id != s.origin.repo_id or s.home.operation_id != s.origin.operation_id
                or s.hub.operation_id != _HUB or s.home.repo_id == s.hub.repo_id or s.home.directory == s.hub.directory
                or s.signing.principal != s.origin.principal
                or not any(s.home.origin(signer) == s.origin and signer.role == "data" and signer.last_trusted_commit is None
                           for signer in s.home.signers)
                or s.budget != s.home.budget or s.budget != s.hub.budget
                or not re.fullmatch(_VERSION, s.envelope_schema_version)
                or s.pins.max_payload_bytes != s.home.limits["max_payload_bytes"]):
            raise ValueError
        codecs = s.codecs_factory()
        if not callable(codecs):
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        return _simple(RunState.CONFIG_ERROR, ExitCode.CONFIG, "sender_config")
    try:
        with _open_writer(s) as journal:
            if isinstance(s.scanner, m.Gitleaks):
                s.scanner.scratch.mkdir(mode=0o700, exist_ok=True)
                _private(s.scanner.scratch, directory=True)
            return _Pass(s, journal, codecs, now).run(sources)
    except _IncompatibleJournal:
        return _simple(RunState.CONFIG_ERROR, ExitCode.CONFIG, "binding_changed")
    except CorruptJournal:
        return _simple(RunState.HELD, ExitCode.HELD, "corrupt_journal", held=1)
    except sqlite3.Error as exc:
        return _sqlite_error(exc)
    except BlockingIOError:
        return _simple(RunState.DEFERRED, ExitCode.DEFERRED, "sender_busy")
    except (m.ToolError, OSError):
        return _simple(RunState.DEFERRED, ExitCode.DEFERRED, "sender_unavailable")
