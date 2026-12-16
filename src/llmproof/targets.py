"""Finds the functions a diff changed, and the facts needed to call them."""

from __future__ import annotations

import ast
import copy
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import gitdiff
from ._harness import used_as

_TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$")
_TEST_DIR = re.compile(r"(^|/)(tests?|testing)/")
_SKIP_DECORATORS = {"overload", "abstractmethod", "setter", "getter", "deleter"}  # a property is read: obj.total
# Methods a class always has, its own or inherited: one it now defines itself is compared with the one it inherited.
# From SWE-bench (sympy-20801): BooleanFalse gained __eq__, and with it lost the hash Basic gave it.
_INHERITED = {"__eq__", "__ne__", "__hash__", "__lt__", "__le__", "__gt__", "__ge__", "__bool__", "__len__",
              "__contains__"}
_SKIP_NAMES = {"__del__", "__init_subclass__", "__class_getitem__", "__set_name__", "__getattr__",
               "__getattribute__", "__setattr__", "__delattr__"}


def is_test_file(rel: str) -> bool:
    return bool(_TEST_FILE.search(rel) or _TEST_DIR.search(rel))


@dataclass
class Target:
    rel: str  # repo-relative file
    module: str  # import name, e.g. "shop.pricing"
    import_root: str  # repo-relative folder that goes on sys.path ("" for the repo root)
    qualname: str  # "bulk_price" or "Cart.total"
    lineno: int
    end_lineno: int
    changed: set[int] = field(default_factory=set)  # changed lines inside the function
    consts: dict = field(default_factory=dict)  # literals from both versions, used as edge-case inputs
    in_base: bool = False  # the function also exists at the base commit
    base_rel: str | None = None
    reason: str = "changed"
    used_as: dict = field(default_factory=dict)  # what the old version's code does with each parameter (used_as)

    @property
    def name(self) -> str:
        """For people: shop.pricing.bulk_price."""
        return f"{self.module}.{self.qualname}"

    @property
    def key(self) -> str:
        """For llmproof's own bookkeeping: unique even when two files share a module name
        (scripts/tool.py and tools/tool.py are both the module "tool")."""
        return f"{self.rel}::{self.qualname}"


def functions_in(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Module-level functions and methods of module-level classes, as (qualname, node)."""
    out: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((f"{node.name}.{item.name}", item))
    return out


def _decorator_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _skip(qualname: str, node) -> bool:
    if qualname.split(".")[-1] in _SKIP_NAMES:
        return True
    return any(_decorator_name(d) in _SKIP_DECORATORS for d in node.decorator_list)


def _relative_depth(path: Path) -> int:
    """How many package levels the file's relative imports climb: ``from ..models import x`` climbs 2."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return 0
    return max((node.level for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)), default=0)


def module_name(tree_root: Path, rel: str) -> tuple[str, str]:
    """(import name, import root) for a repo-relative file, following __init__.py files upwards, and on
    into folders without one (namespace packages) as far as the file's own relative imports climb."""
    parts = rel.split("/")
    dirs, stem = parts[:-1], parts[-1][:-3]
    i = len(dirs)
    while i > 0 and (tree_root.joinpath(*dirs[:i]) / "__init__.py").is_file():
        i -= 1
    need = _relative_depth(tree_root / rel)
    while i > 0 and len(dirs) - i < need and dirs[i - 1].isidentifier():
        i -= 1
    name = ".".join(dirs[i:] + ([] if stem == "__init__" else [stem]))
    return name, "/".join(dirs[:i])


def _docstring(node):
    body = getattr(node, "body", None)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        return body[0].value
    return None


def constants(node) -> dict:
    """Numbers and short strings in a function: boundaries worth trying as inputs."""
    found: dict[str, list] = {"int": [], "float": [], "str": []}
    if node is None:
        return found
    doc = _docstring(node)
    for n in ast.walk(node):
        if n is doc:
            continue
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Constant):
            value = n.operand.value
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            value = -value
        elif isinstance(n, ast.Constant):
            value = n.value
        else:
            continue
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, int) and abs(value) < 10**12:
            found["int"].append(value)
        elif isinstance(value, float) and math.isfinite(value):
            found["float"].append(value)
        elif isinstance(value, str) and 0 < len(value) <= 40 and "\n" not in value:
            found["str"].append(value)
    return {k: list(dict.fromkeys(v))[:12] for k, v in found.items()}


def _merge(a: dict, b: dict | None) -> dict:
    if not b:
        return a
    return {k: list(dict.fromkeys(a.get(k, []) + b.get(k, [])))[:16] for k in ("int", "float", "str")}


def _code(node) -> str:
    """The function's code without its docstring, for spotting docstring- or comment-only edits."""
    clone = copy.deepcopy(node)
    if _docstring(clone) is not None:
        clone.body = clone.body[1:] or [ast.Pass()]
    return ast.dump(clone)


def _changed_module_names(tree: ast.Module, lines: set[int]) -> set[str]:
    """Names bound by module-level statements on changed lines (constants, imports)."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        if not any(node.lineno <= line <= end for line in lines):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return names


def _used_in(node) -> dict:
    """{parameter: what the function's code does with it} ("float", "str", ...), for those its code says one thing
    about (_harness.used_as)."""
    if node is None:
        return {}
    args = node.args
    found = {a.arg: used_as(node, a.arg) for a in args.posonlyargs + args.args + args.kwonlyargs}
    return {name: kind for name, kind in found.items() if kind}


def _class_attributes(tree: ast.Module | None) -> dict[str, dict[str, str]]:
    """{class: {attribute: what its class body sets it to}} for the classes a module defines."""
    found: dict[str, dict[str, str]] = {}
    for node in tree.body if tree is not None else []:
        if isinstance(node, ast.ClassDef):
            body: dict[str, str] = {}
            for item in node.body:
                if isinstance(item, (ast.Assign, ast.AnnAssign)) and (item.value is not None):
                    for target in item.targets if isinstance(item, ast.Assign) else [item.target]:
                        if isinstance(target, ast.Name):
                            body[target.id] = ast.dump(item.value)
            found[node.name] = body
    return found


def _changed_class_attributes(old: ast.Module | None, new: ast.Module) -> dict[str, set[str]]:
    """{class: the attributes its body sets that the change added, removed or set to something else}, for each class
    both versions define. From SWE-bench (sympy-22456): the change removed String's not_in_args, and changed no
    function, so nothing was checked."""
    before, after = _class_attributes(old), _class_attributes(new)
    changed = {}
    for cls in before.keys() & after.keys():
        names = {name for name in before[cls].keys() | after[cls].keys() if before[cls].get(name) != after[cls].get(name)}
        if names:
            changed[cls] = names
    return changed


def _readers(tree: ast.Module, cls: str, names: set[str]) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """(cls.method, the class that defines it, its code) for each method that reads one of ``names`` through an object
    (self.not_in_args, cls.not_in_args): the class's own, and those it inherits from classes the module defines."""
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    lineage, queue = [], [cls]
    while queue:
        name = queue.pop(0)
        if name in classes and name not in lineage:
            lineage.append(name)
            queue += [b.id if isinstance(b, ast.Name) else b.attr for b in classes[name].bases
                      if isinstance(b, (ast.Name, ast.Attribute))]
    found, seen = [], set()
    for owner in lineage:  # the class first: its own method hides one of the same name further up
        for item in classes[owner].body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name not in seen:
                seen.add(item.name)
                if any(isinstance(n, ast.Attribute) and n.attr in names for n in ast.walk(item)):
                    found.append((f"{cls}.{item.name}", owner, item))
    return found


def _uses(node, names: set[str]) -> str | None:
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id in names:
            return n.id
    return None


def _touches(node, lines: set[int]) -> bool:
    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
    return any(start <= line <= (node.end_lineno or node.lineno) for line in lines)


def changed_tests(root: Path, changes: list[gitdiff.ChangedFile]) -> list[str]:
    """pytest ids of the test functions the diff added or changed (parametrised ids start with these)."""
    found = []
    for change in changes:
        name = change.path.rsplit("/", 1)[-1]
        if not (name.startswith("test_") or name.endswith("_test.py")):
            continue  # helpers and conftest.py are not test modules
        try:
            tree = ast.parse((root / change.path).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        touched = change.lines | change.deletions
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                if _touches(node, touched):
                    found.append(f"{change.path}::{node.name}")
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test") \
                            and _touches(item, touched):
                        found.append(f"{change.path}::{node.name}::{item.name}")
    return found


def top_level_names(tree: ast.Module) -> dict[str, str]:
    """Functions and classes defined at module level: {name: 'def' | 'async def' | 'class'}."""
    kinds = {ast.FunctionDef: "def", ast.AsyncFunctionDef: "async def", ast.ClassDef: "class"}
    return {node.name: kinds[type(node)] for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def find_targets(root: Path, changes: list[gitdiff.ChangedFile], base_sha: str) -> tuple[list[Target], list[str]]:
    """Changed functions in changed, non-test Python files, plus notes about anything skipped."""
    found: list[Target] = []
    notes: list[str] = []
    for change in changes:
        if is_test_file(change.path):
            continue
        try:
            tree = ast.parse((root / change.path).read_text(encoding="utf-8"), filename=change.path)
        except SyntaxError as exc:
            notes.append(f"{change.path} does not parse (line {exc.lineno}: {exc.msg}), so it was not checked")
            continue
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"could not read {change.path}: {exc}")
            continue
        module, import_root = module_name(root, change.path)
        if not module:
            continue
        old_funcs: dict = {}
        old_classes: set[str] = set()
        old_tree = None
        if change.old_path:
            try:
                old_tree = ast.parse(gitdiff.show(root, base_sha, change.old_path))
                old_funcs = dict(functions_in(old_tree))
                old_classes = {node.name for node in old_tree.body if isinstance(node, ast.ClassDef)}
            except (gitdiff.GitError, SyntaxError, ValueError):
                old_funcs, old_tree = {}, None
        module_names = _changed_module_names(tree, change.lines | change.deletions)
        for qualname, node in functions_in(tree):
            if _skip(qualname, node):
                continue
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            end = node.end_lineno or node.lineno
            changed = {line for line in change.lines if start <= line <= end}
            touched = bool(changed) or any(start <= line <= end for line in change.deletions)
            old = old_funcs.get(qualname)
            reason = "changed"
            if touched and old is not None and _code(old) == _code(node):
                continue  # only a docstring or comments changed
            if not touched:
                used = _uses(node, module_names) if module_names else None
                if used is None:
                    continue
                reason = f"uses {used}, which changed"
            cls, _, name = qualname.rpartition(".")
            inherited = old is None and cls in old_classes and name in _INHERITED  # the class had one, from a base
            found.append(Target(change.path, module, import_root, qualname, start, end, changed,
                                _merge(constants(node), constants(old) if old is not None else None),
                                in_base=old is not None or inherited,
                                base_rel=change.old_path if old is not None or inherited else None,
                                reason=reason, used_as=_used_in(old)))
        listed = {t.qualname for t in found if t.rel == change.path}
        for cls, names in sorted(_changed_class_attributes(old_tree, tree).items()):
            for qualname, owner, node in _readers(tree, cls, names):
                if qualname in listed or _skip(qualname, node):
                    continue
                listed.add(qualname)
                old = old_funcs.get(f"{owner}.{node.name}")  # where the class finds it: its own, or a base's
                read = sorted(n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute) and n.attr in names)[0]
                start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                found.append(Target(change.path, module, import_root, qualname, start, node.end_lineno or node.lineno,
                                    set(), _merge(constants(node), constants(old) if old is not None else None),
                                    in_base=cls in old_classes and old is not None,
                                    base_rel=change.old_path if cls in old_classes and old is not None else None,
                                    reason=f"reads {cls}.{read}, which changed", used_as=_used_in(old)))
    return found, notes
