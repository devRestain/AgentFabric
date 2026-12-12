"""Privacy-filtered digest content, single-attempt delivery and change-driven alerts."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import urlencode

from operationkit.canonical import digest

from ..capabilities import Registry, WorkDraft
from ..notice import NoticeEvidence
from ..policy import approved, effective
from ..util import iso
from .c5_stewardship import attention, check, lifecycle_targets

CAPABILITY = "C8"
log = logging.getLogger("knowledgeos.notify")


def register(reg: Registry) -> None:
    reg.command("digest.run", lambda adm: WorkDraft(mode="digest", targets=lifecycle_targets(adm.owner)))
    reg.check("ntf.stewardship", check)
    reg.on_start(start)


def obsidian_link(owner, path: str) -> str:
    return "obsidian://open?" + urlencode({"vault": owner.config.vault.name, "file": path})


def console_link(owner, section: str) -> str:
    return owner.config.endpoint + "/#" + section


def _shareable(owner, paths, evidence, *, require_all=False):
    """Collect titles with exact approved bytes, including proposal/report sources."""
    result = []
    for path in paths:
        note = owner.vault.read(path)
        if note is None or not approved(effective(note)):
            continue
        sources = []
        if note.type in ("proposal", "report"):
            links = list(note.list_value("inputs"))
            target = note.data.get("target_path")
            if target:
                links.append(f"[[{target.removesuffix('.md')}]]")
            for link in links:
                name = link.removeprefix("[[").removesuffix("]]")
                destination = owner.vault.resolve_link(name)
                source = owner.vault.read(destination) if destination else None
                if source is None or not approved(effective(source)):
                    break
                sources.append((name, source))
            if len(sources) != len(links):
                continue
        result.append((note, sources))
    if require_all and len(result) != len(paths):
        return []
    for note, sources in result:
        evidence.include(note, sources)
    return [(note.title, obsidian_link(owner, note.path)) for note, _ in result]


def alert_scan(owner, *, guard=None) -> None:
    """Idempotent even when the observer and a digest encounter the same item."""
    with owner.store.lock("C8.alerts"):
        for item in attention(owner):
            if item["kind"] not in ("conflict", "unknown"):
                continue
            if item["kind"] == "unknown" and item.get("unknown_kind") not in ("effect", "action", "cancellation"):
                ref = item.get("unknown_ref", {})
                phases = [ref.get("phase"), *ref.get("phases", [])]
                if item.get("unknown_kind") != "runtime_phase" or not any(
                    isinstance(phase, str) and phase.startswith("commit") for phase in phases
                ):
                    continue
            key = digest(item["item_id"])
            if owner.store.get("alerts", key):
                continue
            evidence = NoticeEvidence(owner)
            notes = _shareable(owner, item["paths"], evidence, require_all=item["kind"] == "unknown")
            if item["paths"] and not notes:
                continue
            titles = ", ".join(title for title, _ in notes)
            subject = titles or item["title"]
            if item["kind"] == "unknown":
                subject = item["title"] + (f": {titles}" if titles else "")
            title = f"{item['kind'].replace('_', ' ').capitalize()}: {subject}"
            links = [link for _, link in notes] or [console_link(owner, "unknowns")]
            # Claim before delivery, including unknown delivery. It is never retransmitted.
            if guard is not None:
                guard()
            owner.store.put("alerts", key, {"item_id": item["item_id"], "at": iso(owner.clock.now())})
            try:
                notice, _ = owner.post_notice("alert", title, links, item_id=item["item_id"],
                                              evidence=evidence, guard=guard)
            except BaseException:
                if not any(n.get("item_id") == item["item_id"] for n in owner.store.list("notices")):
                    # No durable intent was created; a later scan may still send this alert.
                    (owner.store.root / "alerts" / f"{key}.json").unlink(missing_ok=True)
                raise
            if notice is None:
                (owner.store.root / "alerts" / f"{key}.json").unlink(missing_ok=True)


def send_digest(owner, request_id: str, *, guard=None) -> dict:
    with owner.store.lock("C8.digest"):
        existing = next((n for n in owner.store.list("notices") if n.get("item_id") == f"digest/{request_id}"), None)
        if existing:
            return {"notice_id": existing["notice_id"], "counts": existing.get("counts", {})}
        alert_scan(owner, guard=guard)
        previous = owner.store.get("digest", "cursor") or {"at": None}
        paths = {"proposals": [], "stale_proposals": [], "reports": [],
                 "inbox_older_3_days": [], "revisit": []}
        evidence = NoticeEvidence(owner)
        now = evidence.observed_at
        for path, doc in owner.index.refresh().items():
            if doc.policy == "deny" or owner.vault.system(path):
                continue
            if doc.type == "proposal" and doc.status in ("open", "stale"):
                paths["proposals"].append(path)
                if doc.status == "stale":
                    paths["stale_proposals"].append(path)
            if doc.type == "report":
                note = owner.vault.read(path)
                if note is None:
                    continue
                try:
                    new = not previous["at"] or (
                        datetime.fromisoformat(note.data.get("created", "")) >
                        datetime.fromisoformat(previous["at"]))
                except (ValueError, TypeError):
                    new = False
                if new:
                    paths["reports"].append(path)
            if doc.type == "capture" and doc.status == "unprocessed":
                note = owner.vault.read(path)
                try:
                    created = datetime.fromisoformat(note.data.get("created", ""))
                    old = created < now - timedelta(days=3)
                except (ValueError, TypeError):
                    old = False
                if old:
                    paths["inbox_older_3_days"].append(path)
        items = attention(owner)
        paths["revisit"] = [p for item in items if item["kind"] == "revisit" for p in item["paths"]]
        labels = {"proposals": "검토할 제안", "stale_proposals": "오래된 제안", "reports": "새 보고서",
                  "inbox_older_3_days": "3일 넘은 포착", "revisit": "다시 볼 노트"}
        counts, lines, links = {}, [], []
        console_links = [console_link(owner, "attention")]
        for section, candidates in paths.items():
            shared = _shareable(owner, candidates, evidence)
            counts[section] = len(shared)
            if shared:
                lines.append(f"{labels[section]}: {len(shared)} — " + ", ".join(title for title, _ in shared))
                links.extend(link for _, link in shared)
        counts["pending"] = sum(work.get("status") == "awaiting_confirmation"
                                for work in owner.store.list("works"))
        if counts["pending"]:
            lines.append(f"확인 대기 작업: {counts['pending']}")
            console_links.append(console_link(owner, "works"))
        decisions = []
        unknown_groups = Counter()
        for item in items:
            if item["kind"] not in ("conflict", "duplicate_id", "invalid_yaml", "unknown"):
                continue
            shared = _shareable(owner, item["paths"], evidence, require_all=item["kind"] == "unknown")
            if item["paths"] and not shared:
                continue
            if item["kind"] == "unknown":
                unknown_groups[(item["unknown_kind"], item["unknown_label"])] += 1
                continue
            label = ", ".join(title for title, _ in shared) if shared else item["title"]
            decisions.append(f"{item['kind'].replace('_', ' ')}: {label}")
            links.extend(link for _, link in shared)
        counts["attention"] = len(decisions) + sum(unknown_groups.values())
        decisions.extend(f"{label} {count}" for (_, label), count in sorted(unknown_groups.items()))
        if unknown_groups:
            console_links.append(console_link(owner, "unknowns"))
        if decisions:
            lines.append(f"확인 필요: {counts['attention']} — " + "; ".join(decisions))
        failed_jobs = sorted({item["job"] for item in items
                              if item["kind"] == "failed_job" and item["detail"] == "failed"})
        counts["failed_jobs"] = len(failed_jobs)
        notice_id = None
        if any(counts[key] for key in ("proposals", "reports", "inbox_older_3_days", "pending", "attention")):
            # Failed jobs are supplemental context, never a reason to send a notice.
            if failed_jobs:
                lines.append("자동 작업 점검 필요: " + ", ".join(failed_jobs))
            notice, stale = owner.post_notice("digest", "KnowledgeOS 검토 요약",
                                              list(dict.fromkeys(console_links + links)),
                                              item_id=f"digest/{request_id}", lines=lines, counts=counts,
                                              evidence=evidence, guard=guard)
            if notice is None:
                return {"notice_id": None, "counts": {}, "notice_reason": stale}
            if notice.get("receipt", {}).get("reason") == "export_changed":
                # Do not report stale counts or advance the cursor on a stale scan.
                return {"notice_id": notice["notice_id"], "counts": {}}
            notice_id = notice["notice_id"]
        if guard is not None:
            guard()
        owner.store.put("digest", "cursor", {"at": iso(now)})
        return {"notice_id": notice_id, "counts": counts}


def start(owner) -> None:
    for notice in owner.store.list("notices"):
        if notice["delivery"] in ("pending", "delivering"):
            owner.settle_notice(notice["notice_id"], {"outcome": "unknown", "reason": "interrupted"})
    stop = threading.Event()
    wake = threading.Event()

    def fingerprint():
        paths = [owner.vault.abs(path) for path in owner.vault.iter_paths()]
        for kind in ("unknowns", "jobs"):
            paths.extend(sorted((owner.store.root / kind).glob("*.json")))
        stamps = []
        for path in paths:
            try:
                stat = path.stat()
                stamps.append((str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns))
            except FileNotFoundError:
                continue
        return tuple(stamps)

    def observe():
        previous = None
        while not stop.is_set():
            current = fingerprint()
            if current != previous:
                try:
                    alert_scan(owner)
                except Exception:
                    log.exception("alert scan failed")
                previous = current
            wake.wait(0.1)
            wake.clear()

    thread = threading.Thread(target=observe, name="kos-notices", daemon=True)
    thread.start()

    def close():
        stop.set()
        wake.set()
        thread.join()

    owner.on_close(close)
