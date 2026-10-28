"""Plants small, realistic bugs (mutants) in the lines a diff changed.

Each mutant is one edit of the source text: a boundary moved (``>`` to ``>=``), a
condition flipped, an operator swapped, a call dropped. Editing the text rather
than regenerating it from the syntax tree keeps formatting and comments, so the
report can show the exact line before and after.
"""

from __future__ import annotations

import ast
import bisect
import dataclasses
import itertools
import re
from dataclasses import dataclass
from pathlib import Path

from .targets import Target, functions_in


@dataclass(frozen=True)
class Mutant:
    id: str
    rel: str
    module: str
    qualname: str
    line: int
    op: str  # family of the edit, e.g. "boundary"
    before: str  # the original line, stripped
    after: str  # the mutated line, stripped
    source: str  # the whole mutated file
    origin: str = "rule"  # "rule", or "llm" for bugs an LLM proposed
    why: str = ""

    @property
    def description(self) -> str:
        if not self.after:
            return f"line {self.line}: `{self.before}` deleted"
        return f"line {self.line}: `{self.before}` -> `{self.after}`"


_NEWLINE = re.compile(r"\r\n|\r|\n")


class Source:
    """Source text with conversions between AST positions (UTF-8 byte columns) and string indexes."""

    def __init__(self, text: str):
        self.text = text
        self.starts = [0] + [m.end() for m in _NEWLINE.finditer(text)]

    def _line_span(self, lineno: int) -> tuple[int, int]:
        start = self.starts[lineno - 1]
        end = self.starts[lineno] if lineno < len(self.starts) else len(self.text)
        return start, end

    def index(self, lineno: int, col: int) -> int:
        start, end = self._line_span(lineno)
        return start + len(self.text[start:end].encode("utf-8")[:col].decode("utf-8", "ignore"))

    def start(self, node) -> int:
        return self.index(node.lineno, node.col_offset)

    def end(self, node) -> int:
        return self.index(node.end_lineno, node.end_col_offset)

    def line_of(self, index: int) -> int:
        return bisect.bisect_right(self.starts, index)

    def line(self, lineno: int) -> str:
        start, end = self._line_span(lineno)
        return self.text[start:end].strip()


@dataclass
class _Edit:
    a: int
    b: int
    text: str
    op: str


_COMPARE = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">"),
            ast.Eq: ("==", "!="), ast.NotEq: ("!=", "=="), ast.Is: ("is", "is not"), ast.IsNot: ("is not", "is"),
            ast.In: ("in", "not in"), ast.NotIn: ("not in", "in")}
_BINARY = {ast.Add: ("+", "-"), ast.Sub: ("-", "+"), ast.Mult: ("*", "/"), ast.Div: ("/", "*"),
           ast.FloorDiv: ("//", "/"), ast.Mod: ("%", "//"), ast.Pow: ("**", "*")}
_AUGMENTED = {ast.Add: ("+=", "-="), ast.Sub: ("-=", "+="), ast.Mult: ("*=", "/="), ast.Div: ("/=", "*=")}
_SWAP_NAMES = {"min": "max", "max": "min", "any": "all", "all": "any"}
_SWAP_ATTRS = {"startswith": "endswith", "endswith": "startswith", "lstrip": "rstrip", "rstrip": "lstrip",
               "lower": "upper", "upper": "lower", "floor": "ceil", "ceil": "floor"}
_QUIET_CALL = re.compile(r"^(print|log|logger|logging|warnings|_log|LOG|LOGGER)\b")
_PRIORITY = {"boundary": 0, "negate": 1, "logic": 1, "constant": 1, "arithmetic": 2, "swap": 2, "bool": 2,
             "entry": 2, "return": 3, "delete": 3, "flow": 3, "llm": 0}


def _gap_token(src: Source, a: int, b: int, token: str):
    """Where ``token`` sits between two operands, if the gap holds nothing but it, spaces and brackets."""
    gap = src.text[a:b]
    if re.sub(r"\s+", " ", gap.strip("()\\ \t\r\n")) != token:
        return None
    match = re.search(r"\s+".join(re.escape(word) for word in token.split(" ")), gap)
    return (a + match.start(), a + match.end()) if match else None


def _is_text(node) -> bool:
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)))


def _int_constant(node, src: Source):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        a, b = src.start(node), src.end(node)
        for delta in (1, -1):
            yield _Edit(a, b, str(node.value + delta), "constant")


def _entries(node, src: Source):
    """Delete one entry of a list, set or dict written one entry per line: the registration a change forgets."""
    if isinstance(node, ast.Dict):
        spans = [(src.start(k), src.end(v)) for k, v in zip(node.keys, node.values) if k is not None]
    else:
        spans = [(src.start(e), src.end(e)) for e in node.elts if not isinstance(e, ast.Starred)]
    if len(spans) < 2:
        return
    for a, b in spans:
        start, end = src._line_span(src.line_of(a))
        if src.text[start:a].strip() or b > end:
            continue  # it shares its line with code before it, or spans lines
        comma = re.match(r"[ \t]*,?", src.text[b:end])
        if re.fullmatch(r"[ \t]*(#.*)?\s*", src.text[b + comma.end():end]):
            yield _Edit(a, b + comma.end(), "", "entry")


def _annotation_ids(fn) -> set[int]:
    """ids of nodes inside type annotations: editing those changes no behaviour."""
    roots = []
    for node in ast.walk(fn):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    roots.append(arg.annotation)
            if node.returns is not None:
                roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
    return {id(n) for root in roots for n in ast.walk(root)}


def _is_generator(fn) -> bool:
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _edits(fn, src: Source):
    skip = _annotation_ids(fn)
    generator = _is_generator(fn)
    for node in ast.walk(fn):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Compare):
            left = node.left
            for op, right in zip(node.ops, node.comparators):
                old, new = _COMPARE[type(op)]
                span = _gap_token(src, src.end(left), src.start(right), old)
                if span:
                    family = "boundary" if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) else "negate"
                    yield _Edit(*span, new, family)
                left = right
            for operand in (node.left, *node.comparators):
                yield from _int_constant(operand, src)
        elif isinstance(node, ast.BoolOp):
            word = "and" if isinstance(node.op, ast.And) else "or"
            for left, right in zip(node.values, node.values[1:]):
                span = _gap_token(src, src.end(left), src.start(right), word)
                if span:
                    yield _Edit(*span, "or" if word == "and" else "and", "logic")
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            a = src.start(node)
            match = re.match(r"not\b\s*", src.text[a:src.start(node.operand)])
            if match:
                yield _Edit(a, a + match.end(), "", "negate")
        elif isinstance(node, (ast.If, ast.While, ast.IfExp)):
            test = node.test
            if not isinstance(test, ast.Constant) and not (isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)):
                a, b = src.start(test), src.end(test)
                yield _Edit(a, b, f"not ({src.text[a:b]})", "negate")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            if not (_is_text(node.left) or _is_text(node.right)):
                old, new = _BINARY[type(node.op)]
                span = _gap_token(src, src.end(node.left), src.start(node.right), old)
                if span:
                    yield _Edit(*span, new, "arithmetic")
        elif isinstance(node, ast.AugAssign) and type(node.op) in _AUGMENTED and not _is_text(node.value):
            old, new = _AUGMENTED[type(node.op)]
            span = _gap_token(src, src.end(node.target), src.start(node.value), old)
            if span:
                yield _Edit(*span, new, "arithmetic")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _SWAP_NAMES:
                yield _Edit(src.start(func), src.end(func), _SWAP_NAMES[func.id], "swap")
            elif isinstance(func, ast.Attribute) and func.attr in _SWAP_ATTRS:
                b = src.end(func)
                if src.text[b - len(func.attr):b] == func.attr:
                    yield _Edit(b - len(func.attr), b, _SWAP_ATTRS[func.attr], "swap")
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in ("range", "round"):
                for arg in node.args:
                    yield from _int_constant(arg, src)
        elif isinstance(node, ast.Subscript):
            index = node.slice
            parts = (index.lower, index.upper) if isinstance(index, ast.Slice) else (index,)
            for part in parts:
                if part is not None:
                    yield from _int_constant(part, src)
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            yield _Edit(src.start(node), src.end(node), str(not node.value), "bool")
        elif isinstance(node, ast.Return) and node.value is not None and not generator:
            if not (isinstance(node.value, ast.Constant) and node.value.value is None):
                yield _Edit(src.start(node.value), src.end(node.value), "None", "return")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and node.lineno == node.end_lineno:
            a, b = src.start(node), src.end(node)
            if not _QUIET_CALL.match(src.text[a:b]):
                yield _Edit(a, b, "pass", "delete")
        elif isinstance(node, (ast.Dict, ast.List, ast.Set)):
            yield from _entries(node, src)
        elif isinstance(node, ast.Break):
            yield _Edit(src.start(node), src.end(node), "continue", "flow")
        elif isinstance(node, ast.Continue):
            yield _Edit(src.start(node), src.end(node), "break", "flow")


def _spread(edits: list[tuple[_Edit, int]]):
    """Best edits first, taking turns between lines so every changed line gets tried."""
    edits = sorted(edits, key=lambda e: (_PRIORITY[e[0].op], e[1], e[0].a))
    by_line: dict[int, list] = {}
    for edit, line in edits:
        by_line.setdefault(line, []).append((edit, line))
    for group in itertools.zip_longest(*by_line.values()):
        yield from (item for item in group if item is not None)


def generate(root: Path, targets: list[Target], per_function: int = 12, total: int = 40) -> list[Mutant]:
    """Mutants for the changed lines of each target, spread across functions up to ``total``."""
    by_file: dict[str, list[Target]] = {}
    for target in targets:
        if target.changed:
            by_file.setdefault(target.rel, []).append(target)
    groups: list[list[Mutant]] = []
    for rel, group in by_file.items():
        text = (root / rel).read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        src = Source(text)
        seen = {ast.dump(tree)}
        functions = dict(functions_in(tree))
        for target in group:
            fn = functions.get(target.qualname)
            if fn is None:
                continue
            edits = [(e, src.line_of(e.a)) for e in _edits(fn, src)]
            allowed = {line for line in target.changed if "pragma: no mutate" not in src.line(line)}  # mutmut's marker
            chosen = []
            for edit, line in _spread([(e, line) for e, line in edits if line in allowed]):
                mutated = text[:edit.a] + edit.text + text[edit.b:]
                try:
                    dump = ast.dump(ast.parse(mutated))
                except SyntaxError:
                    continue
                if dump in seen:
                    continue
                seen.add(dump)
                chosen.append(Mutant("", rel, target.module, target.qualname, line, edit.op, src.line(line),
                                     Source(mutated).line(line), mutated))
                if len(chosen) >= per_function:
                    break
            groups.append(chosen)
    mixed = [m for group in itertools.zip_longest(*groups) for m in group if m is not None][:total]
    return [dataclasses.replace(m, id=f"m{i}") for i, m in enumerate(mixed, 1)]


def from_line_edit(root: Path, target: Target, line: int, old: str, new: str, why: str, origin: str = "llm"):
    """A mutant that replaces ``old`` with ``new`` on one line (how LLM-proposed bugs are applied)."""
    if line not in target.changed or not old or old == new:
        return None
    text = (root / target.rel).read_text(encoding="utf-8")
    src = Source(text)
    start, end = src._line_span(line)
    segment = text[start:end]
    if segment.count(old) != 1:
        return None
    mutated = text[:start] + segment.replace(old, new) + text[end:]
    try:
        if ast.dump(ast.parse(mutated)) == ast.dump(ast.parse(text)):
            return None
    except SyntaxError:
        return None
    return Mutant("", target.rel, target.module, target.qualname, line, "llm", src.line(line),
                  Source(mutated).line(line), mutated, origin=origin, why=why)
