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
import io
import itertools
import re
import sys
import tokenize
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


def _gap_token(src: Source, a: int, b: int, token: str) -> tuple[int, int] | None:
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
        assert comma is not None  # it matches any text, if only with ""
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


OPERATOR_LIMIT = 50  # operators read from pyproject.toml, at most


def _toml(text: str) -> dict:
    """A TOML file's contents. Only Python 3.11 and later can read TOML; operators() checks first."""
    if sys.version_info >= (3, 11):
        import tomllib
        return tomllib.loads(text)
    return {}


def operators(root: Path) -> tuple[list[dict], list[str]]:
    """The bugs your team knows to look for, from your pyproject.toml, and notes on entries left out:

        [[tool.llmproof.operators]]
        find = "timezone.utc"
        replace = "None"
        why = "a naive datetime"

    llmproof plants each one wherever ``find`` appears exactly once on a changed line. The entries are
    plain text, never code, so a pull request that adds some can only plant more bugs."""
    path = root / "pyproject.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], []
    if "tool.llmproof" not in text:
        return [], []
    if sys.version_info < (3, 11):  # no tomllib before 3.11
        return [], ["the operators in pyproject.toml need Python 3.11 or later to read; they were left out"]
    try:
        data = _toml(text)
    except ValueError as exc:
        return [], [f"could not read pyproject.toml, so its operators were left out: {exc}"]
    # pyproject.toml comes with the change: any part of it may be another kind of value than a table or a list
    tool = data.get("tool")
    section = tool.get("llmproof") if isinstance(tool, dict) else None
    entries = section.get("operators", []) if isinstance(section, dict) else []
    if (section is not None and not isinstance(section, dict)) or not isinstance(entries, list):
        return [], ["the operators in pyproject.toml were left out: [tool.llmproof] must be a table, and its "
                    "operators a list of tables ([[tool.llmproof.operators]])"]
    found, notes = [], []
    for n, entry in enumerate(entries, 1):
        find, replace, why = (entry.get(k) if isinstance(entry, dict) else None for k in ("find", "replace", "why"))
        if not (isinstance(find, str) and isinstance(replace, str) and 0 < len(find) <= 200 and len(replace) <= 200
                and find != replace and isinstance(why, (str, type(None))) and "\n" not in find + replace):
            notes.append(f"left out operator {n} in pyproject.toml: it needs a one-line find and replace, "
                         "different and at most 200 characters each, and an optional why")
            continue
        found.append({"find": find, "replace": replace, "why": (why or "")[:200]})
    if len(found) > OPERATOR_LIMIT:
        notes.append(f"pyproject.toml has {len(found)} operators; only the first {OPERATOR_LIMIT} were used")
    return found[:OPERATOR_LIMIT], notes


def from_operators(root: Path, targets: list[Target], ops: list[dict], total: int = 40) -> list[Mutant]:
    """The bugs ``ops`` plant in the changed lines of ``targets``, at most ``total``."""
    out: list[Mutant] = []
    for target in targets:
        src = Source((root / target.rel).read_text(encoding="utf-8"))
        for line in sorted(target.changed):
            text = src.line(line) if 1 <= line <= len(src.starts) else ""
            for op in ops:
                if op["find"] in text:
                    m = from_line_edit(root, target, line, op["find"], op["replace"], op["why"], "yours", "yours")
                    if m is not None and len(out) < total:
                        out.append(m)
    return out


def from_line_edit(root: Path, target: Target, line: int, old: str, new: str, why: str, origin: str = "llm",
                   op: str = "llm"):
    """A mutant that replaces ``old`` with ``new`` on one line (how LLM-proposed bugs and your operators
    are applied)."""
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
    return Mutant("", target.rel, target.module, target.qualname, line, op, src.line(line),
                  Source(mutated).line(line), mutated, origin=origin, why=why)


# ---------------------------------------------------------------- switching
#
# Starting a process for each planted bug is most of what a mutation run costs. A switched module
# holds all of a file's planted bugs at once: each mutated function's body becomes
#
#     if _llmproof_active == 'm3':
#         <the body with bug m3>
#     elif _llmproof_active == 'm5':
#         <the body with bug m5>
#     else:
#         <your body>
#
# with its signature, decorators and docstring untouched, so one process can load the module once
# and try each planted bug by setting the flag.

ACTIVE = "_llmproof_active"  # the module global a switched module reads to pick its planted bug


def _docstring(fn) -> str | None:
    return ast.get_docstring(fn, clean=False)


def _body(fn, src: Source) -> list | None:
    """The statements after ``fn``'s docstring, when the first starts a line of its own and none
    declares a name global or nonlocal (copies of such a declaration can't share one function)."""
    body = fn.body[1:] if _docstring(fn) is not None else fn.body
    if not body or any(isinstance(n, (ast.Global, ast.Nonlocal)) for n in ast.walk(fn)):
        return None
    if src.text[src._line_span(body[0].lineno)[0]:src.start(body[0])].strip():
        return None  # `def f(x): return x`
    return body


def _stored(fn) -> list:
    """Every name assigned anywhere in ``fn``. One function holding every version shares one set of
    local names, so a planted bug that changes the set can't be switched."""
    names = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name)
        elif node is not fn:
            names.update(v for v in (getattr(node, "name", None), getattr(node, "rest", None)) if isinstance(v, str))
    return sorted(names)


def _frame(fn) -> tuple:
    """Everything about a function that a switched body must leave as it is."""
    return (type(fn).__name__, fn.name, [ast.dump(d) for d in fn.decorator_list], ast.dump(fn.args),
            ast.dump(fn.returns) if fn.returns is not None else "",
            [ast.dump(p) for p in getattr(fn, "type_params", [])], _docstring(fn), _is_generator(fn), _stored(fn))


def _string_rows(text: str) -> set[int]:
    """Lines that continue a string begun on an earlier line: indenting them would change the string."""
    rows: set[int] = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(text, newline="").readline):
            if token.end[0] > token.start[0]:
                rows.update(range(token.start[0] + 1, token.end[0] + 1))
    except (tokenize.TokenError, SyntaxError):
        pass  # the check against each planted bug's syntax tree still catches a changed string
    return rows


def _deeper(src: Source, first: int, last: int, indent: str, unit: str, eol: str) -> list[str]:
    """Lines ``first`` to ``last`` one level deeper, leaving the inside of strings alone."""
    keep = _string_rows(src.text)
    out = []
    for row in range(first, last + 1):
        a, b = src._line_span(row)
        line = src.text[a:b]
        if not line.endswith(("\n", "\r")):
            line += eol
        if row in keep or not line.strip():
            out.append(line)
        else:
            out.append(indent + unit + line[len(indent):] if line.startswith(indent) else unit + line)
    return out


def _pick(node) -> str | None:
    """The planted bug an ``if _llmproof_active == 'm3':`` picks, or None for any other statement."""
    if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and len(node.test.ops) == 1:
        left, op, right = node.test.left, node.test.ops[0], node.test.comparators[0]
        if isinstance(left, ast.Name) and left.id == ACTIVE and isinstance(op, ast.Eq) and \
                isinstance(right, ast.Constant) and isinstance(right.value, str):
            return right.value
    return None


def _branch(node, pick: str | None) -> list:
    """The statements a switch runs when the flag is ``pick``."""
    while True:
        if _pick(node) == pick:
            return node.body
        if len(node.orelse) == 1 and _pick(node.orelse[0]) is not None:
            node = node.orelse[0]
        else:
            return node.orelse


def _runs_as(switched: str):
    """A function giving, for a flag value, ast.dump of the module the switched one then runs."""
    tree = ast.parse(switched)
    tree.body = [n for n in tree.body if not (isinstance(n, ast.Assign) and len(n.targets) == 1 and
                                             isinstance(n.targets[0], ast.Name) and n.targets[0].id == ACTIVE)]
    switches = []
    for _, fn in functions_in(tree):
        for i, node in enumerate(fn.body):
            if _pick(node) is not None:
                switches.append((fn, i, node))
                break

    def dump(pick: str | None) -> str:
        for fn, i, node in switches:
            fn.body[i:] = _branch(node, pick)
        return ast.dump(tree)
    return dump


def switch(text: str, mutants: list[Mutant]) -> tuple[str, list[str]]:
    """One module holding the planted bugs in ``mutants`` (all from the file ``text`` came from), and
    the ids of those it holds. A planted bug that changes more than a body (a decorator, a default
    value, which names are local) is left out, and so is any whose switched module, with the flag
    set to it, isn't exactly its own module in syntax: the flag can then never pick something else."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text, []
    src = Source(text)
    newline = _NEWLINE.search(text)
    eol = newline.group() if newline else "\n"
    defs = functions_in(tree)
    functions = dict(defs)
    trees, swaps = {}, []
    for qualname in dict.fromkeys(m.qualname for m in mutants):
        fn = functions.get(qualname)
        body = _body(fn, src) if fn is not None and [q for q, _ in defs].count(qualname) == 1 else None
        if fn is None or body is None:
            continue
        found = re.match(r"[ \t]*", text[src._line_span(body[0].lineno)[0]:])
        assert found is not None  # it matches any text, if only with ""
        indent = found.group()
        unit = "\t" if "\t" in indent else "    "
        new: list[str] = []
        for m in mutants:
            if m.qualname != qualname:
                continue
            try:
                mtree = ast.parse(m.source)
            except SyntaxError:
                continue
            mfn = dict(functions_in(mtree)).get(qualname)
            msrc = Source(m.source)
            mbody = _body(mfn, msrc) if mfn is not None and _frame(mfn) == _frame(fn) else None
            if mfn is None or mbody is None:
                continue
            trees[m.id] = mtree
            new.append(f"{indent}{'elif' if new else 'if'} {ACTIVE} == {m.id!r}:{eol}")
            new += _deeper(msrc, mbody[0].lineno, mfn.end_lineno or mfn.lineno, indent, unit, eol)
        if new:
            new.append(f"{indent}else:{eol}")
            end = fn.end_lineno or fn.lineno  # a parsed function always has its end
            new += _deeper(src, body[0].lineno, end, indent, unit, eol)
            swaps.append((body[0].lineno, end, new))
    if not swaps:
        return text, []
    first = next(n for i, n in enumerate(tree.body)
                 if not (i == 0 and isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)) and
                 not (isinstance(n, ast.ImportFrom) and n.module == "__future__"))
    at = src._line_span(min([first.lineno] + [d.lineno for d in getattr(first, "decorator_list", [])]))[0]
    pieces, pos = [text[:at], f"{ACTIVE} = None{eol}"], at
    for start, end, new in sorted(swaps):
        a, b = src._line_span(start)[0], src._line_span(end)[1]
        pieces += [text[pos:a], *new]
        pos = b
    switched = "".join(pieces + [text[pos:]])
    try:
        runs_as = _runs_as(switched)
    except SyntaxError:
        return text, []
    if runs_as(None) != ast.dump(tree):
        return text, []
    return switched, [mid for mid, mtree in trees.items() if runs_as(mid) == ast.dump(mtree)]
