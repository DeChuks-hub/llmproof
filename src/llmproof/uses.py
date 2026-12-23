"""Who uses what: the modules and names your Python files take from each other, read from their source alone.

A change can break code it never touches: a module it deleted that another file still imports, or a constant another
module's function reads. Nothing here runs any of your code, and nothing here is proof: it says where to look, and
running the code decides.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from .targets import module_name


@dataclass(frozen=True)
class Use:
    rel: str  # the file that uses it, relative to the project
    line: int
    name: str  # what it uses, in full: shop.prices, or shop.prices.total
    function: str  # the function that uses it, as total or Cart.total; "" for code that runs as the file is imported
    sure: bool = True  # False where only the attribute's name says so: cart.total, where the source doesn't say what cart is
    guarded: bool = False  # in a try that catches what a missing name raises: the code can do without it
    call: ast.Call | None = field(default=None, compare=False)  # the call, where what it uses is what is called
    awaited: bool = field(default=False, compare=False)


# What Python raises for a name that isn't there, or a call that no longer fits: code that catches one expects it
_EXPECTS = {"ImportError", "ModuleNotFoundError", "AttributeError", "NameError", "TypeError", "Exception", "BaseException"}
_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_]\w*)?")  # "shop.settings", "shop.wsgi:app"


def users(root: Path, wanted: Iterable[str], files: Iterable[str], members: Mapping[str, list[str]] | None = None) -> list[Use]:
    """Where these files use a module or a name (in full: shop.prices, shop.prices.total), in the order given. A file
    that doesn't parse uses nothing. A module counts as used where a name of it is imported or a module inside it, and
    where a text is its whole name, as in a framework's settings ("shop.settings"). What only a type checker reads
    (under "if TYPE_CHECKING") uses nothing.

    ``members``: what classes have, by its own name ({"total": ["shop.cart.Cart.total"]}). cart.total is a use of each,
    and sure of one only where the source says that cart is a Cart."""
    names, members = set(wanted), members or {}
    last = {n.rpartition(".")[2] for n in names} | set(members)
    if not last:
        return []
    written = re.compile(r"(?<!\w)(?:{0})(?!\w)".format("|".join(sorted(re.escape(n) for n in last))))
    found: list[Use] = []
    for rel in files:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not written.search(text):  # every way to use one writes its last part
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        module, _ = module_name(root, rel)
        found += _uses(tree, rel, module, rel.endswith("__init__.py"), names, members)
    return found


def _uses(tree: ast.Module, rel: str, module: str, package: bool, wanted: set[str],
          members: Mapping[str, list[str]]) -> list[Use]:
    home = module if package else module.rpartition(".")[0]  # where its relative imports start
    top = _imported(_outside_functions(tree), home)
    own = {node.name: members_of(node) for node in tree.body if isinstance(node, ast.ClassDef)} if members else {}
    never, guarded = _conditions(tree)
    called = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    awaited = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Await)}
    found: list[Use] = []

    def by_member(node: ast.AST, function: str, bound: dict[str, str], typed: dict[str, set[str]]) -> list[tuple[str, bool]]:
        if not isinstance(node, ast.Attribute) or node.attr not in members or not isinstance(node.ctx, ast.Load):
            return []
        cls = function.rpartition(".")[0]
        itself = f"{module}.{cls}.{node.attr}" if cls and isinstance(node.value, ast.Name) and \
            node.value.id in ("self", "cls") else ""
        if itself and node.attr in own.get(cls, ()):  # its class has its own: no other class's
            return [(name, True) for name in members[node.attr] if name == itself]
        said = typed.get(node.value.id, set()) if isinstance(node.value, ast.Name) else \
            _names(node.value.func, bound, home, module) if isinstance(node.value, ast.Call) else set()
        only = next(iter(said)) if len(said) == 1 else ""
        return [(name, name == itself or (bool(only) and _same(only, name.rpartition(".")[0]))) for name in members[node.attr]]

    def look(nodes: Iterable[ast.AST], bound: dict[str, str], function: str, typed: dict[str, set[str]]) -> None:
        for node in nodes:
            if id(node) in never:
                continue
            names = [(name, True) for name in _names(node, bound, home, module) if name in wanted]
            for name, sure in names or by_member(node, function, bound, typed):
                call = called.get(id(node))
                found.append(Use(rel, getattr(node, "lineno", 1), name, function, sure, id(node) in guarded, call,
                                 call is not None and id(call) in awaited))

    look(_outside_functions(tree), top, "", {})
    for qualname, fn in _functions(tree):
        bound = {**top, **_bound_in(fn, home)}
        look(_inside(fn), bound, qualname, _typed(fn, partial(_names, bound=bound, home=home, module=module)) if members else {})
    return sorted(dict.fromkeys(found), key=lambda use: (use.line, use.name))


def _same(one: str, other: str) -> bool:
    """Whether two names in full are one: a file with no __init__.py above it has a name for each folder it can be
    imported from (app.cart.Cart and cart.Cart)."""
    return one == other or one.endswith(f".{other}") or other.endswith(f".{one}")


def _typed(fn: ast.FunctionDef | ast.AsyncFunctionDef, names: Callable[[ast.AST], set[str]]) -> dict[str, set[str]]:
    """{a parameter or a variable of a function: the classes the source says it is an object of, in full}, from its
    annotation, or from what makes it (cart = Cart())."""
    args = fn.args
    found = {a.arg: _types(a.annotation, names) for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    for node in _inside(fn):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found[node.target.id] = _types(node.annotation, names)
        elif isinstance(node, ast.Assign):
            made = names(node.value.func) if isinstance(node.value, ast.Call) else set()
            for target in node.targets:
                if isinstance(target, ast.Name):  # given something else too, it may be either
                    found[target.id] = found.get(target.id, set()) | (made or {""})
    return found


def _types(note: ast.expr | None, names: Callable[[ast.AST], set[str]]) -> set[str]:
    """The classes an annotation says a value may be: Cart, for Cart, "Cart", Cart | None or Optional[Cart]."""
    if isinstance(note, ast.Constant) and isinstance(note.value, str):
        try:
            note = ast.parse(note.value, mode="eval").body
        except (SyntaxError, ValueError):
            return set()
    if isinstance(note, ast.BinOp):
        return _types(note.left, names) | _types(note.right, names)
    if isinstance(note, ast.Subscript) and last_name(note.value) in ("Optional", "Union"):
        parts = note.slice.elts if isinstance(note.slice, ast.Tuple) else [note.slice]
        return set().union(*(_types(part, names) for part in parts))
    return names(note) if isinstance(note, (ast.Name, ast.Attribute)) else set()


def _conditions(tree: ast.Module) -> tuple[set[int], set[int]]:
    """The nodes (by id) that never run, as only a type checker reads them, and those whose failure the code around
    them expects (_EXPECTS)."""
    never: set[int] = set()
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and last_name(node.test) == "TYPE_CHECKING":
            into, body = never, node.body
        elif isinstance(node, ast.Try) and any(h.type is None or _caught(h.type) & _EXPECTS for h in node.handlers):
            into, body = guarded, node.body
        elif isinstance(node, ast.With) and any(isinstance(i.context_expr, ast.Call) and last_name(i.context_expr.func) ==
                                                "suppress" and _caught(*i.context_expr.args) & _EXPECTS for i in node.items):
            into, body = guarded, node.body
        else:
            continue
        into.update(id(inner) for statement in body for inner in ast.walk(statement))
    return never, guarded


def last_name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _caught(*types: ast.expr) -> set[str]:
    return {last_name(one) for node in types for one in (node.elts if isinstance(node, ast.Tuple) else [node])}


def bound(body: Iterable[ast.stmt]) -> set[str]:
    """The names code binds as it runs, in an if, a try or a loop too, and not those a function in it binds."""
    found: set[str] = set()
    queue: list[ast.AST] = list(body)
    while queue:
        node = queue.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found |= {alias.asname or alias.name.split(".")[0] for alias in node.names} - {"*"}
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        queue += ast.iter_child_nodes(node)
    return found


def open_ended(tree: ast.Module) -> bool:
    """Whether a module has names its source doesn't show: from a star import, or a __getattr__ of its own."""
    return "__getattr__" in bound(tree.body) or any(isinstance(node, ast.ImportFrom) and node.names[0].name == "*"
                                                    for node in ast.walk(tree))


def packages(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The top names of what a file imports: those it can't be loaded without, and every one, those in a function, in a
    try that catches the error, or for a type checker alone too."""
    never, guarded = _conditions(tree)
    as_it_loads = {id(node) for node in _outside_functions(tree)}
    needed: set[str] = set()
    every: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = {node.module.split(".")[0]}
        else:
            continue
        every |= names
        if id(node) in as_it_loads and id(node) not in never and id(node) not in guarded:
            needed |= names
    return needed, every


def members_of(cls: ast.ClassDef) -> set[str]:
    """What a class's own body gives its objects: its methods, the names it sets, and what its methods set through
    self."""
    found = bound(cls.body)
    for fn in cls.body:
        first = [a.arg for a in fn.args.posonlyargs + fn.args.args][:1] if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) \
            else []
        found |= {node.attr for node in ast.walk(fn) if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                  and isinstance(node.value, ast.Name) and [node.value.id] == first}
    return found


def _functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """The functions whose code runs only when called, each by its name: total, Cart.total, Tree.Node.twice. One
    defined inside another belongs to it."""
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def look(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((prefix + node.name, node))
            elif isinstance(node, ast.ClassDef):
                look(node.body, f"{prefix}{node.name}.")
            else:  # in an if, a try or a with at the top level
                for part in ("body", "orelse", "finalbody"):
                    look([n for n in getattr(node, part, None) or [] if isinstance(n, ast.stmt)], prefix)
                for handler in getattr(node, "handlers", None) or []:
                    look(handler.body, prefix)

    look(tree.body, "")
    return found


def _outside_functions(tree: ast.Module) -> list[ast.AST]:
    """Every node of the code that runs as the module is imported: a function's decorators, defaults and annotations
    among it (unless "from __future__ import annotations" leaves those unread), its body not."""
    unread = any(isinstance(node, ast.ImportFrom) and node.module == "__future__" and
                 any(alias.name == "annotations" for alias in node.names) for node in tree.body)
    found: list[ast.AST] = []
    queue: list[ast.AST] = [tree]
    while queue:
        node = queue.pop()
        found.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            queue += [*node.decorator_list, *args.defaults, *(d for d in args.kw_defaults if d is not None)]
            typed = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
            queue += [] if unread else [note for note in (*(a.annotation for a in typed if a is not None), node.returns)
                                        if note is not None]
        elif isinstance(node, ast.AnnAssign) and unread:
            queue += [node.target, *([node.value] if node.value is not None else [])]
        elif not isinstance(node, ast.Lambda):
            queue += ast.iter_child_nodes(node)
    return found


def _inside(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterable[ast.AST]:
    for statement in fn.body:
        yield from ast.walk(statement)


def _absolute(node: ast.ImportFrom, home: str) -> str:
    """The module ``from ..prices import total`` names, in full."""
    if not node.level:
        return node.module or ""
    parts = home.split(".") if home else []
    kept = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
    return ".".join([*kept, *([node.module] if node.module else [])])


def _imported(nodes: Iterable[ast.AST], home: str) -> dict[str, str]:
    """{the name an import binds: what it stands for, in full}: {"p": "shop.prices"}, for import shop.prices as p."""
    bound: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node, home)
            for alias in node.names:
                if alias.name != "*":
                    bound[alias.asname or alias.name] = f"{module}.{alias.name}" if module else alias.name
    return bound


def _bound_in(fn: ast.FunctionDef | ast.AsyncFunctionDef, home: str) -> dict[str, str]:
    """The names a function binds itself, each to what it stands for in full; "" for a variable or a parameter, which
    hides a module's name of the same spelling."""
    nodes = list(ast.walk(fn))
    shared = {name for node in nodes if isinstance(node, ast.Global) for name in node.names}
    bound = {node.id: "" for node in nodes if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)}
    bound.update({node.arg: "" for node in nodes if isinstance(node, ast.arg)})
    bound.update({node.name: "" for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and node is not fn})
    bound.update({node.name: "" for node in nodes if isinstance(node, ast.ExceptHandler) and node.name})
    bound.update(_imported(_inside(fn), home))
    return {name: full for name, full in bound.items() if name not in shared}


def _names(node: ast.AST, bound: dict[str, str], home: str, module: str) -> set[str]:
    """What this one node uses, in full: the modules and names an import takes, a name, an attribute of one
    (p.total, for shop.prices.total), or a text that names a module."""
    if isinstance(node, ast.Import):
        return {name for alias in node.names for name in _with_parents(alias.name)}
    if isinstance(node, ast.ImportFrom):
        source = _absolute(node, home)
        return _with_parents(source) | {f"{source}.{alias.name}" for alias in node.names if source}
    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
        parts = []
        inner: ast.AST = node
        while isinstance(inner, ast.Attribute):
            parts.append(inner.attr)
            inner = inner.value
        if not isinstance(inner, ast.Name):
            return set()
        first = bound.get(inner.id, f"{module}.{inner.id}" if module else inner.id)  # its own module's, or built in
        return {".".join([first, *reversed(parts)])} if first else set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and _DOTTED.fullmatch(node.value):
        source, _, name = node.value.partition(":")  # the module alone: "deploy.sh" is no use of deploy
        return {source, f"{source}.{name}"} if name else {source}
    return set()


def _with_parents(name: str) -> set[str]:
    """shop.prices.total, shop.prices and shop: importing one imports each above it."""
    parts = name.split(".")
    return {".".join(parts[:n]) for n in range(1, len(parts) + 1)} if name else set()
