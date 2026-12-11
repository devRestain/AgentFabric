import hashlib
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from operationkit.models import ExecutorProfile, GuideError, check_against, load, parse, select


FAST = "pi:fast:low"
DEEP = "pi:deep:high"
PEER = "other:fast:medium"
NEW = "pi:new:low"
GUIDE = r"""# Model guide

Free prose with a | in it.

## Traits

Pick traits based on the task, not the executor.

| `trait` | meaning |
| :--- | ---: |
| `reasoning` | `Synthesize \| compare` |
| long-context | 긴 문맥 |
| security | Handle sensitive boundaries |

Ignore this second table:

| trait | meaning |
| --- | --- |
| IGNORE | - |

## Executors

### Current options

executor | good_for | avoid_for | cost | note
--- | --- | --- | --- | ---
`pi:fast:low` | reasoning | long-context | `low` | Quick \| cheap
pi:deep:high | `security, reasoning, long-context` | - | high | -
other:fast:medium | reasoning | - | low | `a` or `b`

## Background

| not | part of the guide |
| --- | --- |
"""


class GuideTest(unittest.TestCase):
    def test_first_table_per_section_and_cell_values(self):
        guide = parse(GUIDE)
        self.assertEqual(guide.traits, {
            "reasoning": "Synthesize | compare",
            "long-context": "긴 문맥",
            "security": "Handle sensitive boundaries",
        })
        self.assertEqual(guide.executors, (
            ExecutorProfile(FAST, frozenset({"reasoning"}), frozenset({"long-context"}), "low", "Quick | cheap"),
            ExecutorProfile(DEEP, frozenset({"security", "reasoning", "long-context"}), frozenset(), "high", "-"),
            ExecutorProfile(PEER, frozenset({"reasoning"}), frozenset(), "low", "`a` or `b`"),
        ))
        with self.assertRaises(FrozenInstanceError):
            guide.digest = "changed"

    def test_fenced_examples_are_prose_and_section_order_is_free(self):
        traits, executors = GUIDE.split("## Executors\n")
        text = "```markdown\n## Traits\n| wrong | table |\n| --- | --- |\n```\n"
        text += "## Executors\n~~~markdown\n| wrong | table |\n| --- | --- |\n~~~~\n" + executors + "\n" + traits
        self.assertEqual(parse(text).executors, parse(GUIDE).executors)

    def test_pipe_escape_does_not_consume_the_outer_delimiter(self):
        guide = parse(GUIDE.replace(r"Quick \| cheap", r"Quick \|").replace(
            r"`Synthesize \| compare`", r"Path\\"))
        self.assertEqual(guide.executors[0].note, "Quick |")
        self.assertEqual(guide.traits["reasoning"], "Path\\\\")

    def test_bad_headers_delimiter_and_rows(self):
        text = GUIDE.replace("Ignore this second table:\n\n| trait | meaning |\n| --- | --- |\n| IGNORE | - |\n\n", "")
        cases = (
            ("| `trait` | meaning |", "| meaning | trait |", r"expected columns trait \| meaning"),
            ("| :--- | ---: |", "| not | a delimiter |", "missing Markdown table"),
            ("--- | --- | --- | --- | ---", "--- | --- | --- | ---", "delimiter must match"),
            (f"{PEER} | reasoning | - | low | `a` or `b`", f"| {PEER} | reasoning | - | low |", "expected 5 cells"),
            (f"{PEER} | reasoning | - | low | `a` or `b`", f"{PEER} | reasoning | - | low | a | b", "found 6"),
        )
        for old, new, problem in cases:
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(GuideError, problem):
                    parse(text.replace(old, new, 1))

    def test_collects_problems_across_rows_and_tables(self):
        text = """## Traits
| trait | meaning |
| --- | --- |
| code | Coding |
| code | |
| Bad_trait | Bad identifier |

## Executors
| executor | good_for | avoid_for | cost | note |
| --- | --- | --- | --- | --- |
| pi::high | code, abc | code, def | expensive | - |
| pi:valid:high | - | - | low | - |
| pi:valid:high | - | - | low | - |
"""
        with self.assertRaises(GuideError) as raised:
            parse(text)
        problems = raised.exception.problems
        self.assertEqual(len(problems), 9)
        for fragment in ("duplicate trait", "meaning must not be empty", "invalid trait identifier",
                         "invalid executor key", "unknown trait 'abc'", "unknown trait 'def'",
                         "good_for and avoid_for overlap: code", "invalid cost", "duplicate executor"):
            self.assertIn(fragment, str(raised.exception))

    def test_missing_sections_and_missing_table(self):
        with self.assertRaises(GuideError) as raised:
            parse("# Model guide\n\n### Traits\n\n## Executors\nProse only.\n")
        self.assertEqual(raised.exception.problems, (
            "missing ## Traits section",
            "## Executors: missing Markdown table",
        ))

    def test_digest_is_sha256_of_exact_utf8_including_prose_and_line_endings(self):
        guide = parse(GUIDE)
        self.assertEqual(guide.digest, "sha256:" + hashlib.sha256(GUIDE.encode("utf-8")).hexdigest())
        self.assertEqual(parse(GUIDE).digest, guide.digest)
        self.assertNotEqual(parse(GUIDE + "More prose.\n").digest, guide.digest)
        crlf = GUIDE.replace("\n", "\r\n")
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / "guide.md"
            path.write_bytes(crlf.encode("utf-8"))
            self.assertEqual(load(path), parse(crlf))
        self.assertNotEqual(guide.digest, parse(crlf).digest)

    def test_registry_coverage_in_both_directions(self):
        guide = parse(GUIDE)
        self.assertEqual(check_against(guide, iter([FAST, FAST, DEEP, PEER])), [])
        self.assertEqual(check_against(guide, iter([NEW, FAST, DEEP])), [
            f"missing guide row for registry executor {NEW!r}",
            f"guide executor {PEER!r} is not in the registry candidates",
        ])
        repeated = replace(guide, executors=guide.executors + (guide.executors[0],))
        self.assertEqual(check_against(repeated, (FAST, DEEP, PEER)), [f"duplicate guide rows for executor {FAST!r}"])


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.guide = parse(GUIDE)
        self.candidates = [FAST, PEER, DEEP]
        self.allowed = dict.fromkeys(self.candidates, "allow")

    def test_highest_score_beats_lower_cost_and_candidate_order(self):
        result = select(self.guide, candidates=self.candidates,
                        traits=iter(["reasoning", "security", "long-context", "reasoning"]), decisions=self.allowed)
        self.assertEqual((result.executor, result.action, result.score), (DEEP, "use", 3))
        self.assertEqual(result.matched, ("long-context", "reasoning", "security"))
        self.assertEqual(result.avoided, ())
        self.assertEqual(result.reason, "Best fit among allowed candidates (score 3, cost high).")

    def test_ties_use_lower_cost_then_candidate_order(self):
        for order in ([DEEP, PEER, FAST], [DEEP, FAST, PEER]):
            with self.subTest(order=order):
                result = select(self.guide, candidates=order, traits=["reasoning"], decisions=self.allowed)
                self.assertEqual((result.executor, result.score), (order[1], 1))

    def test_avoid_trait_subtracts_two_and_is_retained_as_evidence(self):
        result = select(self.guide, candidates=[FAST, PEER], traits=["long-context", "reasoning"],
                        decisions=self.allowed)
        self.assertEqual(result.executor, PEER)
        result = select(self.guide, candidates=[FAST], traits=["long-context", "reasoning"], decisions=self.allowed)
        self.assertEqual((result.score, result.matched, result.avoided), (-1, ("reasoning",), ("long-context",)))

    def test_only_allow_is_usable_even_if_other_candidates_score_higher(self):
        for blocked in ("wait", "reroute", "unknown", None):
            with self.subTest(blocked=blocked):
                decisions = {FAST: "allow"}
                if blocked is not None:
                    decisions[DEEP] = blocked
                result = select(self.guide, candidates=self.candidates, traits=["long-context"], decisions=decisions)
                self.assertEqual((result.executor, result.action), (FAST, "use"))

    def test_no_allow_waits_for_best_fit_without_promoting_unknown(self):
        result = select(self.guide, candidates=self.candidates, traits=["long-context"],
                        decisions={FAST: "wait", PEER: "reroute", DEEP: "unknown"})
        self.assertEqual((result.executor, result.action, result.score), (DEEP, "wait", 1))
        self.assertEqual(result.reason, "No candidate is allowed; best fit for recheck (score 1, cost high).")
        result = select(self.guide, candidates=[DEEP, PEER, FAST], traits=[], decisions={})
        self.assertEqual((result.executor, result.action), (PEER, "wait"))

    def test_unknown_traits_and_missing_candidate_rows_are_rejected(self):
        with self.assertRaises(GuideError) as raised:
            select(self.guide, candidates=[FAST, NEW], traits=["unknown-b", "unknown-a"], decisions=self.allowed)
        self.assertEqual(raised.exception.problems, (
            "unknown task trait 'unknown-a'",
            "unknown task trait 'unknown-b'",
            f"missing guide row for candidate {NEW!r}",
        ))
        with self.assertRaisesRegex(GuideError, "no executor candidates"):
            select(self.guide, candidates=[], traits=[], decisions=self.allowed)
