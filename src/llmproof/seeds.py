"""Inputs taken from the project's own tests: calls to a changed function with literal arguments.

``bulk_price(2.0, 20)`` in a test becomes an input llmproof tries first, after a
typical call. Only literals are taken (numbers, strings, bytes, None, and lists,
tuples, sets and dicts of them), read with ``ast.literal_eval``, which builds
values without running any code. The harness then drops any seed that does not
match the function's type hints, so a seed can never fake a "crash on a valid input".
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from . import gitdiff
from .targets import Target

_PER_FUNCTION = 20
_MAX_FILES = 400
_MAX_BYTES = 400_000


def recipe(value):
    """The harness's JSON form of a literal value, or None if it is not one llmproof can write down."""
    if value is None or isinstance(value, bool):
        return {"v": value}
    if isinstance(value, str):
        return {"v": value} if len(value) <= 2000 else None
    if isinstance(value, int):
        return {"v": value}
    if isinstance(value, float):
        return {"f": repr(value)}
    if isinstance(value, bytes):
        return {"b": value.hex()}
    if isinstance(value, (list, tuple, set)):
        items = [recipe(v) for v in value]
        if any(i is None for i in items):
            return None
        if isinstance(value, set):
            return {"s": sorted(items, key=lambda r: json.dumps(r, sort_keys=True))}
        return {"l" if isinstance(value, list) else "t": items}
    if isinstance(value, dict):
        pairs = [[recipe(k), recipe(v)] for k, v in value.items()]
        return None if any(k is None or v is None for k, v in pairs) else {"d": pairs}
    return None


def _literal(node):
    try:
        return recipe(ast.literal_eval(node))
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None


def _matches(call: ast.Call, target: Target) -> bool:
    cls, _, name = target.qualname.rpartition(".")
    func = call.func
    if name == "__init__":
        name, cls = cls, ""
    if isinstance(func, ast.Name):
        return func.id == name and not cls
    if isinstance(func, ast.Attribute) and func.attr == name:
        return not cls or not isinstance(func.value, ast.Name) or func.value.id == cls or func.value.id[:1].islower()
    return False


def _seed(call: ast.Call) -> dict | None:
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None
    args = [_literal(a) for a in call.args]
    kwargs = {k.arg: _literal(k.value) for k in call.keywords}
    if any(a is None for a in args) or any(v is None for v in kwargs.values()):
        return None
    return {"args": args, "kwargs": kwargs}


def test_files(root: Path, also: str = "") -> list[str]:
    """Repo-relative paths of the project's test modules (tracked or new, never ignored ones), and of
    files named ``also`` (such as conftest.py)."""
    try:
        listed = gitdiff.git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py").splitlines()
    except gitdiff.GitError:
        return []

    def wanted(rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return name.startswith("test_") or name.endswith("_test.py") or (bool(also) and name == also)

    return [rel for rel in listed if wanted(rel) and not rel.startswith(".llmproof/")][:_MAX_FILES]


def from_tests(root: Path, targets: list[Target]) -> dict[str, list]:
    """{function: [seed, ...]}: literal calls to each changed function found in the project's tests."""
    wanted = {t.name: t for t in targets}
    words = {t.qualname.rpartition(".")[2] if not t.qualname.endswith("__init__") else t.qualname.split(".")[0]
             for t in targets}
    found: dict[str, list] = {}
    for path in (root / rel for rel in test_files(root)):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if len(text) > _MAX_BYTES or not any(word in text for word in words):
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for name, target in wanted.items():
                if _matches(node, target):
                    seed = _seed(node)
                    if seed is not None and seed not in found.setdefault(name, []) and \
                            len(found[name]) < _PER_FUNCTION:
                        found[name].append(seed)
    return found
