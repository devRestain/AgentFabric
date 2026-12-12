import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from operationkit.models import (
    Bindings, BindingsError, check_bindings, load_bindings, parse, parse_bindings, rebind, resolve,
)


FAST = "antigravity:neon:medium"
DEEP = "pi:gpt-6.2-sol:high"
REVIEW = "claude:sonnet-5.5:high"
OPUS = "claude:opus-5.5:high"

# ProductForge's model roles and executor order, without deterministic,
# composite and API roles. The guide only profiles BUILD candidates.
PF_ENTRIES = {
    "spec_draft_full": ["antigravity:neon:xhigh"],
    "spec_feature_fixer": [DEEP],
    "spec_issue_review": [REVIEW],
    "spec_macro_review": [OPUS],
    "build_implement": ["antigravity:hydrogen:high", FAST, DEEP, "antigravity:neon:xhigh", "pi:gpt-6.2-sol:xhigh"],
    "build_manager": [DEEP],
    "build_integrate": [DEEP],
    "build_review": [REVIEW, "claude:sonnet-5.5:xhigh"],
    "build_eval": [OPUS],
}
PF_BINDINGS = json.dumps({"version": 1, "roles": PF_ENTRIES})
PF_ROLES = set(PF_ENTRIES)
PF_ADMITTED = {ref for refs in PF_ENTRIES.values() for ref in refs}
PF_GUIDE_ROLES = {"build_implement", "build_review"}
PF_GUIDE = parse("""## Traits
| trait | meaning |
| --- | --- |
| code | Coding work |

## Executors
| executor | good_for | avoid_for | cost | note |
| --- | --- | --- | --- | --- |
""" + "\n".join(f"| {ref} | code | - | medium | - |"
                for role in sorted(PF_GUIDE_ROLES) for ref in PF_ENTRIES[role]))


class BindingsTest(unittest.TestCase):
    def test_productforge_model_roles_resolve_in_default_first_order(self):
        bindings = parse_bindings(PF_BINDINGS)
        self.assertEqual(check_bindings(
            bindings, roles=iter(PF_ROLES), admitted=iter(PF_ADMITTED), guide=PF_GUIDE,
            guide_roles=iter(PF_GUIDE_ROLES),
        ), [])
        self.assertEqual(check_bindings(bindings, roles=PF_ROLES, admitted=PF_ADMITTED, guide=PF_GUIDE), [
            f"role 'spec_macro_review': executor {OPUS!r} is not profiled in the guide",
            f"role 'build_eval': executor {OPUS!r} is not profiled in the guide",
        ])
        self.assertEqual(check_bindings(
            bindings, roles=PF_ROLES, admitted=PF_ADMITTED, guide=PF_GUIDE, guide_roles=["build_implemnt"],
        ), ["guide role 'build_implemnt' is not bound"])
        self.assertEqual(resolve(bindings, "build_implement"), tuple(PF_ENTRIES["build_implement"]))
        self.assertEqual(resolve(bindings, "build_review"), tuple(PF_ENTRIES["build_review"]))
        self.assertEqual(resolve(bindings, "build_eval"), (OPUS,))
        for non_model_role in ("spec_method", "spec_feature_loop", "system1"):
            with self.assertRaises(KeyError):
                resolve(bindings, non_model_role)
        with self.assertRaises(TypeError):
            bindings.roles["build_implement"] = (DEEP,)

    def test_knowledgeos_single_bindings_without_a_guide(self):
        sol = "hermes:openai-codex/gpt-6.1-sol:high"
        terra = "hermes:openai-codex/gpt-6.1-terra:high"
        bindings = parse_bindings(f'''{{"version": 1, "roles": {{
            "director": ["{sol}"], "classifier": ["{terra}"], "linker": ["{terra}"]
        }}}}''')
        self.assertEqual(check_bindings(bindings, roles={"director", "classifier", "linker"}, admitted={sol, terra}), [])
        self.assertEqual(resolve(bindings, "director"), (sol,))
        self.assertEqual(resolve(bindings, "classifier"), (terra,))

    def test_digest_ignores_object_order_and_whitespace_but_not_executor_order(self):
        canonical = f'{{"roles":{{"build_implement":["{FAST}","{DEEP}"],"build_review":["{REVIEW}"]}},"version":1}}'
        parsed = parse_bindings(f'''{{"version": 1, "roles": {{
            "build_review": ["{REVIEW}"], "build_implement": ["{FAST}", "{DEEP}"]
        }}}}''')
        self.assertEqual(parsed, parse_bindings(canonical))
        self.assertEqual(parsed.digest, "sha256:" + hashlib.sha256(canonical.encode()).hexdigest())
        reordered = canonical.replace(f'"{FAST}","{DEEP}"', f'"{DEEP}","{FAST}"')
        self.assertNotEqual(parsed.digest, parse_bindings(reordered).digest)

    def test_rejects_invalid_document_envelope(self):
        cases = {
            "{": "invalid bindings JSON",
            "[]": "must be a JSON object",
            '{"roles":{}}': "exactly the keys",
            '{"version":1,"roles":{},"extra":0}': "exactly the keys",
            '{"version":true,"roles":{}}': "integer 1",
            '{"version":1.0,"roles":{}}': "integer 1",
            '{"version":2,"roles":{}}': "integer 1",
            '{"version":1,"roles":[]}': "roles must be a JSON object",
            '{"version":1,"version":1,"roles":{}}': "duplicate JSON key 'version'",
        }
        for text, problem in cases.items():
            with self.subTest(text=text), self.assertRaisesRegex(BindingsError, problem):
                parse_bindings(text)
        self.assertEqual(check_bindings(parse_bindings('{"version":1,"roles":{}}'), roles=[], admitted=[]), [])

    def test_parse_reports_malformed_roles_references_and_duplicates(self):
        text = rf'''{{"version":1,"roles":{{
            "": ["{FAST}"], "empty": [], "not_a_list": "{FAST}",
            "duplicate": ["{FAST}", "{FAST}"],
            "bad": [false, "pi::high", "pi:two words:high", "pi:extra:colon:high", "pi:\uD800:high"],
            "duplicate_key": ["{FAST}"], "duplicate_key": ["{DEEP}"]
        }}}}'''
        with self.assertRaises(BindingsError) as raised:
            parse_bindings(text)
        problems = str(raised.exception)
        for fragment in ("duplicate JSON key 'duplicate_key'", "role '': invalid role name",
                         "role 'empty': expected a non-empty executor list",
                         "role 'not_a_list': expected a non-empty executor list", "duplicate executor"):
            self.assertIn(fragment, problems)
        self.assertEqual(problems.count("invalid executor key"), 5)

    def test_check_collects_grammar_and_operation_policy_problems(self):
        bindings = Bindings({"build_implement": ("bad", FAST, FAST, OPUS), "spec_method": (REVIEW,)}, "unused")
        problems = check_bindings(bindings, roles=PF_GUIDE_ROLES, admitted={FAST, OPUS}, guide=PF_GUIDE)
        self.assertEqual(problems, [
            "role 'build_implement'[0]: invalid executor key 'bad'; expected <harness>:<model>:<effort>",
            f"role 'build_implement': duplicate executor {FAST!r}",
            f"role 'build_implement': executor {OPUS!r} is not profiled in the guide",
            "role 'spec_method': unknown model role",
            f"role 'spec_method': executor {REVIEW!r} is not admitted",
            "unbound model role 'build_review'",
        ])


class RebindTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "role-bindings.json"
        self.path.write_text(PF_BINDINGS, encoding="utf-8")

    def rebind(self, updates, **policy):
        return rebind(self.path, updates, **({
            "roles": PF_ROLES, "admitted": PF_ADMITTED, "guide": PF_GUIDE, "guide_roles": PF_GUIDE_ROLES,
        } | policy))

    def test_replace_atomically_with_readable_json_and_keep_before_snapshot(self):
        self.path.chmod(0o640)
        updates = {"build_implement": [DEEP, FAST]}
        document = {"version": 1, "roles": PF_ENTRIES | updates}
        expected = (json.dumps(document, sort_keys=True, indent=2) + "\n").encode()
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        real_replace, real_fsync = os.replace, os.fsync
        events = []

        def fsync(fd):
            mode = os.fstat(fd).st_mode
            if stat.S_ISDIR(mode):
                events.append("dir sync")
                self.assertEqual(os.fstat(fd).st_ino, self.path.parent.stat().st_ino)
                self.assertEqual(self.path.read_bytes(), expected)
            else:
                events.append("file sync")
                self.assertEqual(stat.S_IMODE(mode), 0o640)
                self.assertEqual(os.fstat(fd).st_size, len(expected))
            real_fsync(fd)

        def replace(source, target):
            events.append("replace")
            self.assertEqual(source.parent, self.path.parent)
            self.assertNotEqual(source, target)
            self.assertEqual(target, self.path)
            self.assertEqual(target.read_text(encoding="utf-8"), PF_BINDINGS)
            self.assertEqual(source.read_bytes(), expected)
            real_replace(source, target)

        with (patch("operationkit.models.os.replace", side_effect=replace),
              patch("operationkit.models.os.fsync", side_effect=fsync)):
            before, after = self.rebind(updates)
        self.assertEqual(events, ["file sync", "replace", "dir sync"])
        self.assertEqual(before, parse_bindings(PF_BINDINGS))
        self.assertEqual(after, load_bindings(str(self.path)))
        self.assertEqual(after.digest, "sha256:" + hashlib.sha256(canonical).hexdigest())
        self.assertEqual(resolve(before, "build_implement"), tuple(PF_ENTRIES["build_implement"]))
        self.assertEqual(resolve(after, "build_implement"), (DEEP, FAST))
        self.assertEqual(self.path.read_bytes(), expected)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_invalid_rebind_does_not_write(self):
        cases = (
            ("spec_feature_loop", [FAST], "unknown model role"),
            ("build_implement", [FAST, FAST], "duplicate executor"),
            ("build_implement", [], "non-empty executor list"),
            ("build_implement", FAST, "non-empty executor list"),
            ("build_review", [OPUS], "not profiled"),
            ("build_eval", ["pi:unlisted:low"], "not admitted"),
        )
        with patch("operationkit.models.tempfile.NamedTemporaryFile") as create_temp:
            for role, refs, problem in cases:
                with self.subTest(role=role, refs=refs), self.assertRaisesRegex(BindingsError, problem):
                    self.rebind({role: refs})
            create_temp.assert_not_called()
        self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)

    def test_checks_entire_result_and_can_fill_a_missing_role(self):
        entries = PF_ENTRIES.copy()
        del entries["build_review"]
        self.path.write_text(json.dumps({"version": 1, "roles": entries}), encoding="utf-8")
        with self.assertRaisesRegex(BindingsError, "unbound model role 'build_review'"):
            self.rebind({"build_implement": [DEEP]})
        before, after = self.rebind({"build_review": [REVIEW]})
        self.assertNotIn("build_review", before.roles)
        self.assertEqual(resolve(after, "build_review"), (REVIEW,))

    def test_update_both_roles_sharing_a_retired_executor_in_one_replace(self):
        successor = "claude:opus-5.5:xhigh"
        admitted = PF_ADMITTED - {OPUS} | {successor}
        with self.assertRaisesRegex(BindingsError, "role 'build_eval': .*not admitted"):
            self.rebind({"spec_macro_review": [successor]}, admitted=admitted)
        self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)
        updates = {"spec_macro_review": [successor], "build_eval": [successor]}
        with patch("operationkit.models.os.replace", wraps=os.replace) as replace:
            before, after = self.rebind(updates, admitted=admitted)
        replace.assert_called_once()
        for role in updates:
            self.assertEqual(resolve(before, role), (OPUS,))
            self.assertEqual(resolve(after, role), (successor,))
        self.assertEqual(load_bindings(self.path), after)

    def test_operation_callback_checks_the_proposed_snapshot_before_any_write(self):
        def validate(bindings):
            self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)
            manager = resolve(bindings, "build_manager")
            evaluator = resolve(bindings, "build_eval")
            if len(manager) != 1 or len(evaluator) != 1:
                yield "build manager and evaluator each need exactly one executor"
            graph_executors = set(manager).union(resolve(bindings, "build_implement"), resolve(bindings, "build_review"))
            if not graph_executors.isdisjoint(evaluator):
                yield "build evaluator must be disjoint from manager and candidates"

        with patch("operationkit.models.tempfile.NamedTemporaryFile") as create_temp:
            with self.assertRaises(BindingsError) as raised:
                self.rebind({"build_manager": [DEEP, FAST], "build_eval": [FAST]}, validate=validate)
            create_temp.assert_not_called()
        self.assertEqual(raised.exception.problems, (
            "build manager and evaluator each need exactly one executor",
            "build evaluator must be disjoint from manager and candidates",
        ))
        self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)
        _, after = self.rebind({"build_review": [REVIEW]}, validate=validate)
        self.assertEqual(after, load_bindings(self.path))

    def test_rebind_preserves_a_symlink_and_replaces_its_target(self):
        target = self.path.parent / "config" / self.path.name
        target.parent.mkdir()
        self.path.rename(target)
        link = target.relative_to(self.path.parent)
        self.path.symlink_to(link)

        _, after = self.rebind({"build_implement": [FAST]})

        self.assertEqual(self.path.readlink(), link)
        self.assertEqual(load_bindings(target), after)
        self.assertEqual(resolve(after, "build_implement"), (FAST,))
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_invalid_utf8_and_deep_json_raise_bindings_error_without_writing(self):
        # The JSON decoder's stack limit can be higher than Python's recursion limit.
        depth = 100_000
        cases = ((b"\xff", "invalid bindings UTF-8"), (b"[" * depth + b"]" * depth, "invalid bindings JSON"))
        for data, problem in cases:
            with self.subTest(problem=problem):
                self.path.write_bytes(data)
                with self.assertRaisesRegex(BindingsError, problem):
                    load_bindings(self.path)
                with self.assertRaisesRegex(BindingsError, problem):
                    self.rebind({"build_implement": [FAST]})
                self.assertEqual(self.path.read_bytes(), data)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_file_sync_or_replace_leaves_original_and_cleans_up_temp_file(self):
        for operation in ("fsync", "replace"):
            with self.subTest(operation=operation), patch(f"operationkit.models.os.{operation}",
                                                         side_effect=OSError(f"{operation} failed")):
                with self.assertRaisesRegex(OSError, f"{operation} failed"):
                    self.rebind({"build_implement": [DEEP]})
            self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
