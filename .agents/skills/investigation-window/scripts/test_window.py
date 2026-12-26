from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import window

NOTE = """# 제목

## 결론
답 [S1]

## 결정 후보
| 안 | 장점 |
|---|---|

## 전제와 빠진 정보
- [확인] 환경 (INDEX.md)
- [모름] 상시 서버 여부

## 근거
- [사실] 내용 [S1]

## 반론과 불확실성
- [모름] 비용

## 출처
- S1: 문서, https://example.com/a, 2026-12-01, 확인 2026-12-22
"""

INDEX = """| 점검 | 파일 | 종류 | 출처와 날짜 |
|---|---|---|---|
| 환경 | facts.md | 관측 | 명령, 2026-12-22 |
| 구현 | 없음: 저장소 목록 확인 | 관측 | 2026-12-22 |
| 결정 | facts.md | 원문 | ADR-1 |
| 계약 | facts.md | 요약 | AGENTS.md |
| 소유자 | facts.md | 원문 | 대화 |

## 확인하지 못한 것
- 상시 가동 여부
"""


class WindowTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "windows"
        self.brief = Path(scratch.name) / "brief.md"
        self.brief.write_text("질문\n", encoding="utf-8")
        self.context = Path(scratch.name) / "context"
        self.context.mkdir()
        (self.context / "INDEX.md").write_text(INDEX, encoding="utf-8")
        (self.context / "facts.md").write_text("- 사실\n", encoding="utf-8")
        self.calls: list[tuple[str, ...]] = []
        self.live: list[dict] = []
        self.status = {"state": "live", "status": {"state": "done"}, "turn": 1}

        def hc(*args: str) -> dict:
            self.calls.append(args)
            if args[0] == "ls":
                return {"terminals": self.live}
            if args[0] == "kill":
                self.live = [row | {"state": "finished"} if row["address"] == args[1] else row for row in self.live]
            if args[0] == "rm":
                self.live = [row for row in self.live if row["address"] != args[1]]
            if args[0] == "run":
                self.live.append({"name": args[args.index("--name") + 1], "address": f"t{len(self.calls)}", "state": "live"})
                return {"address": self.live[-1]["address"]}
            return self.status if args[0] == "get" else {}

        patch = mock.patch.object(window, "_hc", side_effect=hc)
        self.hc = patch.start()
        self.addCleanup(patch.stop)

    def open(self, kind: str = "research", note: str = NOTE) -> Path:
        window.start(self.root, "topic", kind, self.brief, self.context)
        (self.root / "topic/note.md").write_text(note, encoding="utf-8")
        return self.root / "topic"

    def fails(self, message: str) -> None:
        with self.assertRaisesRegex(ValueError, message):
            window.check(self.root, "topic")

    def test_start_confines_the_window_to_its_folder(self) -> None:
        folder = self.open()
        run = next(call for call in self.calls if call[0] == "run")
        self.assertEqual(run[run.index("--cwd") + 1], str(folder.resolve()))
        self.assertEqual(run[run.index("--name") + 1], "inv-topic")
        argv = list(run[run.index("--") + 1:])
        self.assertTrue({"--restricted", "--safe-mode", "--strict-mcp-config"} <= set(argv))
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Write,Edit,WebSearch,WebFetch")
        allow = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
        self.assertEqual(allow, ["Read(./**)", "Edit(./**)", "WebSearch", "WebFetch"])
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        self.assertTrue({"Edit(./brief.md)", "Edit(./context/**)", "WebFetch(domain:127.0.0.1)", "WebFetch(domain:*.ts.net)"}
                        <= set(deny))
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_reason_has_no_web(self) -> None:
        self.assertFalse(set(window.WEB_TOOLS) & set(window.KINDS["reason"]["tools"]))
        self.assertNotIn("WebFetch", json.dumps(window.command("reason", "id")))

    def test_start_refuses_reuse_bad_ids_empty_briefs_and_a_fourth_window(self) -> None:
        self.open()
        with self.assertRaisesRegex(ValueError, "already exists"):
            window.start(self.root, "topic", "research", self.brief, self.context)
        for bad in ("../x", "A", "a_b", "a" * 27, "topic-w"):
            with self.assertRaisesRegex(ValueError, "id must be"):
                window.start(self.root, bad, "research", self.brief, self.context)
        self.live = [{"name": f"inv-{n}", "address": n, "state": "live"} for n in "abc"]
        with self.assertRaisesRegex(ValueError, "already open: inv-a, inv-b, inv-c"):
            window.start(self.root, "fourth", "research", self.brief, self.context)
        self.live.pop(0)
        self.brief.write_text(" \n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty"):
            window.start(self.root, "fourth", "research", self.brief, self.context)
        self.assertFalse((self.root / "fourth").exists())

    def test_check_returns_only_the_conclusion_and_candidates(self) -> None:
        self.open(note=NOTE + "\n## 소유자 발언\n> 원문\n")
        result = window.check(self.root, "topic")
        self.assertEqual(result["conclusion"], "답 [S1]")
        self.assertTrue(result["owner_words"])
        self.assertEqual(result["sources"], 1)
        self.assertNotIn("비용", json.dumps(result, ensure_ascii=False))

    def test_check_refuses_an_untraceable_note(self) -> None:
        folder = self.open()
        note = folder / "note.md"
        for old, new, message in (
            ("## 근거", "## 이유", "headings"),
            ("답 [S1]\n", "", "empty sections"),
            ("내용 [S1]", "내용 [S2]", "without a source: S2"),
            ("https://example.com/a", "example", "without a URL"),
            ("[사실] ", "", "start every evidence point"),
            ("- [사실] 내용 [S1]", "- [사실] 내용 [S1]\n- 표시 없음", "start every evidence point"),
            ("답 [S1]\n", "답 [S1]\n" + "줄\n" * 10, "longer than 10"),
            ("- S1: 문서", "- S1: 앞, https://example.com/b\n- S1: 문서", "used twice"),
            ("[S1]", "", "must cite"),
            ("| 안 | 장점 |\n|---|---|", "- 안", "must be a table"),
        ):
            with self.subTest(message=message):
                note.write_text(NOTE.replace(old, new), encoding="utf-8")
                self.fails(message)

    def test_check_refuses_other_files_links_and_a_changed_brief(self) -> None:
        folder = self.open()
        sketch = folder / "sketch-screen.html"
        for body in ("<p>", window.SKETCH_HEAD + "<script>x</script>", window.SKETCH_HEAD + "<img src=https://a.example>"):
            sketch.write_text(body, encoding="utf-8")
            self.fails("must start with the given head")
        sketch.write_text(window.SKETCH_HEAD + "</head><p>승인", encoding="utf-8")
        kept, = window.check(self.root, "topic")["sketches"]
        self.assertEqual(Path(kept).read_bytes(), sketch.read_bytes())
        self.assertEqual(Path(kept).parent, self.root.resolve())
        extra = folder / "run.sh"
        extra.write_text("x", encoding="utf-8")
        self.fails("unexpected file")
        extra.unlink()
        extra.symlink_to("/etc/passwd")
        self.fails("unexpected entry")
        extra.unlink()
        (folder / "brief.md").write_text("다른 질문\n", encoding="utf-8")
        self.fails("changed its brief")

    def test_reason_note_may_have_no_sources(self) -> None:
        self.open("reason", NOTE.replace(" [S1]", "").split("## 출처")[0] + "## 출처\n없음\n")
        self.assertEqual(window.check(self.root, "topic")["sources"], 0)

    def test_check_keeps_each_version_outside_the_window(self) -> None:
        folder = self.open()
        first = window.check(self.root, "topic")
        (folder / "note.md").write_text(NOTE.replace("답", "다른 답"), encoding="utf-8")
        second = window.check(self.root, "topic")
        self.assertNotEqual(first["note"], second["note"])
        self.assertEqual((first["changed"], second["changed"]), (True, True))
        self.assertFalse(window.check(self.root, "topic")["changed"])
        self.assertEqual(Path(first["note"]).read_text(encoding="utf-8"), NOTE)
        self.assertEqual(Path(first["note"]).parent, self.root.resolve())

    def test_check_reads_windows_newlines_and_nested_fences(self) -> None:
        folder = self.open()
        fenced = NOTE.replace("## 반론", "~~~~text\n~~~\n## 가짜\n```\n~~~~\n\n## 반론")
        (folder / "note.md").write_bytes(fenced.replace("\n", "\r\n").encode())
        self.assertEqual(window.check(self.root, "topic")["sources"], 1)

    def test_an_unclear_launch_is_reconciled_or_kept(self) -> None:
        folder = self.root.resolve() / "topic"
        rows = iter([[], [{"name": "zsh", "address": "t8", "cwd": str(folder)},
                           {"name": "inv-topic", "address": "t9", "cwd": str(folder), "state": "finished"}]])
        self.hc.side_effect = lambda *args: {"terminals": next(rows)} if args[0] == "ls" else {}
        self.assertEqual(window.start(self.root, "topic", "research", self.brief, self.context)["address"], "t9")

        def unreachable(*args: str) -> dict:
            if args[0] == "ls" and not (self.root / "second").exists():
                return {"terminals": []}
            raise ValueError(f"hc {args[0]} failed: no answer")

        self.hc.side_effect = unreachable
        with self.assertRaisesRegex(ValueError, "hc ls failed"):
            window.start(self.root, "second", "research", self.brief, self.context)
        self.assertTrue((self.root / "second.json").exists())
        with self.assertRaisesRegex(ValueError, "never confirmed"):
            window.close(self.root, "second")

    def test_close_reports_a_window_that_stays_alive(self) -> None:
        self.open()
        plain = self.hc.side_effect
        self.hc.side_effect = lambda *args: {} if args[0] == "kill" else plain(*args)
        with mock.patch.object(window.time, "sleep"), self.assertRaisesRegex(ValueError, "still running"):
            window.close(self.root, "topic")

    def test_an_index_may_need_no_files(self) -> None:
        (self.context / "facts.md").unlink()
        (self.context / "INDEX.md").write_text(INDEX.replace("facts.md", "없음: 확인함"), encoding="utf-8")
        self.assertEqual(set(window._context(self.context)), {"INDEX.md"})

    def test_a_failed_launch_frees_the_id(self) -> None:
        def hc(*args: str) -> dict:
            if args[0] == "run":
                raise ValueError("hc run failed")
            return {"terminals": []}

        self.hc.side_effect = hc
        with self.assertRaisesRegex(ValueError, "hc run failed"):
            window.start(self.root, "topic", "research", self.brief, self.context)
        self.assertEqual([path.name for path in self.root.iterdir()], [".lock"])

    def statuses(self, *rows: tuple[str, int]) -> None:
        mock.patch.object(window.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)
        gets = iter({"state": "live", "status": {"state": state}, "turn": turn} for state, turn in rows)
        plain = self.hc.side_effect
        self.hc.side_effect = lambda *args: next(gets) if args[0] == "get" else plain(*args)

    def test_wait_ignores_idle_startup(self) -> None:
        self.open()
        self.statuses(("idle", 0), ("done", 1))
        self.assertEqual(window.wait(self.root, "topic")["sources"], 1)

    def test_wait_after_a_follow_up_skips_the_earlier_turn(self) -> None:
        self.open()
        self.brief.write_text("추가 질문", encoding="utf-8")
        address = window.ask(self.root, "topic", self.brief)["address"]
        self.assertEqual(self.calls[-1], ("send", address, window.FOLLOW_UP + "추가 질문"))
        self.status = {"state": "live", "status": {"state": "working"}, "turn": 1}
        with self.assertRaisesRegex(ValueError, "still working"):
            window.ask(self.root, "topic", self.brief)
        self.statuses(("done", 1), ("working", 1), ("done", 2))
        window.wait(self.root, "topic")
        self.assertEqual(self.live, [])

    def test_a_follow_up_sent_while_waiting_keeps_the_window(self) -> None:
        self.open()
        plain = self.hc.side_effect
        seen = []

        def hc(*args: str) -> dict:
            if args[0] == "wait" and not seen:
                seen.append(window.ask(self.root, "topic", self.brief))
            return plain(*args)

        self.hc.side_effect = hc
        with mock.patch.object(window.time, "sleep", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            window.wait(self.root, "topic")
        self.assertEqual(len(self.live), 1)

    def test_research_follow_ups_get_the_same_reminder(self) -> None:
        self.open()
        self.brief.write_text("/home/me 를 보세요", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "describe this instead"):
            window.ask(self.root, "topic", self.brief)

    def test_start_requires_an_accounted_context(self) -> None:
        index = self.context / "INDEX.md"
        for old, new, message in (
            ("| 환경 | facts.md | 관측 | 명령, 2026-12-22 |\n", "", "filled row for: 환경"),
            ("| 결정 | facts.md | 원문 | ADR-1 |", "| 결정 | facts.md | 원문 | |", "filled row for: 결정"),
            ("facts.md", "other.md", "rows and files differ: facts.md, other.md"),
            ("## 확인하지 못한 것", "", "needs the section"),
        ):
            with self.subTest(message=message):
                index.write_text(INDEX.replace(old, new), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    window.start(self.root, "topic", "reason", self.brief, self.context)
        index.write_text(INDEX, encoding="utf-8")
        self.assertIsNone(window.PRIVATE_RE.search("버전 10.2.3, 172.2.3.4, 100.2.3.4, 문서 192.0.2.1"))
        for private in ("/home/me/x", "host.tail1.ts.net", "me@example.com", "192.168.0.4", "10.0.0.4", "100.101.2.3"):
            (self.context / "facts.md").write_text(private, encoding="utf-8")
            with self.subTest(private=private), self.assertRaisesRegex(ValueError, "describe this instead"):
                window.start(self.root, "topic", "research", self.brief, self.context)
        self.assertFalse(self.root.exists())
        (self.context / "facts.md").write_text("192.168.0.4", encoding="utf-8")
        window.start(self.root, "topic", "reason", self.brief, self.context)

    def test_check_refuses_a_changed_context_and_returns_open_premises(self) -> None:
        folder = self.open()
        self.assertEqual(window.check(self.root, "topic")["premises"], ["[모름] 상시 서버 여부"])
        (folder / "context/facts.md").write_text("바뀜", encoding="utf-8")
        self.fails("changed its context")

    def test_wait_closes_the_window_and_ask_resumes_its_session(self) -> None:
        self.open()
        other = {"name": "inv-topic", "address": "other-root", "state": "live"}
        self.live.append(other)
        window.wait(self.root, "topic")
        self.assertEqual(self.live, [other])
        window.ask(self.root, "topic", self.brief)
        run = [call for call in self.calls if call[0] == "run"][-1]
        argv = run[run.index("--") + 1:]
        started = json.loads((self.root / "topic.json").read_text(encoding="utf-8"))["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], started[-1])
        self.assertEqual(argv[-2:], ("--", window.FOLLOW_UP + "질문"))
        self.assertNotIn("--session-id", argv)
        self.assertIn("--restricted", argv)

    def test_a_window_reopened_for_the_owner_stays_open_until_close(self) -> None:
        self.open()
        window.wait(self.root, "topic")
        window.reopen(self.root, "topic")
        self.assertNotIn(window.FIRST_TASK, self.calls[-1])
        window.wait(self.root, "topic")
        self.assertEqual(len(self.live), 1)
        window.close(self.root, "topic")
        window.ask(self.root, "topic", self.brief)
        window.wait(self.root, "topic")
        self.assertEqual(self.live, [])

    def test_a_window_from_the_first_version_can_only_be_closed(self) -> None:
        self.open()
        record = self.root / "topic.json"
        old = json.loads(record.read_text(encoding="utf-8"))
        del old["context_sha256"], old["keep"]
        record.write_text(json.dumps(old), encoding="utf-8")
        for call in (window.check, window.reopen, window.wait):
            with self.assertRaisesRegex(ValueError, "no context folder"):
                call(self.root, "topic")
        window.close(self.root, "topic")
        self.assertEqual(self.live, [])

    def test_wait_reports_a_blocked_ended_or_endless_window(self) -> None:
        self.open()
        self.statuses(("blocked", 0))
        with self.assertRaisesRegex(ValueError, "is blocked"):
            window.wait(self.root, "topic")
        self.hc.side_effect = lambda *args: {"state": "finished"}
        with self.assertRaisesRegex(ValueError, "ended before"):
            window.wait(self.root, "topic")
        with mock.patch.object(window, "MAX_WAIT_SECONDS", 0), self.assertRaisesRegex(ValueError, "did not finish"):
            window.wait(self.root, "topic")


if __name__ == "__main__":
    unittest.main()
