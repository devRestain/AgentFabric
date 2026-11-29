"""C5 document stewardship through the public Owner API and Vault assets."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from bases_eval import matches
from conftest import conforming_note

from knowledgeos.notes import parse
from knowledgeos.proposals import parse as parse_proposal
from knowledgeos.util import iso


def _vault_system() -> Path:
    mounted = os.environ.get("KNOWLEDGEOS_VAULT_SYSTEM")
    system = Path(mounted) if mounted else Path(__file__).resolve().parents[3] / "Vaults/KnowledgeHub/99_System"
    if not (system / "Bases").is_dir():
        pytest.skip("Vault Bases are not mounted (KNOWLEDGEOS_VAULT_SYSTEM)")
    return system


def digest(kos):
    receipt = kos.run("digest.run", {}, actor="schedule/digest")
    assert receipt["status"] == "completed", receipt
    return receipt


def proposal_paths(vault):
    return sorted(p.relative_to(vault.root).as_posix() for p in vault.root.glob("01_AI_Review/Proposals/*.md"))


def test_DOC_1_old_capture_in_inbox_base_and_digest(kos, vault, clock):
    system = _vault_system()
    path = "00_Inbox/Four days.md"
    text = conforming_note("capture", "unprocessed").replace("2026-11-01T09:00:00+09:00", iso(clock.now() - timedelta(days=4)))
    vault.write(path, text, age=timedelta(days=4))
    assert matches(system / "Bases/Inbox.base", "Older than 3 days", parse(path, vault.read(path)), mtime=clock.now() - timedelta(days=4), now=clock.now())
    assert digest(kos)["outcome"]["counts"]["inbox_older_3_days"] == 1
    vault.write(path, text.replace("status: unprocessed", "status: processed"))
    assert not matches(system / "Bases/Inbox.base", "Older than 3 days", parse(path, vault.read(path)), mtime=clock.now(), now=clock.now())
    assert digest(kos)["outcome"]["counts"]["inbox_older_3_days"] == 0


def test_review_base_mobile_queue_and_home_proposals_keep_queue_semantics(vault, clock):
    system = _vault_system()
    base = system / "Bases/Review.base"
    now = clock.now()
    mtime = now - timedelta(hours=1)
    notes = {
        "open": ("01_AI_Review/Proposals/Open.md", conforming_note("proposal", "open")),
        "stale": ("01_AI_Review/Proposals/Stale.md", conforming_note("proposal", "stale")),
        "closed": ("01_AI_Review/Proposals/Closed.md", conforming_note("proposal", "closed")),
        "report": ("01_AI_Review/Reports/Report.md", conforming_note("report", "completed")),
        "capture": ("00_Inbox/Capture.md", conforming_note("capture", "unprocessed")),
    }
    parsed = {}
    for name, (path, text) in notes.items():
        vault.write(path, text, age=timedelta(hours=1))
        parsed[name] = parse(path, vault.read(path))

    assert matches(base, "Mobile Queue", parsed["open"], mtime=mtime, now=now)
    assert matches(base, "Mobile Queue", parsed["stale"], mtime=mtime, now=now)
    assert matches(base, "Mobile Queue", parsed["report"], mtime=mtime, now=now)
    assert matches(base, "Mobile Queue", parsed["closed"], mtime=mtime, now=now)
    assert not matches(base, "Mobile Queue", parsed["capture"], mtime=mtime, now=now)

    assert matches(base, "Home Proposals", parsed["open"], mtime=mtime, now=now)
    assert matches(base, "Home Proposals", parsed["stale"], mtime=mtime, now=now)
    assert not matches(base, "Home Proposals", parsed["report"], mtime=mtime, now=now)
    assert not matches(base, "Home Proposals", parsed["closed"], mtime=mtime, now=now)
    assert not matches(base, "Home Proposals", parsed["capture"], mtime=mtime, now=now)

    for name in ("open", "stale", "closed", "report"):
        assert matches(base, "Queue", parsed[name], mtime=mtime, now=now)
    assert not matches(base, "Queue", parsed["capture"], mtime=mtime, now=now)


def test_DOC_2_duplicate_ids_stay_searchable_and_ambiguous_targets_refused(kos, vault):
    shared = str(uuid.uuid4())
    paths = ["40_Knowledge/Ideas/Twin A.md", "40_Knowledge/Ideas/Twin B.md"]
    for path in paths:
        vault.write(path, f"---\nid: {shared}\ntype: idea\nai_policy: approve\n---\nShared duplicate token.\n")
    results = kos.search(mode="keyword", query="Shared duplicate token")["results"]
    assert sorted(item["path"] for item in results) == paths
    duplicates = [item for item in kos.get("/api/attention")[1] if item["kind"] == "duplicate_id"]
    assert len(duplicates) == 1 and duplicates[0]["paths"] == paths
    assert all(path in duplicates[0]["detail"] for path in paths)
    refusal = kos.run("standardize.preview", {"paths": [f"id:{shared}"]})
    assert refusal["status"] == "refused" and "ambiguous" in refusal["notice"]
    refusal = kos.run("organize", {"paths": [f"id:{shared}"]})
    assert refusal["status"] == "refused" and "ambiguous" in refusal["notice"]


def test_DOC_3_conflict_is_skipped_and_attention_names_it(kos, vault):
    path = "40_Knowledge/Ideas/Conflict.md"
    raw = "<<<<<<< ours\nOne\n=======\nTwo\n>>>>>>> theirs\n"
    vault.write(path, raw, age=timedelta(hours=1))
    receipt = kos.run("standardize.auto", {}, actor="schedule/standardize")
    assert {"path": path, "reason": "conflict"} in receipt["outcome"]["skipped"]
    assert receipt["outcome"]["applied"] == []
    digest(kos)
    assert vault.text(path) == raw
    assert any(item["kind"] == "conflict" and item["paths"] == [path] for item in kos.get("/api/attention")[1])


def test_DOC_4_done_project_has_exactly_one_archive_proposal(kos, vault):
    target = "20_Projects/Finished/Finished.md"
    original = conforming_note("project", "done", body="User project body.\n")
    vault.write(target, original)
    first = digest(kos)
    [path] = proposal_paths(vault)
    note = parse(path, vault.read(path))
    proposal = parse_proposal(note)
    assert proposal is not None
    assert note.data["kos_capability"] == "C5"
    assert proposal.target_path == target and proposal.target_sha == vault.sha(target)
    assert proposal.checked == {"archive-status", "archive-move"}
    assert [(c["op"], c.get("key"), c.get("value"), c.get("to")) for c in proposal.changes] == [
        ("set", "status", "archived", None), ("move", None, None, "90_Archive")]
    assert "```diff" in note.body and "```json kos-changes" in note.body
    assert "states/" not in note.body.lower() and "blobs/" not in note.body.lower()
    before = vault.snapshot()
    second = digest(kos)
    assert second["outcome"]["proposals"] == [{"path": path, "status": "unchanged"}]
    assert vault.snapshot() == before
    assert vault.text(target) == original
    assert first["outcome"]["counts"]["proposals"] == 1


def test_user_edited_open_proposal_is_never_overwritten_or_duplicated(kos, vault):
    target = "20_Projects/Done/Done.md"
    vault.write(target, conforming_note("project", "done"))
    digest(kos)
    [path] = proposal_paths(vault)
    edited = vault.text(path).replace("- [x] Move", "- [ ] Move") + "\nMy review.\n"
    vault.write(path, edited)
    receipt = digest(kos)
    assert receipt["outcome"]["proposals"] == [{"path": path, "status": "user_edited"}]
    assert proposal_paths(vault) == [path]
    assert vault.text(path) == edited


def test_target_change_marks_stale_then_expires_after_seven_days(kos, vault, clock):
    target = "20_Projects/Done/Done.md"
    original = conforming_note("project", "done")
    vault.write(target, original)
    digest(kos)
    [path] = proposal_paths(vault)
    vault.write(target, original.replace("status: done", "status: active"))
    receipt = digest(kos)
    assert receipt["outcome"]["stale"] == [path]
    assert parse(path, vault.read(path)).status == "stale"
    assert any(item["kind"] == "stale_proposal" for item in kos.get("/api/attention")[1])
    clock.advance(days=8)
    receipt = digest(kos)
    assert receipt["outcome"]["expired"] == [path]
    assert proposal_paths(vault) == []
    assert "status: active" in vault.text(target)


def test_deleted_target_becomes_stale_and_moved_id_target_does_not(kos, vault):
    target = "20_Projects/Done/Done.md"
    vault.write(target, conforming_note("project", "done"))
    digest(kos)
    [path] = proposal_paths(vault)
    moved = "20_Projects/Moved/Moved.md"
    vault.path(moved).parent.mkdir(parents=True)
    vault.path(target).rename(vault.path(moved))
    # Avoid a fresh lifecycle suggestion; moving alone does not change the preimage.
    assert not any(item["kind"] == "stale_proposal" for item in kos.get("/api/attention")[1])
    vault.path(moved).unlink()
    digest(kos)
    assert parse(path, vault.read(path)).status == "stale"


def test_recent_autofix_is_attention_without_confidential_policy_coupling(kos, vault):
    vault.write("40_Knowledge/Ideas/Secret.md", conforming_note("idea", "seed", extra="sensitivity: confidential\n"))
    vault.write("00_Inbox/Fix.md", "Needs standardization.\n", age=timedelta(hours=1))
    kos.run("standardize.auto", {}, actor="schedule/standardize")
    items = kos.get("/api/attention")[1]
    assert not any(item["kind"] == "confidential_policy" for item in items)
    assert any(item["kind"] == "autofix" and item["paths"] == ["00_Inbox/Fix.md"] for item in items)


def test_proposal_state_loss_does_not_authorize_overwriting_existing_output(make_kos, vault, tmp_path):
    kos = make_kos()
    target = "20_Projects/Done/Done.md"
    vault.write(target, conforming_note("project", "done"))
    digest(kos)
    [path] = proposal_paths(vault)
    kos.close()
    kos = make_kos(state=tmp_path / "fresh-state")
    before = vault.read(path)
    receipt = digest(kos)
    assert receipt["outcome"]["proposals"] == [{"status": "user_edited", "path": path}]
    assert proposal_paths(vault) == [path] and vault.read(path) == before


def test_open_lifecycle_proposal_regenerates_in_place_when_target_changes(kos, vault):
    target = "20_Projects/Done/Done.md"
    vault.write(target, conforming_note("project", "done"))
    digest(kos)
    [path] = proposal_paths(vault)
    original_id = parse(path, vault.read(path)).note_id
    vault.write(target, vault.text(target) + "More context.\n")
    receipt = digest(kos)
    assert receipt["outcome"]["proposals"] == [{"status": "regenerated", "path": path}]
    proposal = parse_proposal(parse(path, vault.read(path)))
    assert proposal.proposal_id == original_id
    assert proposal.target_sha == vault.sha(target) and proposal.status == "open"
    assert proposal_paths(vault) == [path]


@pytest.mark.parametrize(("command", "source", "expected"), [
    ("index.embed", "work", "자동 임베딩 결과 확인 필요"),
    ("organize.auto", "request", "자동 정리 결과 확인 필요"),
    ("digest.run", "work_request", "검토 요약 결과 확인 필요"),
    ("future.custom-command", "work", "future.custom-command 결과 확인 필요"),
])
def test_unknown_attention_titles_resolve_command_from_work_or_request(kos, command, source, expected):
    request_id, work_id = "request-title", "work-title"
    kos.owner.store.put("requests", request_id, {
        "request_id": request_id, "command": command, "status": "unknown",
    })
    kos.owner.store.put("works", work_id, {
        "work_id": work_id, "request_id": request_id, "status": "unknown",
        "workspec": {"command": command} if source == "work" else {},
    })
    ref = {"request_id": request_id} if source == "request" else {"work_id": work_id}
    ref["phases"] = ["commit.0"]
    unknown_id = kos.owner.add_unknown("runtime_phase", ref)

    item = next(item for item in kos.get("/api/attention")[1] if item.get("unknown_id") == unknown_id)
    assert item["title"] == expected
    assert item["unknown_kind"] == "runtime_phase" and item["unknown_ref"] == ref


def test_unknown_attention_prefers_korean_catalog_command_name(kos, monkeypatch):
    original = kos.owner.catalog.command

    def command(name):
        declared = original(name)
        if name == "index.embed":
            capability, entry = declared
            return capability, {**entry, "name": "카탈로그 임베딩"}
        return declared

    monkeypatch.setattr(kos.owner.catalog, "command", command)
    kos.owner.store.put("requests", "request-catalog", {
        "request_id": "request-catalog", "command": "index.embed", "status": "unknown",
    })
    unknown_id = kos.owner.add_unknown("runtime_phase", {"request_id": "request-catalog", "phases": ["s0.compose"]})
    item = next(item for item in kos.get("/api/attention")[1] if item.get("unknown_id") == unknown_id)
    assert item["title"] == "카탈로그 임베딩 결과 확인 필요"


def test_unknown_attention_titles_distinguish_notice_and_other_kinds(kos):
    notice_id = kos.owner.add_unknown("notice", {"notice_id": "notice-unconfirmed"})
    orphan_id = kos.owner.add_unknown("future_kind", {"work_id": "work-missing"})
    items = {item["unknown_id"]: item for item in kos.get("/api/attention")[1] if item["kind"] == "unknown"}
    assert items[notice_id]["title"] == "알림 전송 결과 확인 필요"
    assert "future_kind" in items[orphan_id]["title"]
    assert items[notice_id]["title"] != items[orphan_id]["title"]


def test_invalid_yaml_and_rotating_revisit_are_computed_not_notes(kos, vault, clock):
    vault.write("40_Knowledge/Ideas/Broken.md", "---\ntitle: [broken\n---\n")
    for title in ("A", "B", "C", "D"):
        vault.write(f"40_Knowledge/Ideas/{title}.md", conforming_note("idea", "seed"), age=timedelta(days=40))
    first = kos.get("/api/attention")[1]
    assert any(item["kind"] == "invalid_yaml" for item in first)
    first_revisit = [item["paths"] for item in first if item["kind"] == "revisit"]
    assert len(first_revisit) == 3
    assert [item["paths"] for item in kos.get("/api/attention")[1] if item["kind"] == "revisit"] == first_revisit
    clock.advance(days=1)
    assert [item["paths"] for item in kos.get("/api/attention")[1] if item["kind"] == "revisit"] != first_revisit
    assert proposal_paths(vault) == []
