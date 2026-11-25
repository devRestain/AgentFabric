"""Verify OperationKit remains static, stdlib-only, and free of Operation or third-party imports."""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = ROOT / "src" / "operationkit"
TESTS_ROOT = ROOT / "tests"


def python_files() -> list[Path]:
    return sorted([*SRC_ROOT.rglob("*.py"), *TESTS_ROOT.rglob("*.py")])


class BoundaryTest(unittest.TestCase):
    def test_python_version_meets_contract(self):
        self.assertGreaterEqual(sys.version_info, (3, 12))

    def test_runtime_and_test_imports_are_stdlib_only(self):
        allowed = sys.stdlib_module_names | {"operationkit"}
        for path in python_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".", 1)[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module.split(".", 1)[0]]
                else:
                    continue
                for name in names:
                    with self.subTest(file=path.relative_to(ROOT).as_posix(), module=name):
                        self.assertIn(name, allowed)

    def test_all_python_files_compile_cleanly(self):
        for path in python_files():
            with self.subTest(file=path.relative_to(ROOT).as_posix()):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    unittest.main()
