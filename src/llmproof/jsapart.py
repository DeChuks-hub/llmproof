"""JavaScript values as the harness records them (_jsharness.mjs, recipe): written as source, compared, and taken apart where they differ.

A test asserts a value whole where source can say it. An object of a class it can't, nor an error or a URL; there a test reads what
differs between the two versions where it stands, ``result[0].amount``, and a report names it. So it does with what a call leaves in the
objects it is handed, and what it tells the callbacks in them.

The recipes: {"v": null, a boolean, a number or a text}, {"u": 1} undefined, {"n": a number JSON has no text for}, {"bi": digits}, {"a": items},
{"o": [[name, value]]} a plain object, {"inst": [class, [[name, value]], [[getter, value]]]} an object of a class, {"d": ISO time}, {"m": pairs}
a Map, {"s": items} a Set, {"it": [class, items]} another of Node's own that is read in turn, {"err": [name, message, and an "inst" of what more
it holds]}, {"ta": [class, numbers]},
{"calls": [how often, the arguments of the first calls]} a callback of llmproof's that was told something, {"cut": how many items there are} in
the place of those left out, {"said": 1} a text for a reader in what an error holds, and {"fn": name}, {"sym": text}, {"cyc": 1}, {"deep": 1}, of
which no more is known.
"""

from __future__ import annotations

import json
import math
import re
from typing import NamedTuple

from . import jstypes

NAME = re.compile(r"[A-Za-z_$][\w$]*")
_NUMBERS = ("Int8Array", "Uint8Array", "Uint8ClampedArray", "Int16Array", "Uint16Array", "Int32Array", "Uint32Array", "Float32Array", "Float64Array")
NOTHING = {"u": 1}
MOST = 3  # places that a test reads
READ = 201  # items of a generator that the harness reads before it stops one that goes on


class NotRenderable(Exception):
    """A value whose source can't be written into a test."""


# ---------------------------------------------------------------- as source

def js_value(recipe: dict, told: dict[int, str] | None = None) -> str:
    """The source of a value. ``told``: the callbacks of an input that note what they are told, by their recipe's id, each with the name of
    the list they note it in."""
    (key, val), = recipe.items()

    def inner(value: dict) -> str:
        return js_value(value, told)

    if key == "v":
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return repr(val)
        return json.dumps(val)
    if key == "u":
        return "undefined"
    if key == "n":  # the code under test shares the harness's process: its text is written only if it is a number's
        if val not in ("NaN", "Infinity", "-Infinity", "-0"):
            raise NotRenderable(f"{val!r} is not a number")
        return val
    if key == "bi":
        if not (isinstance(val, str) and re.fullmatch(r"-?\d+", val)):
            raise NotRenderable(f"{val!r} is not a BigInt")
        return f"{val}n"
    if key == "a":
        return "[" + ", ".join(map(inner, val)) + "]"
    if key == "o":
        return "{" + ", ".join(f"{json.dumps(k)}: {inner(v)}" for k, v in val) + "}"
    if key == "d":
        return "new Date(NaN)" if val == "Invalid Date" else f"new Date({json.dumps(val)})"
    if key == "m":
        return "new Map([" + ", ".join(f"[{inner(k)}, {inner(v)}]" for k, v in val) + "])"
    if key == "s":
        return "new Set([" + ", ".join(map(inner, val)) + "])"
    if key == "ta" and val[0] in _NUMBERS and not any("cut" in one for one in val[1] if isinstance(one, dict)):
        return f"new {val[0]}({json.dumps(val[1])})"
    if key == "f":
        returned = inner(val)
        if told and id(recipe) in told:
            return f"(...args) => {{ {told[id(recipe)]}.push(args);{'' if val == NOTHING else f' return {returned};'} }}"
        return f"() => ({returned})" if returned.startswith("{") else f"() => {returned}"
    if key == "p":
        return f"Promise.resolve({inner(val)})"
    if key == "new" and val[0] in jstypes.MADE:
        return f"new {val[0]}({', '.join(map(inner, val[1]))})"
    raise NotRenderable(key)


def js_text(recipe: dict, limit: int = 80) -> str:
    try:
        out = js_value(recipe)
    except NotRenderable:
        (key, val), = recipe.items()
        out = {"fn": lambda: f"<function {val}>", "inst": lambda: f"<{val[0]} object>", "err": lambda: f"<{val[0]}: {val[1]}>" if val[1] else f"<{val[0]}>", "said": lambda: "a text",
               "a": lambda: f"[{', '.join([*(js_text(one, 20) for one in val[:3]), *(['...'] if len(val) > 3 else [])])}]"}.get(key, lambda: f"<{key}>")()
    return out if len(out) <= limit else out[: limit - 3] + "..."


def written(recipe: dict) -> bool:
    try:
        js_value(recipe)
    except NotRenderable:
        return False
    return True


# ---------------------------------------------------------------- compared

def canon(recipe):
    """A recipe with the order that deepStrictEqual ignores (object keys, Set and Map entries) sorted away, and of an object of a class what code
    that reads it finds: what it holds and what its getters give, by name, less what starts with ``_``."""
    if not (isinstance(recipe, dict) and len(recipe) == 1):
        return recipe
    (key, val), = recipe.items()
    if key == "o":
        return {"o": sorted(([k, canon(v)] for k, v in val), key=lambda kv: kv[0])}
    if key == "inst":
        return {"inst": [val[0], {name: canon(v) for name, v in sorted(_held(recipe).items())}]}
    if key == "a":
        return {"a": [canon(v) for v in val]}
    if key == "s":
        return {"s": sorted((canon(v) for v in val), key=lambda v: json.dumps(v, sort_keys=True))}
    if key == "m":
        return {"m": sorted(([canon(k), canon(v)] for k, v in val), key=lambda kv: json.dumps(kv, sort_keys=True))}
    if key == "it":
        return {"it": [val[0], [canon(v) for v in val[1]]]}
    if key == "err":
        return {"err": [*val[:2], *map(canon, val[2:])]}
    if key == "calls":
        return {"calls": [val[0], [[canon(v) for v in args] for args in val[1]]]}
    return recipe


def _held(recipe: dict) -> dict[str, dict]:
    """What code that reads an object of a class finds in it, by name."""
    val = recipe["inst"]
    return {name: value for name, value in [*(val[2] if len(val) > 2 else ()), *val[1]] if not name.startswith("_")}


def same_value(a, b) -> bool:
    """Whether the second of two values (canon) is what the first was. An object of a class may hold more than it did, and a callback be told
    more."""
    if isinstance(a, dict) and isinstance(b, dict):
        if "said" in a or "said" in b:  # words in one of the two versions, or in both
            return all("said" in one or isinstance(one.get("v"), str) for one in (a, b))
        if a.keys() != b.keys():
            return False
        if "v" in a and isinstance(a["v"], (int, float)) and isinstance(b["v"], (int, float)) \
                and not isinstance(a["v"], bool) and not isinstance(b["v"], bool):
            return math.isclose(a["v"], b["v"], rel_tol=1e-9, abs_tol=1e-12)
        if len(a) == 1 and "inst" in a and isinstance(a["inst"][1], dict):
            (cls, held), (other, theirs) = a["inst"], b["inst"]
            return cls == other and all(name in theirs and same_value(value, theirs[name]) for name, value in held.items())
        if len(a) == 1 and "err" in a:
            (*first, more), (*other, less) = ((*one["err"], None)[:3] for one in (a, b))
            return first == other and (more is None or less is not None and same_value(more, less))
        if len(a) == 1 and "calls" in a:
            (count, calls), (many, others) = a["calls"], b["calls"]
            return count == many and all(_told_as(at, one, other) for at, (one, other) in enumerate(zip(calls, others)))
        if len(a) == 1 and "fn" in a:
            return True  # what a function is called says nothing of what it does
        return all(same_value(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)  # JavaScript's true is not 1, nor false 0


def _told_as(at: int, args: list, others: list) -> bool:
    """Whether a callback was told in one call what it was told before: ``items.forEach(tell)`` tells it the item's place and the whole list
    too, and ``items.forEach((item) => tell(item))`` doesn't."""
    gone = args[len(others):]
    if gone and not (len(gone) == 2 and gone[0] == {"v": at} and "a" in gone[1]):
        return False
    return all(same_value(x, y) for x, y in zip(args, others))


# ---------------------------------------------------------------- taken apart

class Place(NamedTuple):
    """One place where two values differ."""

    way: tuple  # the steps to it: ("name", "amount"), ("at", 0), ("get", a Map's key), ("all",) for what is read in turn, ("ask", ".length")
    mine: dict  # what the first holds there
    theirs: dict

    def read(self, name: str) -> str:
        """The source that reads it, from the value of this name."""
        for step in self.way:
            name = _read(name, step)
        return name


def _read(name: str, step: tuple) -> str:
    kind, *what = step
    if kind == "all":
        return f"[...{name}]"
    if kind == "name":
        return f"{name}.{what[0]}" if NAME.fullmatch(what[0]) else f"{name}[{json.dumps(what[0])}]"
    return name + (f"[{what[0]}]" if kind == "at" else f".get({js_text(what[0])})" if kind == "get" else what[0])


def places(a: dict, b: dict, inside: bool = False) -> list[Place]:
    """Where the second of two values isn't what the first was (same_value), the nearest first. One that source can say is one place,
    whole; not with ``inside``, where it is what another value holds: an object that a call was handed."""
    return sorted(_places(a, b, inside), key=lambda one: len(one.way))


def _places(a: dict, b: dict, inside: bool = False) -> list[Place]:
    if same_value(canon(a), canon(b)):
        return []
    whole = [Place((), a, b)]
    if written(a) and not (inside and "o" in a and "o" in b):
        return whole
    found: list[Place] = []
    for step, mine, theirs in _pairs(a, b):
        found += [Place((step,), mine, theirs)] if step[0] == "ask" else [Place((step, *way), *pair) for way, *pair in _places(mine, theirs)]
    return found or whole


def _pairs(a: dict, b: dict) -> list[tuple[tuple, dict, dict]]:
    """What two values hold, side by side, or what tells them apart: how many items they have, their class."""
    (kind, val), (other, held) = *a.items(), *b.items()
    many = "size" if kind in ("m", "s") else "length"
    if kind != other:
        if kind in ("inst", "it"):
            return [(("ask", "?.constructor?.name"), {"v": val[0]}, NOTHING)]
        if kind == "o":
            return [(("ask", f"?.{name}" if NAME.fullmatch(name) else f"?.[{json.dumps(name)}]"), value, NOTHING) for name, value in val]
        return [(("ask", f"?.{many}"), {"v": _count(val)}, NOTHING)] if kind in ("a", "m", "s") else \
            [(("ask", "?.message"), {"v": val[1]}, NOTHING)] if kind == "err" else []
    if kind in ("inst", "it") and val[0] != held[0]:
        return [(("ask", ".constructor.name"), {"v": val[0]}, {"v": held[0]})]
    if kind == "err":
        apart = [(("name", name), {"v": val[at]}, {"v": held[at]}) for at, name in enumerate(("name", "message")) if val[at] != held[at]]
        return apart[:1] or _pairs(val[2], held[2] if len(held) > 2 else {"inst": [val[2]["inst"][0], []]})
    if kind == "inst" or kind == "o":
        mine, theirs = (_held(one) if kind == "inst" else dict(one["o"]) for one in (a, b))
        return [(("name", name), value, theirs.get(name, NOTHING)) for name, value in mine.items()] + (
            [(("name", name), NOTHING, value) for name, value in theirs.items() if name not in mine] if kind == "o" else [])
    if kind in ("a", "m", "s") and _count(val) != _count(held):
        return [(("ask", f".{many}"), {"v": _count(val)}, {"v": _count(held)})]
    if kind == "a":
        return [(("at", at), *pair) for at, pair in enumerate(zip(val, held)) if "cut" not in pair[0]]
    if kind == "m":
        theirs = {json.dumps(key, sort_keys=True): value for key, value in held}
        return [(("get", key), value, theirs.get(json.dumps(key, sort_keys=True), NOTHING)) for key, value in val if "v" in key]
    if kind in ("s", "it"):
        return [(("all",), {"a": val if kind == "s" else val[1]}, {"a": held if kind == "s" else held[1]})]
    return []


def _count(items: list) -> int:
    """How many items a list, a Map or a Set has, also where not all of them were recorded."""
    return items[-1]["cut"] if items and isinstance(items[-1], dict) and "cut" in items[-1] else len(items)


def shown(a: dict, b: dict, inside: bool = False) -> list[Place]:
    """The places where a value differs that a test can read and write down what was there."""
    return [one for one in places(a, b, inside) if one.way and written(one.mine)][:MOST]


def goes_on(outcome: dict | None) -> bool:
    """Whether what a call gave is a generator that was still giving when the harness stopped reading it (READ)."""
    return bool(outcome and outcome["k"] == "ok" and outcome.get("drawn") and outcome["r"].get("a", [])[-1:] == [{"cut": None}])


def taken(mine: list, theirs: list) -> int:
    """How many of what two generators give it takes to see that they differ; as many as were read, where they don't."""
    apart = next((at for at, (one, other) in enumerate(zip(mine, theirs)) if not same_value(canon(one), canon(other))), None)
    return len(mine) if apart is None and len(mine) == len(theirs) else (min(len(mine), len(theirs)) if apart is None else apart) + 1


def begins(mine: list, theirs: list) -> tuple[str, str]:
    """What two generators give, in words, as far as it takes to see that they differ: [1, 2, ...] and [1, 3, ...]."""
    count = taken(mine, theirs)
    if not (written({"a": mine[:count]}) and written({"a": theirs[:count]})):
        return said({"a": mine[:count]}, {"a": theirs[:count]})

    def text(items: list) -> str:
        texts = [js_text(item, 30) for item in items[:count]]
        return f"[{', '.join([*(texts if len(texts) <= 5 else [*texts[:2], '...', texts[-1]]), *(['...'] if len(items) > count else [])])}]"

    return text(mine), text(theirs)


def found(given: dict | None, way: tuple) -> dict | None:
    """The callback at a place of an input, as its recipe: {"f": what it returns}. None where the way leads to something else."""
    for kind, *what in way:
        (which, val), = (given or {"u": 1}).items()
        given = next((value for name, value in val if name == what[0]), None) if kind == "name" and which == "o" else \
            val[what[0]] if kind == "at" and which == "a" and what[0] < len(val) else None
    return given if given is not None and "f" in given else None


def told(name: str, mine: dict, theirs: dict) -> str:
    """The check of what a callback was told, which the test noted in the list of this name."""
    count, calls = mine["calls"] if "calls" in mine else (0, [])
    many = theirs["calls"][0] if "calls" in theirs else 0
    if count != many and (count > len(calls) or not all(written({"a": args}) for args in calls)):
        return f"assert.equal({name}.length, {count});"
    return f"assert.deepStrictEqual({name}{f'.slice(0, {len(calls)})' if count > len(calls) else ''}, {js_value({'a': [{'a': args} for args in calls]})});"


def errors_apart(a: dict | None, b: dict | None) -> list[Place]:
    """Where what two errors of a class hold differs (_jsharness.mjs, carried); nothing where one of them says nothing of that."""
    held = [(one or {}).get("e") if (one or {}).get("k") == "raise" else None for one in (a, b)]
    return places(held[0], held[1]) if held[0] and held[1] and (a or {})["x"] == (b or {})["x"] else []


def thrown(name: str, found: list[Place]) -> str:
    """What a test expects of an error besides that it is thrown: its name, and what it holds where the other version's holds something else."""
    named = bool(re.fullmatch(r"\w*Error|\w*Exception", name))
    held = [place for place in found if written(place.mine)][:MOST]
    if found and not held:
        raise NotRenderable("what its error holds")
    if all(len(place.way) == 1 and place.way[0][0] == "name" for place in held):
        shape = [f"name: {json.dumps(name)}"] * named + [
            f"{field if NAME.fullmatch(field) else json.dumps(field)}: {js_value(place.mine)}" for place in held for _, field in place.way]
        return f", {{ {', '.join(shape)} }}" if shape else ""
    checks = [f"assert.equal(error.name, {json.dumps(name)});"] * named + [
        f"assert.deepStrictEqual({place.read('error')}, {js_value(place.mine)});" for place in held]
    return f", (error) => {{ {' '.join(checks)} return true; }}"


# ---------------------------------------------------------------- in a report

def holding(found: list[Place]) -> tuple[str, str]:
    """What two errors hold where they differ, in words: ", with status 404" and ", with status 400"."""
    words = [(place.read("").lstrip("."), place.mine, place.theirs) for place in found if place.way][:2]
    mine, theirs = (" and ".join(f"{way} {js_text(held[side])}" for way, *held in words) for side in (0, 1))
    return (f", with {mine}", f", with {theirs}") if words else ("", "")


def left(name: str, value: dict) -> str:
    """What a call left at one place of what it was handed: " and left cart.total = 3"; or what it told a callback there."""
    if "fn" in value:
        return f" and never called {name}"
    if "calls" not in value:
        return f" and left {name} = {js_text(value) if written(value) else _word(value)}"
    count, calls = value["calls"]
    texts = [f"{name}({', '.join(js_text(arg, 40) for arg in args)})" for args in calls[:2]]
    return f" and called {', '.join(texts)}" + (f" and {count - len(texts)} more time{'s' if count - len(texts) > 1 else ''}" if count > len(texts) else "")


# Names that begin with a vowel and are said without one: a URL, a User, a Unit, a Uint8Array, a OneTimeCode
_LIKE_YOU = re.compile(r"U(?:[A-Z]|ni(?!n)|s[ae]|int|t)|Eu|On[ce]")


def _word(value: dict) -> str:
    """What sort of thing a value is: "a Price", "an array"; one that can be written short is itself."""
    (kind, val), = value.items()
    if kind in ("inst", "it", "err"):
        return ("an " if val[0][:1] in "AEIOU" and not _LIKE_YOU.match(val[0]) else "a ") + val[0]
    return {"a": "an array", "m": "a Map", "s": "a Set", "o": "an object", "fn": "a function"}.get(kind) or js_text(value)


def said(a: dict, b: dict) -> tuple[str, str]:
    """Two values that differ, in words: whole where they can be written and are told apart so, and otherwise by the places where they do."""
    texts = js_text(a), js_text(b)
    if written(a) and written(b) and texts[0] != texts[1]:
        return texts
    if a.keys() != b.keys():
        return tuple(js_text(one) if written(one) else _word(one) for one in (a, b))  # type: ignore[return-value]
    found = [one for one in places(a, b, inside=True) if one.way][:2]
    if not found or found[0].way[-1] == ("ask", ".constructor.name"):
        return _word(a), _word(b)
    words = [(place.read("").lstrip("."), place.mine, place.theirs) for place in found]
    mine = " and ".join(f"{way} {js_text(value)}" for way, value, _ in words)
    theirs = " and ".join(f"{way} {js_text(value)}" for way, _, value in words)
    return f"{_word(a)} with {mine}", f"{_word(b)} with {theirs}"
