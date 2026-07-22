"""No-assertion guard (docs/testing-strategy.md §5-C).

A cheap defense against vacuous tests: flag any ``test_*`` function that runs
code but asserts nothing — the classic failure where a test executes lines (and
lifts coverage) while proving nothing. Mutation testing (scripts/mutation_battery
.py) is the real backstop; this catches the obvious cases fast, in CI.

An "assertion" is: a bare ``assert``; a ``self.assert*`` / ``self.fail`` call; a
call to any helper whose name starts with ``assert`` (e.g. ``assert_invariant``);
or ``pytest.raises`` / ``pytest.warns``. A test that only sets up data with none
of these is reported. Exit 1 if any are found.

Run:  python scripts/check_test_assertions.py
"""

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "mutants", ".hypothesis", ".git", "node_modules", "staticfiles"}


def _is_assertion(node):
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        # self.assertEqual(...), self.fail(...), pytest.raises(...)
        if isinstance(func, ast.Attribute):
            name = func.attr
            if name.startswith("assert") or name in {"fail", "raises", "warns"}:
                return True
        # assert_something(...) as a bare name
        if isinstance(func, ast.Name) and func.id.startswith("assert"):
            return True
    return False


def _has_assertion(func_node):
    return any(_is_assertion(n) for n in ast.walk(func_node))


def _test_functions(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
            yield node


def iter_test_files():
    for path in REPO.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        name = path.name
        if name == "tests.py" or name.startswith("test_") or name.endswith("_tests.py"):
            yield path


def main():
    violations = []
    for path in iter_test_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for func in _test_functions(tree):
            if not _has_assertion(func):
                rel = path.relative_to(REPO)
                violations.append(f"{rel}:{func.lineno}: {func.name} has no assertion")
    if violations:
        print("No-assertion guard FAILED — these tests assert nothing:")
        for v in violations:
            print(f"  {v}")
        return 1
    print("No-assertion guard passed: every test function asserts something.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
