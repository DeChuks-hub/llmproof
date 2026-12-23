"""Who uses what: the modules and names your Python files take from each other, read from their source alone.

A change can break code it never touches: a module it deleted that another file still imports, or a constant another
module's function reads. Nothing here runs any of your code, and nothing here is proof: it says where to look, and
running the code decides.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .targets import module_name


@dataclass(frozen=True)
class Use:
    rel: str  # the file that uses it, relative to the project
    line: int
    name: str  # what it uses, in full: shop.prices, or shop.prices.total
    function: str  # the function that uses it, as total or Cart.total; "" for code that runs as the file is imported


_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_]\w*)?")  # "shop.settings", "shop.wsgi:app"


def users(root: Path, wanted: Iterable[str], files: Iterable[str]) -> list[Use]:
    """Where these files use a module or a name (in full: shop.prices, shop.prices.total), in the order given. A file
    that doesn't parse uses nothing. A module counts as used where a name of it is imported or a module inside it, and
    where a text is its whole name, as in a framework's settings ("shop.settings")."""
    names = set(wanted)
    if not names:
        return []
    written = re.compile(r"(?<!\w)(?:{0})(?!\w)".format("|".join(sorted({re.escape(n.rpartition(".")[2]) for n in names}))))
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
        found += _uses(tree, rel, module, rel.endswith("__init__.py"), names)
    return found


def _uses(tree: ast.Module, rel: str, module: str, package: bool, wanted: set[str]) -> list[Use]:
    home = module if package else module.rpartition(".")[0]  # where its relative imports start
    top = _imported(_outside_functions(tree), home)
    found: dict[Use, None] = {}

    def look(nodes: Iterable[ast.AST], bound: dict[str, str], function: str) -> None:
        for node in nodes:
            for name in _names(node, bound, home, module):
                if name in wanted:
                    found[Use(rel, getattr(node, "lineno", 1), name, function)] = None

    look(_outside_functions(tree), top, "")
    for qualname, fn in _functions(tree):
        look(_inside(fn), {**top, **_bound_in(fn, home)}, qualname)
    return sorted(found, key=lambda use: (use.line, use.name))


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


def _outside_functions(tree: ast.AST) -> list[ast.AST]:
    """Every node of the code that runs as the module is imported: a function's decorators and defaults among it, its
    body not."""
    found, queue = [], [tree]
    while queue:
        node = queue.pop()
        found.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            queue += [*node.decorator_list, *node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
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
    if isinstance(node, (ast.Name, ast.Attribute)):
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
