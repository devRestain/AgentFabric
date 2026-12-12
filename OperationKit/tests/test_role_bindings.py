import hashlib
import os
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
PF_BINDINGS = f'''{{"version": 1, "roles": {{
    "build_review": ["{REVIEW}"],
    "build_implement": ["{FAST}", "{DEEP}"]
}}}}
'''
PF_ROLES = {"build_implement", "build_review"}
PF_ADMITTED = {FAST, DEEP, REVIEW}
PF_GUIDE = parse(f"""## Traits
| trait | meaning |
| --- | --- |
| code | Coding work |

## Executors
| executor | good_for | avoid_for | cost | note |
| --- | --- | --- | --- | --- |
| {FAST} | code | - | low | - |
| {DEEP} | code | - | medium | - |
| {REVIEW} | - | - | high | - |
""")


class BindingsTest(unittest.TestCase):
    def test_productforge_model_roles_resolve_in_default_first_order(self):
        bindings = parse_bindings(PF_BINDINGS)
        self.assertEqual(check_bindings(bindings, roles=iter(PF_ROLES), admitted=iter(PF_ADMITTED), guide=PF_GUIDE), [])
        self.assertEqual(resolve(bindings, "build_implement"), (FAST, DEEP))
        self.assertEqual(resolve(bindings, "build_review"), (REVIEW,))
        for non_model_role in ("spec_method", "spec_feature_loop"):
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
        parsed = parse_bindings(PF_BINDINGS)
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
        unprofiled = "claude:opus-5.5:high"
        bindings = Bindings({"build_implement": ("bad", FAST, FAST, unprofiled), "spec_method": (REVIEW,)}, "unused")
        problems = check_bindings(bindings, roles=PF_ROLES, admitted={FAST, unprofiled}, guide=PF_GUIDE)
        self.assertEqual(problems, [
            "role 'build_implement'[0]: invalid executor key 'bad'; expected <harness>:<model>:<effort>",
            f"role 'build_implement': duplicate executor {FAST!r}",
            f"role 'build_implement': executor {unprofiled!r} is not profiled in the guide",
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

    def rebind(self, role, refs):
        return rebind(self.path, role, refs, roles=PF_ROLES, admitted=PF_ADMITTED, guide=PF_GUIDE)

    def test_replace_atomically_with_canonical_bytes_and_keep_before_snapshot(self):
        expected = f'{{"roles":{{"build_implement":["{DEEP}","{FAST}"],"build_review":["{REVIEW}"]}},"version":1}}'.encode()
        real_replace = os.replace

        def replace(source, target):
            self.assertEqual(source.parent, self.path.parent)
            self.assertNotEqual(source, target)
            self.assertEqual(target, self.path)
            self.assertEqual(target.read_text(encoding="utf-8"), PF_BINDINGS)
            self.assertEqual(source.read_bytes(), expected)
            real_replace(source, target)

        with patch("operationkit.models.os.replace", side_effect=replace) as replace_call:
            before, after = self.rebind("build_implement", [DEEP, FAST])
        replace_call.assert_called_once()
        self.assertEqual(before, parse_bindings(PF_BINDINGS))
        self.assertEqual(after, load_bindings(str(self.path)))
        self.assertEqual(resolve(before, "build_implement"), (FAST, DEEP))
        self.assertEqual(resolve(after, "build_implement"), (DEEP, FAST))
        self.assertEqual(self.path.read_bytes(), expected)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_invalid_rebind_does_not_write(self):
        cases = (
            ("spec_feature_loop", [FAST], "unknown model role"),
            ("build_implement", [FAST, FAST], "duplicate executor"),
            ("build_implement", [], "non-empty executor list"),
            ("build_implement", FAST, "non-empty executor list"),
            ("build_review", ["pi:unlisted:low"], "not admitted"),
        )
        with patch("operationkit.models.tempfile.NamedTemporaryFile") as create_temp:
            for role, refs, problem in cases:
                with self.subTest(role=role, refs=refs), self.assertRaisesRegex(BindingsError, problem):
                    self.rebind(role, refs)
            create_temp.assert_not_called()
        self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)

    def test_checks_entire_result_and_can_fill_a_missing_role(self):
        self.path.write_text(f'{{"version":1,"roles":{{"build_implement":["{FAST}"]}}}}', encoding="utf-8")
        with self.assertRaisesRegex(BindingsError, "unbound model role 'build_review'"):
            self.rebind("build_implement", [DEEP])
        before, after = self.rebind("build_review", [REVIEW])
        self.assertNotIn("build_review", before.roles)
        self.assertEqual(resolve(after, "build_review"), (REVIEW,))

    def test_failed_replace_leaves_original_and_cleans_up_temp_file(self):
        with patch("operationkit.models.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                self.rebind("build_implement", [DEEP])
        self.assertEqual(self.path.read_text(encoding="utf-8"), PF_BINDINGS)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
