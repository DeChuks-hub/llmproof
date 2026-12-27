"""Writes findings as small pytest files that anyone can read and run."""

from __future__ import annotations

import ast
import datetime
import json
import keyword
import re
from pathlib import Path
from typing import Callable

from . import told, varying
from .outcomes import in_part

MARKER = "Written by llmproof."


class NotRenderable(Exception):
    """This value or outcome cannot be written as plain Python in a test."""


_FLOAT = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _name(text, dotted: bool = True) -> str:
    """``text``, if it is a Python name (or, ``dotted``, names joined by dots, as a module's or a nested class's are).
    The names in a recording come from the code under test, where a class's module and qualname, an enum member's
    name, a keyword's or a parameter's can be any text: written into a test, text that is still Python would run."""
    parts = text.split(".") if isinstance(text, str) and dotted else [text]
    if not all(isinstance(part, str) and part.isidentifier() and not keyword.iskeyword(part) for part in parts):
        raise NotRenderable(f"{text!r} is not a Python name")
    return text


# Written into a test that passes an object made from its state (a recorded {"obj": ...}): pickle's way of making it,
# by cls.__new__ (_restored) or by a call (_given_state), then given its state.
_GIVEN = '''
    if hasattr(obj, "__setstate__"):
        obj.__setstate__(state)
        return obj
    attributes, slots = state if isinstance(state, tuple) and len(state) == 2 else (state, None)
    if attributes:  # an object with __slots__ alone has no __dict__
        vars(obj).update(attributes)
    for name, value in (slots or {}).items():
        setattr(obj, name, value)
    return obj'''
RESTORED = '''def _restored(cls, state, *made_with):
    """An object as your test passed it, made as pickle makes it: by cls.__new__, then given its state."""
    obj = cls.__new__(cls, *made_with)''' + _GIVEN
GIVEN_STATE = '''def _given_state(obj, state):
    """An object as your test passed it, made as pickle makes it: by the call that made obj, then given its state."""''' \
    + _GIVEN


# Written into a test of a call that gives something else to wait for than a coroutine, which asyncio.run takes (_waiting).
WAITED = '''async def _waited(given):
    """What a call comes to: its answer, awaited where it is to be, or the items of an async generator."""
    given = await given if inspect.isawaitable(given) else given
    return [item async for item in given] if hasattr(given, "__anext__") else given'''


class Imports:
    """The imports a generated test needs, collected while its code is written, and the helpers it defines."""

    def __init__(self):
        self._names: set[tuple[str, str]] = set()
        self._modules: set[str] = set()
        self.helpers: dict[str, str] = {}  # name -> its source, written after the imports
        self.fixtures: list[str] = []  # what pytest hands the test, by name

    def name(self, module: str, qualname: str) -> str:
        if module == "builtins":
            return "type(None)" if qualname == "NoneType" else _name(qualname)
        if "<locals>" in qualname or module == "__main__":
            raise NotRenderable(f"{module}.{qualname} cannot be imported by a test")
        self._names.add((_name(module), _name(qualname).split(".")[0]))
        return qualname

    def module(self, name: str) -> str:
        self._modules.add(name)
        return name

    def other(self, kind: str, held) -> str:
        """What stands for a recorded value that no code can rebuild: nothing, in a test."""
        raise NotRenderable(f"a recorded {kind!r} value cannot be written as code")

    def aside(self, held: dict) -> str:
        """What stands for a part that differs from call to call (varying.py): something that equals any other value."""
        return f"{self.module('unittest.mock')}.ANY"

    def binds(self, name: str) -> bool:
        """Whether one of these imports gives the test something by this name."""
        return any(name == bound for _, bound in self._names)

    def lines(self) -> list[str]:
        out = [f"import {m}" for m in sorted(self._modules)]
        grouped: dict[str, list[str]] = {}
        for module, name in sorted(self._names):
            grouped.setdefault(module, []).append(name)
        return out + [f"from {module} import {', '.join(names)}" for module, names in grouped.items()]


class _Words(Imports):
    """For a report, which names what a test can't write: ``[<Line object>, 3]``."""

    def name(self, module: str, qualname: str) -> str:
        return super().name(module, qualname) if module == "builtins" else qualname.rpartition("<locals>.")[2]

    def other(self, kind: str, held) -> str:
        if kind in ("o", "cycle"):
            return f"<{held[1]} object>"
        if kind == "exc":
            return f"{held[1]}({held[2]!r})"
        if kind == "io":
            return f"<{held[1]}, {held[2]}>"
        if kind == "ndh":
            return f"<{held[0]} array of shape {tuple(held[1])}>"
        return held if kind == "r" else "<value>"

    def aside(self, held: dict) -> str:
        """By what the change made otherwise of it ("say", varying.told_apart), or as "…"."""
        what = held.get("say")
        if what is None:
            return "…"
        kind = held.get("type")
        named = f"a {kind[2]}" if isinstance(kind, list) else _A_KIND.get(kind or "", "a value")
        if what == "type":
            return f"<{named}>"
        if what == "len":
            unit = "character" if kind == "str" else "item"
            looks = next((held[look] for look in varying.LOOKS if look in held), "") if held["len"] <= 40 else ""
            return f"<{named} of {held['len']} {unit}{'' if held['len'] == 1 else 's'}{f', like {looks!r}' if looks else ''}>"
        if what == "items":
            return f"<{', '.join(value(json.loads(item), self) for item in held['items'])} in any order>"
        return f"<{named} like {held[what]!r}>"


_A_KIND = {"str": "a text", "int": "an int", "bool": "a bool", "NoneType": "None", "f": "a float", "l": "a list", "t": "a tuple", "d": "a dict", "s": "a set",
           "fs": "a frozenset", "b": "bytes", "dt": "a datetime", "date": "a date", "td": "a timedelta", "dec": "a Decimal", "path": "a Path"}


def value(recipe: dict, imp: Imports) -> str:
    """Python source that rebuilds a recorded value."""
    (key, val), = recipe.items()
    if key == "v":
        return repr(val)
    if key == "f":
        if val in ("nan", "inf", "-inf"):
            return f'float("{val}")'
        if not (isinstance(val, str) and _FLOAT.fullmatch(val)):
            raise NotRenderable(f"{val!r} is not a number")
        return val
    if key == "b":
        return repr(bytes.fromhex(val))
    if key in ("l", "it"):
        inner = "[" + ", ".join(value(x, imp) for x in val) + "]"
        return f"iter({inner})" if key == "it" else inner
    if key == "t":
        items = [value(x, imp) for x in val]
        return f"({items[0]},)" if len(items) == 1 else "(" + ", ".join(items) + ")"
    if key == "s":
        return "{" + ", ".join(value(x, imp) for x in val) + "}" if val else "set()"
    if key == "fs":
        return "frozenset({" + ", ".join(value(x, imp) for x in val) + "})" if val else "frozenset()"
    if key == "d":
        return "{" + ", ".join(f"{value(k, imp)}: {value(v, imp)}" for k, v in val) + "}"
    if key == "e":
        return f"{imp.name(val[0], val[1])}.{_name(val[2], dotted=False)}"
    if key == "ref":  # a class or function itself
        return imp.name(val[0], val[1])
    if key == "lam":  # a function your code calls back
        return "lambda first, *args, **kwargs: first" if val[0] == "arg" else \
            f"lambda *args, **kwargs: {value(val[1], imp)}"
    if key == "nd":  # a NumPy array
        made = f"{imp.module('numpy')}.array({value(val[2], imp)}, dtype={val[0]!r})"
        return made if _nested_shape(val[2]) == list(val[1]) else f"{made}.reshape({tuple(val[1])!r})"
    if key == "mock":  # a callback that records its calls, or a method that does
        mock = f"{imp.module('unittest.mock')}.{'AsyncMock' if 'awaited' in val.get('how', ()) else 'Mock'}"
        if "raise" in val:
            module, qualname, message = val["raise"]
            return f"{mock}(side_effect={imp.name(module, qualname)}({message!r}))"
        return f"{mock}(return_value={value(val['ret'], imp)})"
    if key == "magic":  # an object with these attributes that can be looped over, or entered by a with
        held, does = val
        names = [*held, *does, *(["__exit__"] if "__enter__" in does else [])]
        given = [f"spec={names!r}", *(f"{_name(name, dotted=False)}={value(one, imp)}" for name, one in held.items())]
        special = ", ".join(f"{name + '.return_value'!r}: {value(one, imp)}" for name, one in does.items())
        return f"{imp.module('unittest.mock')}.MagicMock({', '.join(given)}, **{{{special}}})"
    if key == "ng":  # a NumPy number; numpy.bool went from NumPy 1.24 to 2.0
        return f"{imp.module('numpy')}.{_name('bool_' if val[0] == 'bool' else val[0], dotted=False)}" \
               f"({value(val[1], imp)})"
    if key in ("new", "dc"):
        args = ", ".join(f"{_name(k, dotted=False)}={value(v, imp)}" for k, v in val[2].items())
        return f"{imp.name(val[0], val[1])}({args})"
    if key == "nt":
        return f"{imp.name(val[0], val[1])}(" + ", ".join(value(x, imp) for x in val[2]) + ")"
    if key == "obj":  # an object your test passed, made from its state: by cls.__new__, or by a call ("call")
        if val[4:] not in ([], ["call"]):
            raise NotRenderable(f"an object made by {val[4:]!r}")
        given = [value(a, imp) for a in (val[3] if len(val) > 3 else [])]
        made, state = imp.name(val[0], val[1]), value(val[2], imp)
        if val[4:]:
            imp.helpers["_given_state"] = GIVEN_STATE
            return f"_given_state({made}({', '.join(given)}), {state})"
        imp.helpers["_restored"] = RESTORED
        return f"_restored({made}, {state}{''.join(', ' + g for g in given)})"
    if key == "newp":  # a call to the class, as your tests make one
        given = [value(a, imp) for a in val[2]] + [f"{_name(k, dotted=False)}={value(v, imp)}"
                                                   for k, v in val[3].items()]
        return f"{imp.name(val[0], val[1])}({', '.join(given)})"
    if key == "call":  # a factory of yours that takes nothing
        return f"{imp.name(val[0], val[1])}()"
    if key == "dec":
        return f"{imp.name('decimal', 'Decimal')}({val!r})"
    if key == "frac":
        return f"{imp.name('fractions', 'Fraction')}({val!r})"
    if key == "date":
        day = datetime.date.fromisoformat(val)
        return f"{imp.name('datetime', 'date')}({day.year}, {day.month}, {day.day})"
    if key == "dt":
        return f"{imp.name('datetime', 'datetime')}.fromisoformat({val!r})"
    if key == "td":
        return f"{imp.name('datetime', 'timedelta')}(seconds={val!r})"
    if key == "path":
        return f"{imp.name('pathlib', 'Path')}({val!r})"
    if key == varying.VARIES:
        return imp.aside(val)
    if key == "io" and val[0] in ("io", "_io") and val[1] in ("StringIO", "BytesIO") and isinstance(val[2], dict):
        return f"{imp.name('io', val[1])}({value(val[2], imp)})"  # an in-memory stream, holding what it held
    if key == "o" and val[:2] == ["types", "SimpleNamespace"] and val[2] is not None and not in_part(recipe):  # equal to another with the same attributes
        return value({"new": [*val[:2], {name["v"]: held for name, held in val[2]["d"]}]}, imp)
    return imp.other(key, val)


def _nested_shape(recipe) -> list:
    """The shape numpy.array gives the values a recipe writes: lists nest, an empty one ends it."""
    shape = []
    while isinstance(recipe, dict) and "l" in recipe:
        shape.append(len(recipe["l"]))
        if not recipe["l"]:
            break
        recipe = recipe["l"][0]
    return shape


def _whole(recipe: dict) -> str:
    """A value as readable text for reports, however long."""
    try:
        return value(recipe, _Words())
    except NotRenderable:
        return "<value>"


def text(recipe: dict, limit: int = 80) -> str:
    """A value as short readable text for reports."""
    return _short(_whole(recipe), limit)


def contrast(a: dict, b: dict, limit: int = 80) -> tuple[str, str]:
    """Two values as short text. If they start alike for longer than ``limit`` allows, each is shown
    from near the first place they differ, so the reader sees the difference instead of a shared start."""
    return _cut(_whole(a), _whole(b), limit)


def told_as(name: str, call: list, instead: list | None, limit: int = 120) -> str:
    """A call an object got, as code would write it. ``instead``: the one it got from the other version, if any: of two long ones, what
    they start alike with is cut."""
    said, other = (", ".join([*map(_whole, one[0].get("t", ())), *(f"{key.get('v')}={_whole(value)}" for key, value in one[1].get("d", ()))])
                   for one in (call, instead or call))
    return f"{name}({_cut(said, other, limit)[0]})"


def _cut(full_a: str, full_b: str, limit: int) -> tuple[str, str]:
    """Two texts cut to so many characters: from the start, or from near where they first differ."""
    same = next((i for i, (x, y) in enumerate(zip(full_a, full_b)) if x != y), min(len(full_a), len(full_b)))
    if (len(full_a) <= limit and len(full_b) <= limit) or same < limit - 20:
        return _short(full_a, limit), _short(full_b, limit)
    start, width = same - limit // 3, limit - 6

    def cut(full: str) -> str:
        return "..." + full[start:start + width] + ("..." if start + width < len(full) else "")

    return cut(full_a), cut(full_b)


def _reached(expr: str, way: list, imp: Imports) -> str:
    """The source of what is at the end of a way."""
    for step, *more in way:
        if step == "attr":
            expr = f"{expr}.{_name(more[0], dotted=False)}"
        elif step == "item":
            expr = f"{expr}[{value(more[0], imp)}]"
        elif step == "sub":  # what a text looks like (varying.LOOKS)
            expr = f"{imp.module('re')}.sub({more[0]!r}, {more[1]!r}, {expr})"
        else:
            expr = f"type({expr}).{more[0]}" if step == "type" else f"{step}({expr})"
    return expr


def _at_places(expr: str, places: list | None, imp: Imports) -> list[str]:
    """Lines asserting what is at each of these places (apart.shown) of what ``expr`` gives. No place: the call alone, where it is one."""
    if places is None:
        raise NotRenderable("what differs can't be written as code")
    if not places:
        return [] if expr.isidentifier() else [expr]
    lines, given = [], all(way[:1] == [["list"]] for way, _ in places)  # an iterator gives what it has once
    if len(places) > 1 and (given or not expr.isidentifier()):
        lines, expr = [f"result = {f'list({expr})' if given else expr}"], "result"
        places = [[way[1:] if given else way, held] for way, held in places]
    for way, held in places:
        if way and way[-1][0] == "has":
            lines.append(f"assert {value(way[-1][1], imp)} {'in' if held['v'] else 'not in'} {_reached(expr, way[:-1], imp)}")
        else:
            lines += assertion(_reached(expr, way, imp), {"k": "ok", "r": held}, imp)
    return lines


def _short(full: str, limit: int) -> str:
    return full if len(full) <= limit else full[: limit - 3] + "..."


def _same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _var(name: str, taken: set[str]) -> str:
    base = name if name.isidentifier() and not keyword.iskeyword(name) else "arg"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}{n}", n + 1
    taken.add(candidate)
    return candidate


def _waiting(way: str, made: str, imp: Imports) -> str:
    """The source of a call, waited for as ``way`` says (engine._awaits): "run", a coroutine, or anything else to wait for by a helper;
    or in words, as an async function of yours would have it (said)."""
    if way in ("", "await", "each"):
        return f"await {made}" if way == "await" else f"[item async for item in {made}]" if way else made
    if way != "run":
        imp.helpers["_waited"] = WAITED
        imp.module("inspect")
        made = f"_waited({made})"
    return f"{imp.module('asyncio')}.run({made})"


def said(meta: dict) -> dict:
    """``meta``, for a call as text: ``await total(3)`` where the test has ``asyncio.run(total(3))``."""
    return dict(meta, awaits={"run": "await", "wait": "await", "items": "each"}.get(meta.get("awaits", ""), ""))


def spoken(meta: dict, row: list) -> str:
    """A call as a report says it, with the object that a method is called on written out: ``Price(amount=3).rate(2)``."""
    imp = Imports()
    return _bare(call(said(meta), row, imp, given={0: value(row[0], imp)} if meta["kind"] in ("method", "property") else None)[1])


def _text(meta: dict, row: list, expr: str, as_vars=()) -> str:
    """The call as text: ``expr``, as the test makes it, or as you would await it."""
    return call(said(meta), row, Imports(), as_vars)[1] if meta.get("awaits") else _bare(expr)


# How code calls special methods: {0} is the object, {1} what it is handed. The harness calls them so (_harness.SPOKEN).
SPOKEN = {
    "__len__": "len({0})", "__str__": "str({0})", "__repr__": "repr({0})", "__bool__": "bool({0})", "__int__": "int({0})",
    "__float__": "float({0})", "__iter__": "iter({0})", "__next__": "next({0})", "__reversed__": "reversed({0})", "__hash__": "hash({0})",
    "__abs__": "abs({0})", "__neg__": "(-{0})", "__getitem__": "{0}[{1}]", "__contains__": "({1} in {0})", "__eq__": "({0} == {1})",
    "__ne__": "({0} != {1})", "__lt__": "({0} < {1})", "__le__": "({0} <= {1})", "__gt__": "({0} > {1})", "__ge__": "({0} >= {1})",
    "__add__": "({0} + {1})", "__sub__": "({0} - {1})", "__mul__": "({0} * {1})", "__truediv__": "({0} / {1})", "__floordiv__": "({0} // {1})",
    "__mod__": "({0} % {1})", "__and__": "({0} & {1})", "__or__": "({0} | {1})"}


def _spoken(meta: dict, owner: str, args: list[str]) -> str | None:
    """A call of a special method as code writes it, or None where it has no such form: ``with cart:`` does more than call __enter__."""
    written = SPOKEN.get(meta["qualname"].rpartition(".")[2], "")
    if not written or len(args) != ("{1}" in written) or any(p["kind"] not in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD") for p in meta["params"][1:]):
        return None
    if written[0] == "(":  # an operator binds what is beside it
        args = [arg if isinstance(ast.parse(arg, mode="eval").body, _WHOLE) else f"({arg})" for arg in args]
    return written.format(owner, *args)


_WHOLE = (ast.Constant, ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.List, ast.Dict, ast.Set, ast.Tuple, ast.UnaryOp)


def _bare(text: str) -> str:
    """A call as text, without the parentheses that a line of a test needs around it: not those of ``(await price(3)).tax()``."""
    if text[:1] != "(":
        return text
    try:
        ast.parse(text[1:-1], mode="eval")
    except SyntaxError:
        return text
    return text[1:-1]


def call(meta: dict, row: list, imp: Imports, as_vars=(), given=None) -> tuple[list[str], str, dict[int, str]]:
    """Setup lines, the call expression, and variable names for the arguments listed in ``as_vars``. ``given`` maps
    argument positions to source written in their place: a value the test has already worked out (``once``). A call to wait for is
    written so (_waiting)."""
    module, qualname, kind, params = meta["module"], meta["qualname"], meta["kind"], meta["params"]
    given = given or {}
    setup: list[str] = []
    names: dict[int, str] = {}
    taken = {"obj", "result", "pytest", "math", "once", "decoded", "programs", "contextlib", "asyncio", "inspect", *KEPT}
    way = meta.get("awaits", "")
    start, owner = 0, ""
    if kind in ("method", "property"):
        cls, method = qualname.split(".")  # one name each: the harness skips the functions of nested classes
        if 0 in given:  # called on a value the test worked out, not on a new object
            owner = given[0]
        else:
            setup.append(f"obj = {value(row[0], imp)}")
            names[0] = owner = "obj"
            imp.name(module, cls)
        callee, start = owner if method == "__call__" and kind == "method" else f"{owner}.{_name(method)}", 1
        if kind == "property":  # read, not called
            return setup, _waiting(way, callee, imp), names
    elif kind == "init":
        callee = imp.name(module, qualname.split(".")[0])
    else:
        callee = imp.name(module, qualname)
    args, by_name = [], False
    # values in *args: every argument before them is passed by place, so none may be left out at its default
    spread = any(params[i]["kind"] == "VAR_POSITIONAL" and (row[i] != {"t": []} or i in given or i in as_vars)
                 for i in range(start, len(params)))
    # one that can't be passed by name is left out at its default only where none after it takes a place
    upto = max((i for i in range(start, len(params)) if params[i]["kind"] in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD") and (
        i in given or i in as_vars or params[i].get("default") is None or not _same(row[i], params[i]["default"]))), default=-1)
    for i in range(start, len(params)):
        param, recipe = params[i], row[i]
        if param["kind"] in ("VAR_POSITIONAL", "VAR_KEYWORD"):
            star = "*" if param["kind"] == "VAR_POSITIONAL" else "**"
            if i in given:
                args.append(f"{star}{given[i]}")
            elif i in as_vars:
                names[i] = _var(param["name"], taken)
                setup.append(f"{names[i]} = {value(recipe, imp)}")
                args.append(f"{star}{names[i]}")
            else:
                args += _spread(param["kind"], recipe, imp)
            continue
        if i in given:
            source = given[i]
        elif i in as_vars:
            names[i] = _var(param["name"], taken)
            setup.append(f"{names[i]} = {value(recipe, imp)}")
            source = names[i]
        elif (i > upto or param["kind"] != "POSITIONAL_ONLY") and param.get("default") is not None and _same(recipe, param["default"]) \
                and not (spread and param["kind"] in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD")):
            by_name = True  # left at its default, so later arguments are passed by name
            continue
        else:
            source = value(recipe, imp)
        if param["kind"] == "KEYWORD_ONLY" or by_name:  # a signature lists positional-only parameters first
            args.append(f"{_name(param['name'], dotted=False)}={source}")
        else:
            args.append(source)
    made = _spoken(meta, owner, args) if kind == "method" else None
    return setup, _waiting(way, made or f"{callee}({', '.join(args)})", imp), names


def _spread(kind: str, recipe: dict, imp: Imports) -> list[str]:
    """What a call passes in ``*args``, each value by place, or in ``**kwargs`` (see _keywords)."""
    (key, val), = recipe.items()
    if kind == "VAR_POSITIONAL":
        return [value(x, imp) for x in val] if key == "t" else [f"*{value(recipe, imp)}"]
    return _keywords(recipe, imp)


def _keywords(recipe: dict, imp: Imports) -> list[str]:
    """What a call passes in ``**kwargs``: each value by its name, or in a dict where a name is no identifier."""
    (key, val), = recipe.items()
    if key != "d":
        return [f"**{value(recipe, imp)}"]
    plain, odd = [], []
    for name, item in val:
        word = name.get("v")  # a key recorded as a plain value: a name if it is text that is one
        if isinstance(word, str) and word.isidentifier() and not keyword.iskeyword(word):
            plain.append(f"{word}={value(item, imp)}")
        else:
            odd.append(f"{value(name, imp)}: {value(item, imp)}")
    return plain + (["**{" + ", ".join(odd) + "}"] if odd else [])


def _calls_check(expr: str, val: list, imp: Imports) -> list[str]:
    """Lines asserting how a Mock was called: how many times, then each call's arguments, where they can be
    written (only the first 50 were recorded one by one)."""
    count, kept = val[:2]
    lines = [f"assert {expr}.call_count == {count}"]
    if not kept:
        return lines
    try:
        listed = "[" + ", ".join(_mock_call(c, imp) for c in kept) + "]"
    except NotRenderable:
        return lines  # what it was given can't be written, but how often it was called can
    return lines + [f"assert {expr}.call_args_list{'' if count == len(kept) else f'[:{len(kept)}]'} == {listed}"]


def _mock_call(recorded: list, imp: Imports) -> str:
    """One recorded call as unittest.mock.call(...)."""
    args, kwargs = recorded
    if "t" not in args or "d" not in kwargs:
        raise NotRenderable("a call recorded in part")
    mock, anything, written = imp.module("unittest.mock"), [], []

    def one(held: dict) -> str:
        try:
            written.append(value(held, imp))
        except NotRenderable:  # an object of yours, or a list your code changed after the call
            anything.append(held)
            return f"{mock}.ANY"
        return written[-1]

    given = [one(held) for held in args["t"]] + [f"{_name(key['v'], dotted=False)}={one(held)}" if _is_keyword(key) else ""
                                                 for key, held in kwargs["d"]]
    if anything and not written or "" in given:
        raise NotRenderable("nothing it was given can be written")
    return f"{mock}.call({', '.join(given)})"


def _is_keyword(key: dict) -> bool:
    word = key.get("v")
    return isinstance(word, str) and word.isidentifier() and not keyword.iskeyword(word)


def _told_lines(expr: str, recorded: dict, imp: Imports) -> list[str]:
    """Lines asserting what an argument was left as, where it holds mocks: what each was told, and its other attributes. Without what
    the other version left the same (told.differing), and of a mock that the code only asked, without how often."""
    (key, val), = recorded.items()
    if key == "trunc":
        return []
    if key == "calls":
        own, more = _calls_check(expr, val, imp) if val[1] is not None else [], val[2] if len(val) > 2 else {}
        waited = [f"assert {expr}.await_count == {more['awaited']}"] if "awaited" in more else []
        return (own[1:] or own) + waited + (_told_lines(f"{expr}.return_value", more["gives"], imp) if more.get("gives") else [])
    if key == "o" and val[2] is not None:
        return [line for name, held in told.by_name(val[2].get("d", ())).items() for line in _told_lines(f"{expr}.{_name(name, dotted=False)}", held, imp)]
    if key == "d":
        return [line for name, held in val for line in _told_lines(f"{expr}[{value(name, imp)}]", held, imp)]
    if key in ("l", "t"):
        return [line for at, held in enumerate(val) for line in _told_lines(f"{expr}[{at}]", held, imp)]
    return assertion(expr, {"k": "ok", "r": recorded}, imp)


def _holds(recipe, key: str) -> bool:
    """Whether a recipe holds a value of kind ``key`` anywhere inside it."""
    if isinstance(recipe, dict):
        return key in recipe or any(_holds(v, key) for v in recipe.values())
    if isinstance(recipe, list):
        return any(_holds(v, key) for v in recipe)
    return False


def _has_nan(recipe) -> bool:
    if isinstance(recipe, dict):
        if recipe.get("f") == "nan":
            return True
        return any(_has_nan(v) for v in recipe.values())
    if isinstance(recipe, list):
        return any(_has_nan(v) for v in recipe)
    return False


MOST_PRINTED = 1500  # characters a test spells out of what a call prints


def _printed(said: str | None) -> list[str]:
    """Lines asserting what the calls before them printed, line for line as it looks."""
    if said is None or len(said) > MOST_PRINTED:
        raise NotRenderable("what it prints fills pages")
    return _is_text("capsys.readouterr().out", said)


def _is_text(expr: str, said: str) -> list[str]:
    """Lines asserting that ``expr`` gives a text, line for line as it looks."""
    lines = said.splitlines(keepends=True)
    if len(lines) < 2:
        return [f"assert {expr} == {said!r}"]
    return [f"assert {expr} == (", *(f"    {line!r}" for line in lines), ")"]


MOST_WRITTEN = 1500  # characters of a file that a test spells out
KEPT = ("kept", "kept_2", "kept_3")  # what a test names the files as they were


def _written(files: dict, imp: Imports, folder: str = "") -> tuple[list[str], list[str]]:
    """Lines asserting what a call leaves in files, by their names (_files.View.contents), and the lines before it that these need: a file that
    it is to leave alone is read first. folder: the one the test runs in, inside your project, which the names start from."""
    first: list[str] = []
    lines: list[str] = []

    def path(name: str) -> str:
        if folder and not name.startswith((f"{folder}/", "~/")):
            raise NotRenderable("the test runs in a folder that doesn't hold it")
        return f"{imp.name('pathlib', 'Path')}({name[len(folder) + 1:] if folder and name[0] != '~' else name!r})" + (
            ".expanduser()" if name.startswith("~/") else "")

    for name, held in files.items():
        if held is None:
            raise NotRenderable("what stands in that file can't be written down")
        at = path(name)
        kind, value = held[0], held[1] if len(held) > 1 else ""
        if len(value) > MOST_WRITTEN:
            raise NotRenderable("what it writes fills pages")
        if kind == "as it was":
            first.append(f"{KEPT[len(first)]} = {at}.read_bytes()")
            lines.append(f"assert {at}.read_bytes() == {KEPT[len(first) - 1]}")
            continue
        read = f'{at}.read_text(encoding="utf-8")'
        if kind == "link":
            lines.append(f"assert {at}.resolve() == {path(value)}.resolve()")
        elif kind == "text" and (parsed := _parsed(value)) is not None:
            lines.append(f"assert {imp.module('json')}.loads({read}) == {parsed!r}")
        elif kind == "text":
            lines += _is_text(read, value)
        else:
            lines.append({"gone": f"assert not {at}.exists()", "folder": f"assert {at}.is_dir()", "other": f"assert {at}.exists()"}.get(kind) or
                         f"assert {at}.read_bytes() == {bytes.fromhex(value)!r}")
    return first, lines


def _parsed(text: str):
    """What a text says as JSON, where that is a list or a dict that Python writes the same way; else None."""
    try:
        found = json.loads(text)
        return found if isinstance(found, (dict, list)) and ast.literal_eval(repr(found)) == found else None
    except (ValueError, SyntaxError, RecursionError):
        return None


def assertion(expr: str, outcome: dict, imp: Imports) -> list[str]:
    """Lines asserting that ``expr`` behaves as ``outcome`` recorded."""
    if outcome["k"] == "raise":
        holds = assertion("caught.value", {"k": "ok", "r": outcome["holds"]}, imp) if "holds" in outcome else []
        return [f"with {imp.module('pytest')}.raises({imp.name(*outcome['x'])}){' as caught' * bool(holds)}:", f"    {expr}", *holds]
    if outcome["k"] != "ok":
        raise NotRenderable(f"a {outcome['k']} outcome cannot be asserted")
    result = outcome["r"]
    (key, val), = result.items()
    if key == "at":  # of a value that can't be written whole, where it differs from the other version's
        return _at_places(expr, val, imp)
    if key == "f" and val == "nan":
        return [f"assert {imp.module('math')}.isnan({expr})"]
    if key == "nd":  # a NumPy array: its dtype, then its values, NaN equal to NaN, and its shape
        np, got = imp.module("numpy"), expr if expr.isidentifier() else "result"
        return ([] if got == expr else [f"result = {expr}"]) + [
            f"assert {got}.dtype == {np}.dtype({val[0]!r})", f"{np}.testing.assert_array_equal({got}, {value(result, imp)})"]
    if key == "calls" and len(val) == 2 and val[1] is not None:  # a Mock it was handed: how many calls it got, then what each was given
        return _calls_check(expr, val, imp)
    if told.holds(result):  # an object with mocks in it, or a method's own
        lines = _told_lines(expr, result, imp)
        if not lines:
            raise NotRenderable("nothing that can be written differs in what it was told")
        return lines
    if _holds(result, "nd"):  # arrays in a list, tuple or dict, which == can't compare
        return [f"{imp.module('numpy')}.testing.assert_equal({expr}, {value(result, imp)})"]
    if _has_nan(result):
        raise NotRenderable("NaN inside a container never equals itself")
    if key == "r":
        return [f"assert repr({expr}) == {val!r}"]
    if key == "it":
        return [f"assert list({expr[5:-1] if expr.startswith('iter(') else expr}) == {value({'l': val}, imp)}"]
    if key == "o":
        if val[2] is None:
            raise NotRenderable("an object without readable attributes")
        return [f"assert vars({expr}) == {value(val[2], imp)}"]
    if key == "io":  # a file or stream, recorded without reading it (see _harness._stream)
        got = expr if expr.isidentifier() else "result"
        return ([] if got == expr else [f"result = {expr}"]) + [f"assert {_stream_check(got, val[2], imp)}"]
    if key == "v" and (val is None or isinstance(val, bool)):
        return [f"assert {expr} is {val!r}"]
    return [f"assert {expr} == {value(result, imp)}"]


def _stream_check(got: str, held, imp: Imports) -> str:
    """What a proof asserts of a recorded stream: what an in-memory one holds, or a file's mode, or that it is
    closed."""
    if isinstance(held, dict):
        return f"{got}.getvalue() == {value(held, imp)}"
    if held == "closed":
        return f"{got}.closed"
    if isinstance(held, str) and held not in ("open", "trunc"):
        return f"not {got}.closed and {got}.mode == {held!r}"
    raise NotRenderable("a stream recorded without its mode or what it holds")


def body(meta: dict, row: list, expect: dict, imp: Imports, check_args: dict | None = None) -> tuple[list[str], str]:
    """Test body asserting ``expect``, plus the call as readable text.

    ``check_args`` maps argument positions to the state each should be left in,
    for functions whose behaviour is a change to their arguments, "ran" to
    the programs it should ask for (_asked), "out" to what it should print,
    "files" to what it should leave in files, by name, "result" to what is
    asserted of a result that can't be written whole (apart.shown), and
    "error" to what the error it raises should hold.
    """
    shown = {"out", "files"} & {*(check_args or {})}
    if shown:
        lines, text = body(meta, row, expect, imp, {k: v for k, v in (check_args or {}).items() if k not in shown})
        if expect["k"] == "ok" and expect["r"] == {"v": None} and lines[-1].startswith("assert ") and lines[-1].endswith(" is None"):
            lines[-1] = lines[-1][len("assert "):-len(" is None")]  # printing, or writing, is all it does
        if "out" in shown:
            imp.fixtures.append("capsys")
            lines += _printed((check_args or {})["out"])
        first, checks = _written((check_args or {})["files"], imp, meta.get("folder") or "") if "files" in shown else ([], [])
        return [*first, *lines, *checks], text
    asks = (check_args or {}).get("ran")
    expect = as_shown(expect, check_args)
    positions = _positions(check_args)
    setup, expr, names = call(meta, row, imp, as_vars=set(positions))  # a method's own object is `obj` (see call)
    text = _text(meta, row, expr, set(positions))
    if asks:
        checked = _asking(expr, expect, imp, asks) if not positions else [
            *(_kept(expr, expect, imp) if expect["k"] == "ok" else assertion(expr, expect, imp)), _asked(asks)]
        return [*setup, *checked, *(line for index, state in sorted(positions.items())
                                    for line in assertion(names[index], {"k": "ok", "r": state}, imp))], text
    if not positions:
        return setup + assertion(expr, expect, imp), text
    if expect["k"] == "raise":  # it raised: then how it left what it was handed (how often it called a callback)
        lines = setup + assertion(expr, expect, imp)
    else:
        lines = setup + _kept(expr, expect, imp)
    for index, state in sorted(positions.items()):
        lines += assertion(names[index], {"k": "ok", "r": state}, imp)
    return lines, text


def as_shown(expect: dict, check_args: dict | None) -> dict:
    """An outcome with what a test asserts of its result in the result's place, where that can't be written whole (apart.shown), and of
    the error it raised ("holds"), where the other version's holds something else."""
    asserted = {name: (check_args or {})[key] for name, key in (("r", "result"), ("holds", "error")) if key in (check_args or {})}
    return {**expect, **asserted} if asserted else expect


def _positions(check_args: dict | None) -> dict[int, dict]:
    """The arguments that a test checks, by place, each with the state it should be left in."""
    return {int(k): v for k, v in (check_args or {}).items() if k not in ("ran", "out", "files", "result", "error")}


def _kept(expr: str, expect: dict, imp: Imports) -> list[str]:
    """Lines that make a call whose arguments are looked at after it, and assert what it gives."""
    return [expr] if expect["r"] == {"at": []} else [f"result = {expr}", *assertion("result", expect, imp)]


def _asked(asks: dict) -> str:
    """The line that asserts which programs a call asked for, from the list conftest.py keeps (_PROGRAMS). asks: the commands
    ("told"), or how many there are ("count") where they differ from one like call to the next; the first of them only ("upto");
    in no order of their own ("sorted"); one that only looks, which the list leaves out ("looked"). See engine._asks."""
    if "count" in asks:
        return f"assert len(programs) == {asks['count']}"
    upto = "" if asks["upto"] is None else f"[:{asks['upto']}]"
    besides = f"  # besides those that only look: `{asks['looked']}`" if asks["looked"] and asks["looked"].isprintable() else ""
    return f"assert {'sorted(programs)' if asks['sorted'] else 'programs'}{upto} == {asks['told']!r}{besides}"


def _asking(expr: str, expect: dict, imp: Imports, asks: dict) -> list[str]:
    """Lines asserting what a call does, and which programs it asks for. These alone where the rest came of what one of them would
    have said, or can't be written as Python."""
    rests = any(kind == "answer" for kind, *_ in expect.get("lacks") or ())
    try:
        lines = [] if rests else assertion(expr, expect, imp)
    except NotRenderable:
        lines = [expr] if expect["k"] == "ok" else []
    why = "what it does next depends on a program's answer, and none starts" if rests else "it raises"
    return [*(lines or [f"with {imp.module('contextlib')}.suppress(Exception, SystemExit):  # {why}", f"    {expr}"]), _asked(asks)]


def law_lines(meta: dict, row: list, law: str, info: dict, imp: Imports,
              check_args: dict | None = None) -> tuple[list[str], str]:
    """A test body asserting, on ``row``, a law the old version kept (see _harness.law_plan), and the call as text.
    ``info`` is what the harness said of the law; ``check_args``, for "pure", the arguments the new version changes,
    each with the state the old one left it in."""
    setup, expr, _ = call(meta, row, imp)
    text = _text(meta, row, expr)
    if law == "idem":
        _, again, _ = call(meta, row, imp, given={0: "once"})
        return [*setup, f"once = {expr}", f"assert {again} == once"], text
    if law == "undo":
        at, partner = info["at"], _partner(meta, row, info, imp)
        if info["does"]:
            return [*setup, f"assert {partner(expr)} == {value(row[at], imp)}"], text
        _, again, _ = call(meta, row, imp, given={at: partner("decoded")})
        return [*setup, f"decoded = {expr}", f"assert {again} == decoded"], text
    if law == "alike":
        made = expr if meta["kind"] == "init" else value(row[0], imp)
        return [f"a = {made}", f"b = {made}", "assert a == b", "assert hash(a) == hash(b)"], made
    if law == "eqhash":
        first, second = value(row[0], imp), value(row[1], imp)
        return [f"a = {first}", f"b = {second}", "assert not (a == b) or hash(a) == hash(b)"], f"{first} == {second}"
    if law == "comm":
        _, swapped, _ = call(meta, [row[1], row[0], *row[2:]], imp)
        return [*setup, f"assert {expr} == {swapped}"], text
    if law == "pure":
        own = {0} if meta["kind"] in ("method", "property") else set()
        positions = {k: v for k, v in _positions(check_args).items() if k not in own}
        if not positions:
            raise NotRenderable("the new version changes no argument it is handed")
        setup, named, names = call(meta, row, imp, as_vars=set(positions))
        lines = [*setup, named]
        for index, state in sorted(positions.items()):
            lines += assertion(names[index], {"k": "ok", "r": state}, imp)
        return lines, text
    raise NotRenderable(f"no law named {law!r}")


def _partner(meta: dict, row: list, info: dict, imp: Imports) -> Callable[[str], str]:
    """The call of the function that undoes the one checked, or that it undoes, around a value's source."""
    name, on = _name(info["partner"], dotted=False), info["on"]
    way = info.get("awaits", "")
    if on == "self":
        return lambda inner: _waiting(way, f"{inner}.{name}()", imp)
    if on == "object":
        made = value(row[0], imp)
        return lambda inner: _waiting(way, f"{made}.{name}({inner})", imp)
    owner = imp.name(meta["module"], name if on == "module" else meta["qualname"].split(".")[0])
    callee = owner if on == "module" else f"{owner}.{name}"
    return lambda inner: _waiting(way, f"{callee}({inner})", imp)


def earlier(meta: dict, rows: list, imp: Imports) -> list[str]:
    """The calls a test makes before the one it is about, for what they leave behind (engine._earlier). What a generator gives is read
    through: none of its code runs before."""
    lines = []
    for row in rows:
        setup, expr, _ = call(meta, row, imp)
        lines += [*setup, f"list({expr})" if meta.get("streams") else expr]
    return lines


def _object(recipe: dict, imp: Imports, saying=dict) -> tuple[list[str], str]:
    """The lines before an object that a call of your code makes, or changes (_harness._made_by), and the object as source: ``price(3)``, or
    ``cart`` after ``cart = Cart()`` and ``add(cart, 3)``. Any other is a value. ``saying``: what the call is made of (said)."""
    if "made" not in recipe:
        return [], value(recipe, imp)
    how = recipe["made"]
    meta, row, at = saying(how["call"]), how["row"], how["at"]
    if at is None:
        lines, expr, _ = call(meta, row, imp, given={0: value(row[0], imp)} if meta["kind"] in ("method", "property") else None)
        expr = f"({expr})" if expr.startswith("await ") else expr
    else:
        lines, made, names = call(meta, row, imp, as_vars={at})
        lines, expr = [*lines, made], names[at]
    return lines, _reached(expr, how["way"], imp)


def sequence(self_recipe, steps: list, expect: dict, imp: Imports, asks: dict | None = None) -> tuple[list[str], str]:
    """A test body that builds one object, calls its methods in turn, and asserts what the last call
    gives: ``steps`` are (meta, arguments) for each call. ``asks``: the programs all of them ask for (_asked). Also the calls
    as one line of text."""
    (lines, owner), (shown, named) = _object(self_recipe, imp), _object(self_recipe, Imports(), said)
    if "made" not in self_recipe or len(steps) > 1 and not owner.isidentifier():
        lines, shown = [*lines, f"obj = {owner}"], [*shown, f"obj = {_bare(named)}"]
        owner = named = "obj"
    for n, (meta, args) in enumerate(steps):
        meta, row = dict(meta, kind="property" if meta.get("kind") == "property" else "method"), [self_recipe, *args]
        expr = call(meta, row, imp, given={0: owner})[1]
        shown.append(_bare(call(said(meta), row, Imports(), given={0: named})[1]))
        lines += [expr] if n < len(steps) - 1 else _asking(expr, expect, imp, asks) if asks else assertion(expr, expect, imp)
    return lines, "; ".join(shown)


def module_text(doc: list[str], name: str, lines: list[str], imp: Imports,
                decorators: tuple[str, ...] | list[str] = (), changes: list[str] | None = None, folder: str = "",
                gone: list[str] | None = None, programs: bool = False, ends: int | None = 0) -> str:
    """A complete test file. changes: the files its call changes; folder: the one it runs in, inside your project; gone: what it
    runs without; ends: how each program its call asks for ends (_constants). programs: whether it asks for any, none of which is
    to start (_PROGRAMS). Raises NotRenderable if the result would not be valid Python."""
    handed = list(dict.fromkeys([*(["programs"] if programs else []), *imp.fixtures]))
    for fixture in handed:
        if imp.binds(fixture):
            raise NotRenderable(f"something of yours is called {fixture}, as what the test is handed is")
    for helper in imp.helpers:
        if imp.binds(helper):
            raise NotRenderable(f"something of yours is called {helper}, as a function the test defines is")
    doc_text = "\n".join(doc).replace('"""', "'''").rstrip("\\")
    parts = ['r"""' + doc_text, '"""', ""]
    imports = imp.lines()
    if imports:
        parts += imports + ["", ""]
    said = _constants(changes, folder, gone, ends)
    if said:
        parts[-1 if imports else len(parts):] = [*said, "", ""]
    for helper in imp.helpers.values():
        parts += [helper, "", ""]
    parts += [*decorators, f"def {name}({', '.join(handed)}):"] + [("    " + line) if line else "" for line in lines]
    source = "\n".join(parts) + "\n"
    try:
        ast.parse(source)
    except SyntaxError as exc:
        raise NotRenderable(f"the generated test would not parse: {exc.msg}") from None
    return source


def crash_lines(meta: dict, row: list, outcome: dict, imp: Imports) -> tuple[list[str], str]:
    """A test body that just makes the call: on your code it raises, so the test fails."""
    setup, expr, _ = call(meta, row, imp)
    note = _name(outcome["x"][1]) + (f": {' '.join(outcome['msg'].split())[:70]}" if outcome.get("msg") else "")
    return setup + [f"{expr}  # raises {note}"], _text(meta, row, expr)


def contract_lines(meta: dict, row: list, wrong: dict, declared: str, imp: Imports) -> tuple[list[str], str]:
    """A test body checking the result against the function's own return annotation."""
    setup, expr, _ = call(meta, row, imp)
    classes = [imp.name(module, name) for module, name in wrong["expected"]]
    kinds = classes[0] if len(classes) == 1 else "(" + ", ".join(classes) + ")"
    message = repr(f"declared to return {declared}")
    check = {"result": f"isinstance(result, {kinds})",
             "items": f"all(isinstance(item, {kinds}) for item in result)",
             "keys": f"all(isinstance(key, {kinds}) for key in result)",
             "values": f"all(isinstance(item, {kinds}) for item in result.values())"}[wrong["where"]]
    return setup + [f"result = {expr}", f"assert {check}, {message}"], _text(meta, row, expr)


def name_for_test(qualname: str, suffix: str) -> str:
    slug = re.sub(r"[^0-9a-zA-Z_]+", "_", qualname).strip("_").lower()
    return f"test_{slug}_{suffix}"


_PUTS_BACK = '''
@pytest.fixture(autouse=True)
def _your_files(request, monkeypatch, tmp_path_factory):
    """Runs each test in your project's folder, or in one inside it (its FOLDER), and puts back the files its call changes
    (its CHANGES) and those it is to run without (its GONE)."""
    monkeypatch.chdir(ROOT / getattr(request.module, "FOLDER", "."))
    gone = {path: _move_aside(path) for path in (ROOT / name for name in getattr(request.module, "GONE", ()))}
    changed = [Path(os.path.abspath(ROOT / os.path.expanduser(name))) for name in getattr(request.module, "CHANGES", ())]
    changed += [Path(os.path.realpath(path)) for path in changed if path.is_symlink() and not path.is_dir()]  # changed through it
    kept = [tmp_path_factory.mktemp("kept") / path.name for path in changed]
    for path, copy in zip(changed, kept):
        _copy(path, copy)
    yield
    os.chdir(ROOT)  # out of any folder the call made
    gc.collect()  # closes the files it left open
    for path, copy in zip(changed, kept):
        try:
            _put_back(path, copy)
        except OSError as error:
            warnings.warn(f"{path} is not as it was ({error}). What it held is in {copy}")
        else:
            shutil.rmtree(copy.parent, ignore_errors=True)
    for path, aside in gone.items():
        if aside.exists():
            _remove(path)
            aside.rename(path)


def _move_aside(path):
    aside = path.with_name(f"{path.name}.moved-aside")
    if path.exists():
        if aside.exists():
            raise FileExistsError(f"{aside} is what a test that was stopped moved aside. Put it back, or remove it")
        path.rename(aside)
    return aside


def _copy(path, copy):
    if path.is_symlink():  # the link, and not what it leads to. Windows has another kind for a folder
        copy.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.readlink(path), copy, bool(getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_DIRECTORY))
    elif path.is_dir():
        shutil.copytree(path, copy, symlinks=True)
    elif path.exists():
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, copy)


def _put_back(path, copy):
    """Leave there what the copy holds, or nothing where there is no copy. What is as it was isn't touched."""
    if path.is_symlink() or copy.is_symlink():
        if not (path.is_symlink() and copy.is_symlink() and os.readlink(path) == os.readlink(copy)):
            _remove(path)
            _copy(copy, path)
    elif path.is_dir() and copy.is_dir():
        for name in {entry.name for entry in (*path.iterdir(), *copy.iterdir())}:
            _put_back(path / name, copy / name)
    elif not (path.is_file() and copy.is_file() and path.stat().st_mode == copy.stat().st_mode
              and filecmp.cmp(path, copy, shallow=False)):
        _remove(path)
        _copy(copy, path)


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif os.path.lexists(path):
        if not path.is_symlink():  # whose rights are those of what it leads to
            path.chmod(0o600)
        path.unlink()
'''


PROGRAMS = "llmproof_programs.py"  # beside the conftest.py of tests that ask for programs: _programs.py, a copy
_PROGRAMS = '''
@pytest.fixture
def programs(request, monkeypatch):
    """The commands the call gives other programs, none of which starts (llmproof_programs.py). Each ends as if it had done what
    it was asked, or as the test's PROGRAMS says: 1, it fails; None, it isn't installed. The call reaches none that runs either."""
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    import llmproof_programs

    for name, value in llmproof_programs.UNSEEN.items():
        monkeypatch.setenv(name, value)
    llmproof_programs.install(ROOT, functools.partial(monkeypatch.setattr, raising=False))
    return llmproof_programs.Programs.again(getattr(request.module, "PROGRAMS", 0))
'''


def asks(source: str) -> bool:
    """Whether a test needs PROGRAMS beside it."""
    return re.search(r"^def test_\w+\(programs\):", source, re.MULTILINE) is not None


def programs() -> str:
    """The text of PROGRAMS."""
    return f"# {MARKER} The conftest.py beside it has this stand in for the programs your code starts.\n" + \
        (Path(__file__).parent / "_programs.py").read_text(encoding="utf-8")


def _constants(changes: list[str] | None, folder: str, gone: list[str] | None = None, ends: int | None = 0) -> list[str]:
    """What a test's file says for the conftest.py beside it (_PUTS_BACK, _PROGRAMS): the files its call changes, where it runs,
    what it runs without, and how the programs it asks for end."""
    return ([f"GONE = {gone!r}  # its call finds none: conftest.py moves it aside, and back when the test ends"] if gone else []) + (
        [f"CHANGES = {changes!r}  # what its call changes: conftest.py puts it back when the test ends"] if changes else []) + (
        [f"FOLDER = {folder!r}  # where its call finds its files: conftest.py runs it there"] if folder else []) + (
        [] if ends == 0 else [f"PROGRAMS = {ends!r}  # each program its call asks for {'fails' if ends else 'is missing'}: conftest.py "
                              "starts none"])


def with_constants(source: str, changes: list[str], folder: str) -> str:
    """A test's file that didn't say what its call changes, saying it."""
    doc, end, rest = source.partition('\n"""\n')
    return source if re.search(r"^(CHANGES|FOLDER) = ", source, re.MULTILINE) or not end else \
        "\n".join([doc + end, *_constants(changes, folder)]) + "\n" + rest


def conftest(relative_root: str, import_roots: list[str], preload: tuple[str, ...] | list[str] = ()) -> str:
    """conftest.py for the findings folder: puts the project on sys.path for these tests, runs them in its folder, and puts
    back the files their calls change. ``preload`` names modules to import here, before any test file loads: task checks load
    with llmproof's guard on, and what your code does as it starts (open a log file, make a cache folder) is none of a
    check's doing. Only plain dotted names are written."""
    roots = sorted(set(import_roots))
    names = sorted({name for name in preload if all(part.isidentifier() and not keyword.iskeyword(part)
                                                    for part in name.split("."))})
    imports = [line for name in names for line in
               ("try:", f"    import {name}  # noqa: F401", "except Exception:  # the check that imports it says why",
                "    pass", "")]
    return "\n".join([
        f'"""{MARKER} Lets these tests import your project when you run them on their own, puts back the files of yours',
        'that their calls change, and starts none of the programs these ask for."""',
        "",
        "import filecmp",
        "import functools",
        "import gc",
        "import os",
        "import shutil",
        "import stat",
        "import sys",
        "import warnings",
        "from pathlib import Path",
        "",
        "import pytest",
        "",
        f"ROOT = Path(__file__).resolve().parent / {relative_root.replace(chr(92), '/')!r}",
        'os.environ.setdefault("MPLBACKEND", "Agg")  # a plot your code draws opens no window',
        "",
        f"for folder in reversed({roots!r}):",
        "    path = str((ROOT / folder).resolve())",
        "    if path in sys.path:",
        "        sys.path.remove(path)",
        "    sys.path.insert(0, path)",
        "",
        *imports,
        *_PUTS_BACK.splitlines(),
        "",
        *_PROGRAMS.splitlines(),
        "",
    ])
