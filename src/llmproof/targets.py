"""Finds the functions a diff changed, and the facts needed to call them."""

from __future__ import annotations

import ast
import copy
import difflib
import math
import re
from collections.abc import Callable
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
    qualname: str  # "bulk_price" or "Cart.total"; "" for a module's own code, which no call runs (code_targets)
    lineno: int
    end_lineno: int
    changed: set[int] = field(default_factory=set)  # changed lines inside the function
    consts: dict = field(default_factory=dict)  # literals from both versions, used as edge-case inputs
    in_base: bool = False  # the function also exists at the base commit
    base_rel: str | None = None
    reason: str = "changed"
    used_as: dict = field(default_factory=dict)  # what the old version's code does with each parameter (used_as)
    vague: bool = False  # it has a parameter whose type hint says little of its values, or none (the old version, where there is one)
    shapes: dict = field(default_factory=dict)  # what its code reads of those (_harness.watch_reads, _shapes.agreed)
    fresh: list = field(default_factory=list)  # and the names that only the new version reads, which no input has
    renamed: dict = field(default_factory=dict)  # its parameters that have another name in the old version: {new name: old one} (_renamed)
    guessed: bool = False  # one of them is known by its place and its use alone: no type hint says that the two are the same
    # For a caller the change forgot (callers.py): what it uses that the change took away or altered, as "shop.total,
    # which the change removed"; the lines it does so on, which the search for inputs heads for; where else your code
    # does ("feeds.py:9"); whether the source alone says those lines break; and, where it doesn't, what the failure must
    # say to be put down to that ("total", for "'Cart' object has no attribute 'total'").
    uses: str = ""
    aim: set[int] = field(default_factory=set)
    also: list[str] = field(default_factory=list)
    certain: bool = False
    sign: str = ""

    @property
    def name(self) -> str:
        """For people: shop.pricing.bulk_price, or shop.pricing for a module's own code."""
        return f"{self.module}.{self.qualname}" if self.qualname else self.module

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


def _relative_depth(text: str) -> int:
    """How many package levels a file's relative imports climb: ``from ..models import x`` climbs 2."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return 0
    return max((node.level for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)), default=0)


def module_name(tree_root: Path, rel: str) -> tuple[str, str]:
    """(import name, import root) for a repo-relative file, following __init__.py files upwards, and on
    into folders without one (namespace packages) as far as the file's own relative imports climb."""
    try:
        text = (tree_root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""
    return _module_name(rel, text, lambda file: (tree_root / file).is_file())


def _module_name(rel: str, text: str, exists: Callable[[str], bool]) -> tuple[str, str]:
    """module_name, for a file of this text, in a tree ``exists`` answers for."""
    parts = rel.split("/")
    dirs, stem = parts[:-1], parts[-1][:-3]
    i = len(dirs)
    while i > 0 and exists("/".join([*dirs[:i], "__init__.py"])):
        i -= 1
    need = _relative_depth(text)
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
    clone = copy.copy(node)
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


def _renamed(old, new) -> tuple[dict[str, str], bool]:
    """{new name: old name} of the parameters that a change gave another name: each at the place of the old one, with its type hint where
    both have one, in code that otherwise reads much alike. And whether for one of them no hint says so."""
    if old is None:
        return {}, False
    was, now = ([*node.args.posonlyargs, *node.args.args] for node in (old, new))
    theirs, ours = ({arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg)} for node in (old, new))
    given, left = ({arg.arg for arg in args[:len(args) - len(node.args.defaults)]} for args, node in ((now, new), (was, old)))
    pairs = [(one, two) for one, two in zip(was, now) if one.arg not in ours and two.arg not in theirs and (two.arg not in given or one.arg in left)
             and not (one.annotation and two.annotation and ast.dump(one.annotation) != ast.dump(two.annotation))]
    if not pairs:
        return {}, False
    before, after = (_words(node, {pair[side].arg: f"~{at}" for at, pair in enumerate(pairs)}) for side, node in enumerate((old, new)))
    if difflib.SequenceMatcher(None, before, after, autojunk=False).ratio() < 0.5:
        return {}, False
    return {two.arg: one.arg for one, two in pairs}, any(not (one.annotation and two.annotation) for one, two in pairs)


def _words(node, names: dict[str, str]) -> list[str]:
    """A function's code in words and signs, its docstring left out, and other words in the place of some names."""
    body = node.body[1:] if _docstring(node) is not None else node.body
    return [names.get(word, word) for item in body for word in re.findall(r"\w+|[^\w\s]", ast.unparse(item))]


_LOOSE = frozenset({"Any", "object", "dict", "Dict", "Mapping", "MutableMapping", "OrderedDict", "defaultdict", "list", "List", "tuple", "Tuple",
                    "set", "Set", "Sequence", "Iterable", "Iterator", "Collection"})


def _says_little(hint, loose: frozenset | set) -> bool:
    """Whether a type hint leaves open what a value holds: dict, list[Any], or a class that ``loose`` names. None says nothing."""
    if hint is None:
        return True
    if isinstance(hint, ast.Constant) and isinstance(hint.value, str):
        try:
            return _says_little(ast.parse(hint.value, mode="eval").body, loose)
        except (SyntaxError, ValueError):
            return False
    if isinstance(hint, ast.Subscript):
        held = hint.slice.elts if isinstance(hint.slice, ast.Tuple) else [hint.slice]
        return any(_says_little(one, loose) for one in held)
    if isinstance(hint, ast.BinOp):
        return _says_little(hint.left, loose) or _says_little(hint.right, loose)
    name = hint.id if isinstance(hint, ast.Name) else hint.attr if isinstance(hint, ast.Attribute) else ""
    return name in loose


def _open_arguments(node, loose: frozenset | set, skip_first: bool) -> bool:
    """Whether a function has a parameter whose hint says little, or one with no hint and no default that says more."""
    args = node.args
    placed, defaults = args.posonlyargs + args.args, args.defaults
    every = list(zip(placed, [None] * (len(placed) - len(defaults)) + defaults))[1 if skip_first else 0:] + list(zip(args.kwonlyargs, args.kw_defaults))
    return any(_says_little(arg.annotation, loose) and (arg.annotation is not None or default is None or
                                                        isinstance(default, ast.Constant) and default.value is None) for arg, default in every)


def _leaves_open(qualname: str, node, tree: ast.Module | None) -> bool:
    """Whether llmproof must see what a function reads to make its inputs (_shapes.py): a parameter of its own, or of the constructor
    of the class it takes or belongs to, says little of its values."""
    if node is None or tree is None:
        return False
    loose = set(_LOOSE)
    for cls in [one for one in tree.body if isinstance(one, ast.ClassDef)]:
        made = [one for one in cls.body if isinstance(one, ast.FunctionDef) and one.name == "__init__"]
        if any(_open_arguments(one, _LOOSE, True) for one in made) or \
                any(isinstance(one, ast.AnnAssign) and _says_little(one.annotation, _LOOSE) for one in cls.body):
            loose.add(cls.name)
    owner = qualname.rpartition(".")[0]
    plain = any(_decorator_name(one) == "staticmethod" for one in node.decorator_list)
    return owner in loose and not plain or _open_arguments(node, loose, bool(owner) and not plain)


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


_RECORDS = {"dataclass", "define", "mutable", "frozen", "attrs", "s", "BaseModel", "SQLModel", "Struct"}  # what makes a class of its fields


def kept_on_objects(old: ast.Module | None, new: ast.Module | None) -> dict[str, dict]:
    """What the objects of each class that both versions define hold in one of them, where the change touched the class: {class: {"names":
    the public names its methods set (``self.total = 0``) and its fields, "fields": whether these are the same in both}}. What one version
    keeps, the other may work out in a property, or have as the class's own, and code that reads it finds it there."""
    before, after = ({node.name: node for node in (tree.body if tree is not None else []) if isinstance(node, ast.ClassDef)} for tree in (old, new))
    found = {}
    for cls in sorted(before.keys() & after.keys()):
        if ast.dump(before[cls]) != ast.dump(after[cls]):
            (was, fields), (now, its) = _keeps(before[cls]), _keeps(after[cls])
            found[cls] = {"names": sorted(name for name in was | now | fields | its if not name.startswith("_")), "fields": fields == its}
    return {cls: one for cls, one in found.items() if one["names"]}


def _keeps(cls: ast.ClassDef) -> tuple[set[str], set[str]]:
    """The names a class's methods set on an object, and its fields: what a class that isn't made of them gives a value is its own."""
    record = any(_decorator_name(part) in _RECORDS for part in [*cls.decorator_list, *cls.bases])
    given = {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name)}
    for n in ast.walk(cls):
        if isinstance(n, ast.Call) and len(n.args) == 3 and _decorator_name(n.func) in ("setattr", "__setattr__"):
            name = n.args[1]
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                given.add(name.value)
    return given, {item.target.id for item in cls.body if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
                   and (record or item.value is None) and "ClassVar" not in ast.dump(item.annotation)}


def _readers(tree: ast.Module, cls: str, names: set[str]) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """The methods of a class (_methods) that read one of ``names`` through an object (self.not_in_args, cls.not_in_args)."""
    return [(qualname, owner, item) for qualname, owner, item in _methods(tree, cls)
            if any(isinstance(n, ast.Attribute) and n.attr in names for n in ast.walk(item))]


def _methods(tree: ast.Module | None, cls: str) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """(cls.method, the class that defines it, its code) for each method of a class: its own, and those it inherits from classes the
    module defines."""
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)} if tree is not None else {}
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
                found.append((f"{cls}.{item.name}", owner, item))
    return found


def _changed_classes(old: ast.Module | None, new: ast.Module) -> dict[str, bool]:
    """The classes both versions define that the change made otherwise, methods aside: {class: whether what it is made from is what
    changed, its bases, its keywords or its decorators, and not only what its body holds, as the members of an enum}. And, as that
    is part of them, the classes that extend one or hold one."""
    def head(cls: ast.ClassDef) -> list[str]:
        return [ast.dump(part) for part in [*cls.bases, *cls.keywords, *cls.decorator_list]]

    def held(cls: ast.ClassDef) -> list[str]:
        return [ast.dump(item) for item in cls.body if isinstance(item, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete))]

    before, after = ({node.name: node for node in (tree.body if tree is not None else []) if isinstance(node, ast.ClassDef)} for tree in (old, new))
    found = {name: head(before[name]) != head(cls) for name, cls in after.items()
             if name in before and (head(before[name]), held(before[name])) != (head(cls), held(cls))}
    for _ in range(3):  # an order that holds its settings, a page of such orders
        for name, cls in after.items():
            around = [*cls.bases, *(item.annotation for item in cls.body if isinstance(item, ast.AnnAssign))]
            if name not in found and any(_uses(part, set(found)) for part in around):
                found[name] = any(_uses(base, {other for other, made in found.items() if made}) for base in cls.bases)
    return found


def _gives_a_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether a function returns one that it defines, as a decorator does: what that one does shows only where it is used."""
    inner = {n.name for n in ast.walk(node) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not node}
    return any(isinstance(n, ast.Return) and n.value is not None and (isinstance(n.value, ast.Lambda) or _uses(n.value, inner) is not None)
               for n in ast.walk(node))


def _callables(tree: ast.Module | None) -> dict[str, ast.Assign]:
    """The functions a module makes without a def: ``double = functools.partial(scaled, by=2)``, ``key = lambda name: name.lower()``."""
    return {node.targets[0].id: node for node in (tree.body if tree is not None else []) if isinstance(node, ast.Assign) and
            len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and
            (isinstance(node.value, ast.Lambda) or isinstance(node.value, ast.Call) and _decorator_name(node.value) == "partial")}


def _uses(node, names: set[str]) -> str | None:
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id in names:
            return n.id
    return None


def untouched(rel: str, module: str, import_root: str, qualname: str, node) -> Target | None:
    """A function the change never touched, as a target; None for one llmproof can't call."""
    if _skip(qualname, node):
        return None
    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
    return Target(rel, module, import_root, qualname, start, node.end_lineno or node.lineno, set(), constants(node),
                  in_base=True, base_rel=rel, reason="uses", used_as=_used_in(node))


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


# Why a file is a target without a function: besides "changed", of code_targets, or of beside.targets
DELETED, UNPARSED, BESIDE, ADDED = "deleted", "does not parse", "beside your code", "a new file"


def code_targets(root: Path, changes: list[gitdiff.ChangedFile], removed: list[str], base_sha: str,
                 functions: list[Target]) -> list[Target]:
    """The changes llmproof can call nothing of: a Target with no qualname for each changed file, tests aside, none of
    whose functions is a target (``functions``, find_targets' own), and for each file the change took away. What changed
    there is the module's own code: a constant, a lambda, a nested class, an import, a name now gone. Your tests run on
    it, and llmproof sees whether the module still imports. A file whose comments and docstrings alone changed is no
    target. Nothing of yours used a new one before: it only has to load (ADDED).

    Found on 23 December 2026: a syntax error, a deleted module and a constant set to 0 were each HELD, with "nothing
    to check", though a test of the project's failed on every one."""
    found: list[Target] = []
    called = {t.rel for t in functions}
    for change in changes:
        if change.path in called or is_test_file(change.path):
            continue
        module, import_root = module_name(root, change.path)
        try:
            new = (root / change.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # find_targets says why
        line, reason, tree, old_tree = min(change.lines | change.deletions, default=1) or 1, "changed", None, None
        try:
            tree = ast.parse(new)
        except (SyntaxError, ValueError) as exc:
            line, reason = getattr(exc, "lineno", None) or line, UNPARSED
        if change.old_path is not None:
            try:
                old_tree = ast.parse(gitdiff.show(root, base_sha, change.old_path))
            except (gitdiff.GitError, SyntaxError, ValueError):
                pass
        elif tree is not None:
            reason = ADDED
            if all(isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) for node in tree.body):
                continue  # empty, or no more than a docstring
        if not module or (tree is not None and old_tree is not None and same_code(tree, old_tree)):
            continue
        found.append(Target(change.path, module, import_root, "", line, line, set(change.lines),
                            in_base=change.old_path is not None, base_rel=change.old_path, reason=reason))
    gone = [rel for rel in removed if rel.endswith(".py") and not is_test_file(rel)]
    held = set(gitdiff.git(root, "ls-tree", "-r", "-z", "--name-only", "--full-tree", base_sha).split("\0")) if gone else set()
    for rel in gone:
        folder = rel.rpartition("/")[0]
        # its own imports say where a package without an __init__.py starts: read only then
        text = gitdiff.show(root, base_sha, rel) if folder and f"{folder}/__init__.py" not in held else ""
        module, import_root = _module_name(rel, text, held.__contains__)
        if module:
            found.append(Target(rel, module, import_root, "", 1, 1, in_base=True, base_rel=rel, reason=DELETED))
    return found


def same_code(one: ast.Module, other: ast.Module) -> bool:
    """Whether two versions of a module differ in their comments and docstrings alone."""
    return _bare(one) == _bare(other)


def _bare(tree: ast.Module) -> str:
    """A module's code without its docstrings."""
    clone = copy.deepcopy(tree)
    for node in ast.walk(clone):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and _docstring(node) is not None:
            node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(clone)


def changes_loose_code(root: Path, changes: list[gitdiff.ChangedFile], base_sha: str) -> bool:
    """Whether the change alters code outside functions that yours could already use: a constant, a class attribute, a
    base class, what an import binds. A test can depend on that and run no function of the file, so which tests
    reached the file last time doesn't say which to run. What a change only adds, a constant, a class or an import of a
    new name, is none."""
    for change in changes:
        if change.old_path is None or is_test_file(change.path) or not change.path.endswith(".py"):
            continue
        try:
            old = loose_code(ast.parse(gitdiff.show(root, base_sha, change.old_path)))
            new = loose_code(ast.parse((root / change.path).read_text(encoding="utf-8")))
        except (gitdiff.GitError, OSError, SyntaxError, UnicodeDecodeError, ValueError):
            return True
        if any(new.get(name) != code for name, code in old.items()) or any(name.startswith("!") for name in new.keys() - old.keys()):
            return True
    return False


def loose_code(tree: ast.Module) -> dict[str, str]:
    """A module's code outside its functions, as {the name it binds: its code}: a constant's value, what an import
    names, a class without its methods, then each name in its body (Cart.RATE). A statement that binds no plain name
    goes by its own code, after a "!"."""
    found: dict[str, str] = {}

    def look(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
                continue  # a function's own lines say who runs it; a docstring does nothing
            code = ast.dump(node)
            names = [f"!{code}"]
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                source = "." * (getattr(node, "level", 0) or 0) + (getattr(node, "module", "") or "")
                found.update({f"{prefix}{a.asname or a.name}": f"import {source}:{a.name}" for a in node.names})
                continue
            if isinstance(node, ast.ClassDef):
                names, code = [node.name], "".join(ast.dump(n) for n in [*node.bases, *node.keywords, *node.decorator_list])
                look(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                written = node.targets if isinstance(node, ast.Assign) else [node.target]
                if all(isinstance(target, ast.Name) for target in written):
                    names = [target.id for target in written if isinstance(target, ast.Name)]
            for name in names:
                found[f"{prefix}{name}"] = found.get(f"{prefix}{name}", "") + code
    look(tree.body, "")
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
            notes.append(f"{change.path} does not parse (line {exc.lineno}: {exc.msg}), so none of its functions could "
                         "be called")
            continue
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"could not read {change.path}: {exc}")
            continue
        module, import_root = module_name(root, change.path)
        if not module:
            continue
        old_funcs: dict = {}
        old_codes: dict[str, set[str]] = {}  # each name's, as a file may define one twice: singledispatch's functions are all called _
        old_classes: set[str] = set()
        old_tree = None
        if change.old_path:
            try:
                old_tree = ast.parse(gitdiff.show(root, base_sha, change.old_path))
                old_funcs = dict(functions_in(old_tree))
                for qualname, node in functions_in(old_tree):
                    old_codes.setdefault(qualname, set()).add(_code(node))
                old_classes = {node.name for node in old_tree.body if isinstance(node, ast.ClassDef)}
            except (gitdiff.GitError, SyntaxError, ValueError):
                old_funcs, old_tree = {}, None
        lines = change.lines | change.deletions
        module_names = _changed_module_names(tree, lines) | {
            name for name, node in functions_in(tree) if name in old_funcs and "." not in name and _touches(node, lines)
            and _gives_a_function(node) and _code(old_funcs[name]) != _code(node)}
        for qualname, node in functions_in(tree):
            if _skip(qualname, node):
                continue
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            end = node.end_lineno or node.lineno
            changed = {line for line in change.lines if start <= line <= end}
            old = old_funcs.get(qualname)
            if old is None:
                touched = bool(changed) or any(start <= line <= end for line in change.deletions)
            else:  # by its code: another comment is no change, and where its last line gave way to code after it, none of its lines is new
                touched = _code(node) not in old_codes[qualname]
            reason = "changed"
            if not touched:
                used = _uses(node, module_names) if module_names else None
                if used is None:
                    continue
                reason = f"uses {used}, which changed"
            cls, _, name = qualname.rpartition(".")
            inherited = old is None and cls in old_classes and name in _INHERITED  # the class had one, from a base
            renamed, guessed = _renamed(old, node)
            now = {was: name for name, was in renamed.items()}
            found.append(Target(change.path, module, import_root, qualname, start, end, changed,
                                _merge(constants(node), constants(old) if old is not None else None),
                                in_base=old is not None or inherited,
                                base_rel=change.old_path if old is not None or inherited else None,
                                reason=reason, used_as={now.get(name, name): how for name, how in _used_in(old).items()},
                                vague=_leaves_open(qualname, old or node, old_tree if old is not None else tree), renamed=renamed, guessed=guessed))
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
                                    reason=f"reads {cls}.{read}, which changed", used_as=_used_in(old),
                                    vague=_leaves_open(qualname, old or node, old_tree if old is not None else tree)))
        found += _made_otherwise(change, module, import_root, tree, old_tree, [t for t in found if t.rel == change.path])
    return found, notes


def _made_otherwise(change: gitdiff.ChangedFile, module: str, import_root: str, tree: ast.Module, old_tree: ast.Module | None,
                    here: list[Target]) -> list[Target]:
    """More functions that a change concerns, beside those it touched (``here``): what uses a class that is made otherwise now, and
    each method of one made from other parts; the class itself, by the call that makes its objects, where nothing else in its module
    shows it, as settings that other files read; and what a module makes without a def (_callables)."""
    more: list[Target] = []
    listed = {t.qualname for t in here}
    shaped = _changed_classes(old_tree, tree)
    before = dict(functions_in(old_tree)) if old_tree is not None else {}
    using = [(qualname, node, _uses(node, set(shaped))) for qualname, node in functions_in(tree)] if shaped else []
    for cls, made in sorted(shaped.items()):
        if made:
            before.update({qualname: node for qualname, _, node in _methods(old_tree, cls)})
            using += [(qualname, node, cls) for qualname, _, node in _methods(tree, cls)]
    for qualname, node, used in using:
        old = before.get(qualname)
        if used is None or qualname in listed or old is None or _skip(qualname, node):
            continue
        listed.add(qualname)
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        more.append(Target(change.path, module, import_root, qualname, start, node.end_lineno or node.lineno, set(),
                           _merge(constants(node), constants(old)), in_base=True, base_rel=change.old_path,
                           reason=f"uses {used}, which changed", used_as=_used_in(old), vague=_leaves_open(qualname, old, old_tree)))
    for cls in shaped:
        if any(t.qualname.startswith(f"{cls}.") or re.search(rf"\b{re.escape(cls)}\b", t.reason) for t in [*here, *more]):
            continue
        start, end, maker = _makes(tree, cls)
        if maker:
            more.append(Target(change.path, module, import_root, f"{cls}.{maker}", start, end, set(), constants(None), in_base=True,
                               base_rel=change.old_path, reason=f"makes a {cls}, which changed"))
    olds = _callables(old_tree)
    for name, given in _callables(tree).items():
        if name in olds and ast.dump(olds[name].value) != ast.dump(given.value):
            end = given.end_lineno or given.lineno
            more.append(Target(change.path, module, import_root, name, given.lineno, end,
                               {line for line in change.lines if given.lineno <= line <= end}, _merge(constants(given), constants(olds[name])),
                               in_base=True, base_rel=change.old_path, vague=isinstance(given.value, ast.Lambda)))
    return more


def _makes(tree: ast.Module, cls: str) -> tuple[int, int, str]:
    """Where a class stands, and the method that makes one of its objects out of its fields, for a dataclass or a NamedTuple; "" for
    any other."""
    node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls)
    named = any(_decorator_name(base) == "NamedTuple" for base in node.bases)
    data = any(_decorator_name(one) in ("dataclass", "define", "frozen") for one in node.decorator_list)
    return node.lineno, node.end_lineno or node.lineno, "__new__" if named else "__init__" if data else ""
