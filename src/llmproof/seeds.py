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
from .targets import Target, functions_in, is_test_file, module_name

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


def is_call(node: ast.AST, qualname: str) -> bool:
    """Whether test code calls a function here, as far as its name says: "bulk_price", or "Cart.total" on some object."""
    if not isinstance(node, ast.Call):
        return False
    cls, _, name = qualname.rpartition(".")
    func = node.func
    if name in ("__init__", "__new__"):  # both run when the class is called: Point(1, 2)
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


def test_files(root: Path, also: str = "", limit: int = _MAX_FILES) -> list[str]:
    """Repo-relative paths of the project's test modules (tracked or new, never ignored ones), and of
    files named ``also`` (such as conftest.py): the first ``limit`` by name."""
    try:
        listed = gitdiff.git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py").splitlines()
    except gitdiff.GitError:
        return []

    def wanted(rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return name.startswith("test_") or name.endswith("_test.py") or (bool(also) and name == also)

    return [rel for rel in listed if wanted(rel) and not rel.startswith(".llmproof/")][:limit]


def source_files(root: Path, limit: int = 20000) -> list[str]:
    """Repo-relative paths of the project's Python modules other than tests (tracked or new, never ignored ones)."""
    try:
        listed = gitdiff.git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py")
    except gitdiff.GitError:
        return []
    return [rel for rel in listed.split("\0") if rel and not is_test_file(rel) and not rel.startswith(".llmproof/")
            and "site-packages/" not in rel][:limit]


def from_tests(root: Path, targets: list[Target]) -> dict[str, list]:
    """{function: [seed, ...]}: literal calls to each changed function found in the project's tests."""
    wanted = {t.key: t for t in targets}
    words = {t.qualname.split(".")[0] if t.qualname.endswith(("__init__", "__new__")) else t.qualname.rpartition(".")[2]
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
                if is_call(node, target.qualname):
                    seed = _seed(node)
                    if seed is not None and seed not in found.setdefault(name, []) and \
                            len(found[name]) < _PER_FUNCTION:
                        found[name].append(seed)
    return found


# Names in annotations that are never a class of yours.
_TYPING = {"Optional", "Union", "List", "Dict", "Set", "Tuple", "Any", "Callable", "Iterable", "Iterator", "Sequence",
           "Mapping", "Literal", "Type", "Annotated", "None", "Self", "FrozenSet", "Generator", "Awaitable"}


def _class_names(annotation) -> set[str]:
    """The capitalised names an annotation mentions, as written: ``Optional["Registry"]`` -> {"Registry"}."""
    names = set()
    for node in ast.walk(annotation):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                names |= _class_names(ast.parse(node.value, mode="eval"))
            except SyntaxError:
                continue
        elif isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            if name[:1].isupper() and name not in _TYPING:
                names.add(name)
    return names


def _wanted(root: Path, targets: list[Target]) -> set[str]:
    """The classes the changed functions take: their parameters' annotations, and for a method its class."""
    names: set[str] = set()
    for rel in {t.rel for t in targets}:
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        functions = dict(functions_in(tree))
        for t in targets:
            fn = functions.get(t.qualname) if t.rel == rel else None
            if fn is None:
                continue
            args = fn.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
                if arg.annotation is not None:
                    names |= _class_names(arg.annotation)
            if "." in t.qualname:
                names.add(t.qualname.split(".")[0])
    return names


def makers(root: Path, targets: list[Target]) -> dict[str, list]:
    """{class name: [maker, ...]}: how the project itself makes the objects the changed functions take,
    for the harness to use where it can't build one from type hints alone (see _harness.MAKERS).
    Read from the syntax tree, never run: calls to the class with literal arguments in your tests and
    conftest.py files, and functions in your modules that take nothing and say they return one."""
    wanted = _wanted(root, targets)
    found: dict[str, list] = {}

    def add(name: str, maker: dict) -> None:
        if maker not in found.setdefault(name, []) and len(found[name]) < _PER_FUNCTION:
            found[name].append(maker)

    if not wanted:
        return found
    roots = {t.import_root for t in targets}
    for rel in test_files(root, "conftest.py"):
        tree = parse(root / rel, wanted)
        for node in ast.walk(tree) if tree is not None else ():
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else \
                    node.func.attr if isinstance(node.func, ast.Attribute) else None
                seed = _seed(node) if name is not None and name in wanted else None
                if name is not None and seed is not None:
                    add(name, seed)
    try:
        listed = gitdiff.git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py").splitlines()
    except gitdiff.GitError:
        listed = []
    for rel in listed[:_MAX_FILES * 5]:
        if rel.startswith(".llmproof/") or rel.rsplit("/", 1)[-1].startswith("test_"):
            continue
        tree = parse(root / rel, wanted)
        if tree is None:
            continue
        module, import_root = module_name(root, rel)
        if import_root not in roots:
            continue  # the harness and the tests llmproof writes couldn't import it
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef) or fn.returns is None or fn.name.startswith("_"):
                continue
            args = fn.args
            if len(args.args) + len(args.posonlyargs) > len(args.defaults) or \
                    any(d is None for d in args.kw_defaults):
                continue  # it needs arguments
            for name in _class_names(fn.returns) & wanted:
                add(name, {"call": [module, fn.name]})
    return found


def parse(path: Path, words: set[str]):
    """The syntax tree of a file that mentions one of ``words``, or None."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if len(text) > _MAX_BYTES or not any(word in text for word in words):
        return None
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None
