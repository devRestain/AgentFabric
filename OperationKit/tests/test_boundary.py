"""Only graphrun and its tests may import Temporal and LangGraph.

The v3 work tests and graphrun tests may also import sibling stdlib fixtures
and the v2 oracle from test_work and test_work_v3.
"""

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
        for path in python_files():
            allowed = sys.stdlib_module_names | {"operationkit"}
            if path == SRC_ROOT / "graphrun.py" or path.is_relative_to(TESTS_ROOT / "graphrun"):
                allowed |= {"langgraph", "temporalio"}
            if path == TESTS_ROOT / "test_work_v3.py" or path.is_relative_to(TESTS_ROOT / "graphrun"):
                allowed |= {"test_work", "test_work_v3"}  # shared stdlib fixtures and the v2 oracle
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

    def test_core_library_does_not_load_optional_graphrun(self):
        for path in SRC_ROOT.rglob("*.py"):
            if path == SRC_ROOT / "graphrun.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imports = [f"{node.module or ''}.{alias.name}" for alias in node.names]
                else:
                    continue
                with self.subTest(file=path.relative_to(ROOT).as_posix()):
                    self.assertFalse(any("graphrun" in name.split(".") for name in imports))

    def test_all_python_files_compile_cleanly(self):
        for path in python_files():
            with self.subTest(file=path.relative_to(ROOT).as_posix()):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    unittest.main()
