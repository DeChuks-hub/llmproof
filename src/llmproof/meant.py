"""The errors a function is meant to raise, as far as your project says so.

A new function that fails by accident on an input its types allow is a crash llmproof can prove, unless somebody wrote
that it fails there: ``Raises: KeyError: if it isn't sold`` over ``return prices[name]``, ``with pytest.raises(KeyError)``
around a call of it in your tests, ``except KeyError`` around one in your code. Nor is it a crash where a method does
what Python's own protocols ask of it: ``__getitem__`` raises KeyError for a key that isn't there.

Everything here is read, never run.
"""

from __future__ import annotations

import ast
import builtins
import decimal
import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path

from . import callers, seeds
from .targets import functions_in

# Errors about a value: a key that isn't there, an empty list, a zero. The others are about a value of the wrong type, so
# docs that promise a TypeError for text where a number goes don't excuse one on two numbers.
OF_VALUES = frozenset({"KeyError", "IndexError", "ZeroDivisionError", "StopIteration", "AssertionError", "DivisionByZero"})
_BROAD = frozenset({"Exception", "BaseException"})  # that something may go wrong is no word on what
_LOOKUP, _DIVIDED, _MISSING = frozenset({"LookupError"}), frozenset({"ZeroDivisionError"}), frozenset({"AttributeError"})
# What Python's own protocols raise by design, and its containers' methods, whose names a class of yours may take
PROTOCOL = {"__next__": frozenset({"StopIteration"}),
            **dict.fromkeys(("__getitem__", "__delitem__", "__missing__", "pop", "popleft", "popitem", "remove"), _LOOKUP),
            **dict.fromkeys(("__getattr__", "__getattribute__", "__delattr__"), _MISSING),
            **{f"__{side}{name}__": _DIVIDED for side in ("", "r", "i") for name in ("truediv", "floordiv", "mod", "divmod", "pow")}}
# A name dict, list, set or str has too: nothing says that a call by it is of your method
_COMMON = frozenset(name for kind in (dict, list, set, str) for name in dir(kind))


def kinds(error: str) -> frozenset[str]:
    """The names an error goes by: its class's own, and those of the classes that is one of (KeyError: LookupError)."""
    cls = getattr(builtins, error, None) or getattr(decimal, error, None)
    return frozenset(base.__name__ for base in getattr(cls, "__mro__", ())) - {"object"} | {error}


# ------------------------------------------------------------------ what a docstring or a comment says

_HEADING = re.compile(r"\s*(?:raises?|throws?|exceptions?|errors?|traceback \(most recent call last\))\s*:?\s*$", re.I)
_MARKUP = r"[\s\-*•+`~\"']*(?::\w+:[`~]*)?(?:\w+\.)*"  # what may stand before a name: - `errors.KeyError`, :exc:`KeyError`
_CLAUSE = re.compile(r"[.;,:()!?—–]+(?=\s|$)|\s-+(?=\s)")
_SAYS = re.compile(r"\b(?:rais(?:e|es|ed|ing)|throw(?:s|n|ing)?|propagat\w*|bubbl\w*|surfac\w*|fail(?:s|ing)?|let(?:s|ting)?)\b", re.I)
# "It never raises KeyError", "doesn't even raise", "0 instead of raising", "keeps the lookup from raising": right before the verb,
# unlike "if the name is not sold it raises"
_DENIES = re.compile(r"(?:(?:\b(?:never|not|cannot|nor|neither|without|instead\s+of|rather\s+than)|n['’]t)(?:\s+(?:ever|even|actually|simply|"
                     r"just|also|itself|again|longer|usually|normally|directly))*|\b(?:avoid|prevent|stop|keep)\w*(?:\s+\S+){0,5}?)\s*$", re.I)
_NONE = re.compile(r"\b(?:never|no|not|nor|neither|without)\b|n['’]t\b", re.I)  # "raises no KeyError", "a KeyError is never raised"
_NO_SUCH = re.compile(r"\b(?:never|no|not|nor|neither|without|avoid\w*|prevent\w*|stop\w*)(?:\s+(?:an?|any|the|more|such|single))*[\s`~\"'*:]*$", re.I)
# What a clause holds that says nothing by itself, so the one before it is read too: "raises ValueError, or a KeyError"
_FILLER = re.compile(r"\b(?:\w*(?:Error|Exception|Iteration)|and|or|either|both|an?|the|also)\b|[`~\"'\s]|:\w+:", re.I)


def tells(text: str, names: frozenset[str]) -> bool:
    """Whether a docstring or a comment says that the code beside it raises an error by one of these names: in its list of
    them ("Raises:", then "KeyError: if it isn't sold"), or in a sentence ("a KeyError is raised if ...") that doesn't deny
    it ("never raises KeyError", "0 instead of raising KeyError")."""
    name = f"(?:{'|'.join(map(re.escape, sorted(names - _BROAD)))})\\b"
    if not re.search(rf"\b{name}", text):
        return False
    listing, entry = False, re.compile(_MARKUP + name)
    for line in text.splitlines():
        if _HEADING.match(line):
            listing = True
        elif listing and entry.match(line):
            return True
    flat = " ".join(text.split())
    for found in re.finditer(rf"(?<!\w){name}", flat):
        pieces = _CLAUSE.split(flat[:found.start()])
        after = _CLAUSE.split(flat[found.end():], maxsplit=1)[0]
        verb = _SAYS.search(after)
        if verb and not _NONE.search(after[:verb.start()]) and not _NO_SUCH.search(pieces[-1]):  # a KeyError is raised
            return True
        before = pieces.pop()
        while pieces and not _FILLER.sub("", before):  # raises ValueError, or KeyError
            before = f"{pieces.pop()} {before}"
        verbs = list(_SAYS.finditer(before))
        if verbs and not _DENIES.search(before[:verbs[-1].start()]) and not _NONE.search(before[verbs[-1].end():]):  # raises KeyError
            return True
    return False


def _comments(lines: list[str], first: int, last: int) -> list[str]:
    """The comments in a function that takes these lines (counted from 1), those on lines in a row as one, with the comment
    that stands right above it."""
    while first > 1 and lines[first - 2].lstrip().startswith("#"):
        first -= 1
    found: list[tuple[int, str]] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO("\n".join(lines[first - 1:last]) + "\n").readline):
            if token.type == tokenize.COMMENT:
                said = token.string.lstrip("#! ")
                if found and found[-1][0] == token.start[0] - 1:
                    found[-1] = token.start[0], f"{found[-1][1]}\n{said}"
                else:
                    found.append((token.start[0], said))
    except (tokenize.TokenError, SyntaxError):
        pass
    return [said for _, said in found]


# ------------------------------------------------------------------ what your tests expect

_EXPECTS = re.compile(r"raises|suppress", re.I)  # pytest.raises, assertRaises, assert_raises, contextlib.suppress
_REFUSES = re.compile(r"fail", re.I)  # except KeyError: pytest.fail("it crashed")


def _called(node) -> str:
    return getattr(node.func, "id", getattr(node.func, "attr", "")) if isinstance(node, ast.Call) else ""


def _errors_named(nodes: list, test) -> frozenset[str]:
    """The names of the errors given: ``KeyError``, ``(KeyError, errors.NotSold)``. Where one is a variable, as a parametrized
    test's is, each of Python's own errors that the test names. None at all: some error, whichever."""
    found: set[str] = set()
    for node in nodes:
        for part in node.elts if isinstance(node, ast.Tuple) else [node]:
            name = getattr(part, "id", getattr(part, "attr", ""))
            if name[:1].isupper() and not name.isupper():
                found.add(name)
            elif test is not None:
                found |= {n.id for n in ast.walk(test) if isinstance(n, ast.Name) and _is_error(n.id)}
    return frozenset(found)


def _is_error(name: str) -> bool:
    cls = getattr(builtins, name, None)
    return isinstance(cls, type) and issubclass(cls, BaseException)


def _expected_in(tree: ast.Module) -> Iterator[tuple[frozenset[str], int, list]]:
    """Each place in a test file that expects an error: its names there, the line, and the code expected to raise it."""
    owner: dict[int, ast.AST] = {}
    for fn in ast.walk(tree):  # an inner function comes after the one it is in
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner.update((id(node), fn) for node in ast.walk(fn))
    for node in ast.walk(tree):
        test = owner.get(id(node))
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for call in (item.context_expr for item in node.items):
                if isinstance(call, ast.Call) and _EXPECTS.search(_called(call)):
                    kept = [k.value for k in call.keywords if "exception" in (k.arg or "")]
                    named = call.args if "suppress" in _called(call) else [*call.args[:1], *kept][:1]
                    yield _errors_named(named, test), node.lineno, node.body
        elif isinstance(node, ast.Call) and len(node.args) > 1 and _EXPECTS.search(_called(node)):
            yield _errors_named(node.args[:1], test), node.lineno, node.args[1:]  # assertRaises(KeyError, price_of, {}, "x")
        elif isinstance(node, ast.Try):
            for handler in node.handlers:
                refuses = any(isinstance(n, ast.Raise) or _REFUSES.search(_called(n)) for part in handler.body for n in ast.walk(part))
                if handler.type is not None and not refuses:
                    yield _errors_named([handler.type], test), handler.lineno, node.body


def _uses(code: list, qualname: str, read: bool) -> bool:
    """Whether test code calls a function, hands it to what calls it, or reads it, where it is a property (``read``)."""
    cls, _, name = qualname.rpartition(".")
    if name in ("__init__", "__new__"):
        name = cls
    if any(name == getattr(node, "id", getattr(node, "attr", "")) for node in code):  # assertRaises(KeyError, price_of, ...)
        return True
    return any(seeds.is_call(node, qualname) or (read and isinstance(node, ast.Attribute) and node.attr == name)
               for part in code for node in ast.walk(part))


# ------------------------------------------------------------------ who says so

class Meant:
    """What one project says about the errors its functions raise. Each file is read once, when it is first asked about."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, tuple[ast.Module, list[str]] | None] = {}
        self.expected: list[tuple[frozenset[str], str, list]] | None = None
        self.known: dict[tuple, str] = {}

    def why(self, rel: str, qualname: str, error: str, at=None, calls=(), read: bool = False, of: str = "") -> str:
        """Who says that a function raises this error, in words that end a sentence ("as its docstring says"), or "" where
        nobody does. ``at``: where it was raised, a file and a line; ``calls``: what the calls your tests make of the function
        raised, as (error, where, whether the types allow what they pass); ``read``: it is a property; ``of``: its name, where
        the sentence is about another function."""
        key = (rel, qualname, error, tuple(at or ()), of)
        if key not in self.known:
            self.known[key] = self._why(rel, qualname, error, at, list(calls), read, of)
        return self.known[key]

    def _why(self, rel: str, qualname: str, error: str, at, calls: list, read: bool, of: str) -> str:
        names, last = kinds(error), qualname.rpartition(".")[2]
        if "." in qualname and names & PROTOCOL.get(last, frozenset()):
            return "as Python's own objects do there"
        if error in OF_VALUES:
            for who, text in self._texts(rel, qualname, of):
                if tells(text, names):
                    return f"as {who} says"
        for said, place, code in self._tests():
            if (said and not said & names) or not _uses(code, qualname, read):
                continue
            # The calls your tests make show which line they expect it from, and whether on values the types allow
            shown = [call for call in calls if not said or said & kinds(call[0])]
            if any(fits and (other, where) == (error, at) for other, where, fits in shown) or \
                    (not shown and said - _BROAD and error in OF_VALUES):
                return f"as {place} expects"
        if error in OF_VALUES and not ("." in qualname and last in _COMMON):
            where = next(callers.catching(self.root, last, {error}, named=True), "")
            return f"which {where} catches" if where else ""
        return ""

    def at(self, place) -> tuple[str, str] | None:
        """The function at a place where an error was raised ([file, line]), as (file, qualname)."""
        try:
            rel = Path(place[0]).resolve().relative_to(self.root.resolve()).as_posix()
        except (TypeError, ValueError, OSError):
            return None
        read = self._read(rel)
        for qualname, fn in functions_in(read[0]) if read else ():
            if fn.lineno <= int(place[1] or 0) <= (fn.end_lineno or fn.lineno):
                return rel, qualname
        return None

    def _read(self, rel: str) -> tuple[ast.Module, list[str]] | None:
        if rel not in self.files:
            try:
                text = (self.root / rel).read_text(encoding="utf-8")
                self.files[rel] = ast.parse(text), text.splitlines()
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                self.files[rel] = None
        return self.files[rel]

    def _texts(self, rel: str, qualname: str, of: str) -> list[tuple[str, str]]:
        """What is written beside a function, each with what to call it: its docstring, its class's, and its comments."""
        read = self._read(rel)
        fn = dict(functions_in(read[0])).get(qualname) if read else None
        if read is None or fn is None:
            return []
        found = [(f"{of}'s docstring" if of else "its docstring", ast.get_docstring(fn))]
        if "." in qualname:
            owner = qualname.partition(".")[0]
            found += [(f"{owner}'s docstring", ast.get_docstring(n)) for n in read[0].body if isinstance(n, ast.ClassDef) and n.name == owner]
        first = min([fn.lineno, *(d.lineno for d in fn.decorator_list)])
        return [(who, text) for who, text in found if text] + \
            [(f"a comment in {of or 'it'}", text) for text in _comments(read[1], first, fn.end_lineno or fn.lineno)]

    def _tests(self) -> list[tuple[frozenset[str], str, list]]:
        """Each place in your tests that expects an error: (its names there, "tests/test_shop.py", the code)."""
        if self.expected is None:
            self.expected = []
            for rel in seeds.test_files(self.root, "tests.py"):
                tree = seeds.parse(self.root / rel, {"raises", "Raises", "suppress", "except"})
                for names, line, code in _expected_in(tree) if tree is not None else ():
                    self.expected.append((names, f"{rel}:{line}", code))
        return self.expected
