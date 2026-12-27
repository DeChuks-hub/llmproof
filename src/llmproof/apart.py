"""Where the values of two versions differ, however deep: the third line of an order, and in it the price.

What a function gives, or leaves in what it was handed, is often an object of yours, or holds some: a list of orders. Python's ``==``
finds two such objects equal only where their class says so, and no code can rebuild one from what it holds, so a test can't assert one
whole. It can assert what is in it: ``assert lines([1, 2])[0].price == 2``. Here are the places where two recorded values differ, what a
test asserts there (render.py writes it), and how a report says it.

Found on 25 December 2026: of 24 small breaks inside such objects, llmproof had proven 4 and said nothing of the others.
"""

from __future__ import annotations

import json
from typing import Callable, NamedTuple

from . import render, varying
from .inuse import its_own
from .outcomes import attributes, by_key, in_part, same_value


class Place(NamedTuple):
    """One place where two values differ."""

    way: tuple  # the steps to it, each a list: ["attr", name], ["item", its key or place], and ["list"] for what an iterator gives
    mine: dict | None  # what the first holds there, and None for nothing
    theirs: dict | None


_KINDS = {"l": "list", "t": "tuple", "d": "dict", "s": "set", "fs": "frozenset"}
_TYPES = {**_KINDS, **{name: name for name in ("str", "int", "bool", "NoneType", "date")}, "f": "float", "b": "bytes", "dt": "datetime", "td": "timedelta",
          "dec": "Decimal", "frac": "Fraction"}
_IN_TURN = ("l", "t", "nt")


def places(a: dict, b: dict, private: bool = False) -> list[Place]:
    """Where the second of two values isn't what the first was, as outcomes.same_value compares them, the nearest first: those that others see,
    and where there are none those that an object keeps to itself (inuse.its_own). A value that holds no object is one place, whole.
    ``private``: a private attribute holds them."""
    found = sorted(_places(a, b, private), key=lambda one: len(one.way))
    return [one for one in found if not any(step[0] == "attr" and its_own(step[1]) for step in one.way)] or found


def _is_private(step: list) -> bool:
    return step[0] == "attr" and step[1].startswith("_")


def keepers(a: dict, b: dict, yours: Callable[[str], bool]) -> list[tuple[list, str, str]]:
    """The objects of your classes that keep something else to themselves (inuse.its_own) in the second of two values, each with the way
    to it, its module and its class: the one that code has in its hands first, an order, and then the one that holds what differs, its price."""
    found: list[tuple[list, str, str]] = []
    for place in places(a, b):
        steps = [*place.way]
        upto = next((n for n, step in enumerate(steps) if step[0] == "attr" and its_own(step[1])), None)
        if upto is None:
            continue
        held: list[tuple[list, str, str]] = []
        value: dict | None = a
        for n in range(upto + 1):
            (kind, val), = (value or {"v": None}).items()
            if kind in ("o", "dc", "nt") and yours(val[0]):
                held.append((steps[:n], val[0], val[1]))
            value = _step(value, steps[n]) if value else None
        for one in [*held[:1], *held[-1:]]:
            found += [one] if one not in found else []
    return found


def _step(value: dict, step: list) -> dict | None:
    """What is one step further in a recorded value (Place.way)."""
    (kind, val), = value.items()
    if step[0] == "attr":
        return (attributes(value) or {}).get(step[1])
    if step[0] == "list":
        return {"l": val}
    if kind == "d":
        return next((one for key, one in val if key == step[1]), None)
    held = val[2] if kind == "nt" else val
    at = step[1].get("v")
    return held[at] if isinstance(held, list) and isinstance(at, int) and at < len(held) else None


def _places(a: dict, b: dict, private: bool) -> list[Place]:
    if same_value(a, b, private):
        return []
    whole = [Place((), a, b)]
    if not _holds_objects(a) and not _holds_objects(b):
        return whole
    (kind, val), (other, held) = *a.items(), *b.items()
    if kind == other and (kind == "it" or kind in ("s", "fs") and len(val) == len(held) == 1):  # of a set with more, none is the first
        return [Place((["list"], *way), *pair) for way, *pair in _places({"l": val}, {"l": held}, private)]
    found: list[Place] = []
    for step, mine, theirs in _pairs(a, b, private):
        found += [Place((step,), mine, theirs)] if mine is None or theirs is None else \
            [Place((step, *way), *pair) for way, *pair in _places(mine, theirs, private or _is_private(step))]
    return found or whole


def _pairs(a: dict, b: dict, private: bool) -> list[tuple[list, dict | None, dict | None]]:
    """What two objects or containers of one kind hold, side by side; nothing where they can't be taken apart so. What one has and the
    other hasn't is left out where not all of the other was recorded (outcomes.in_part)."""
    (kind, val), (other, held) = *a.items(), *b.items()
    mine, theirs = attributes(a), attributes(b)
    if mine is not None and theirs is not None:
        gone = not private and not in_part(b)
        return [(["attr", name], one, theirs.get(name)) for name, one in mine.items()
                if name in theirs or gone and not name.startswith("_")] if val[:2] == held[:2] else []
    if kind == other == "d":
        known, others, gone, added = by_key(val), by_key(held), not in_part(b), not in_part(a)
        return [(["item", json.loads(key)], one, others.get(key)) for key, one in known.items() if key in others or gone] + \
            [(["item", json.loads(key)], None, one) for key, one in others.items() if key not in known and added]
    if kind in _IN_TURN and other in _IN_TURN and (kind == other or private or (kind, other) == ("t", "nt")):
        one, two = (items[2] if which == "nt" else items for which, items in ((kind, val), (other, held)))
        return [(["item", {"v": at}], *pair) for at, pair in enumerate(zip(one, two))] if len(one) == len(two) else []
    return []


def _holds_objects(recorded: dict) -> bool:
    """Whether there is an object in a value, or anything else that no code can rebuild."""
    if varying.holds(recorded):
        return True
    try:
        render.value(recorded, render.Imports())
    except render.NotRenderable:
        return True
    return '{"dc": [' in json.dumps(recorded)


# ---------------------------------------------------------------- in a test

MOST = 3  # places that a test asserts


def shown(a: dict, b: dict | None) -> dict:
    """What a test asserts of a value, where the other version gave ``b``, or raised (None): the value itself, where it can be written, or
    where the two differ: {"at": [[the way, what is there], ...]}. A way can end in a step that says something of what can't be written
    either (_place). No place where nothing differs, and None in place of the list where nothing of it can be written."""
    if _can_be_asserted(a) and (b is None or not varying.holds(a)):
        return a
    found = [] if b is None else places(a, b)
    known = [one for one in map(_place, found) if one]
    return {"at": known[:MOST] if known or not found else None}


def _can_be_asserted(recorded: dict) -> bool:
    """Whether a test can assert a value whole. Of an object of yours it asserts what differs, and nothing of what else it holds."""
    if varying.holds(recorded) and (varying.VARIES in recorded or '{"dc": [' in json.dumps(recorded)):
        return False  # nothing of it is the same on each call, or it is in an object that may refuse to be made of a stand-in
    try:
        if "o" in recorded:
            render.value(recorded, render.Imports())
        return bool(render.assertion("x", {"k": "ok", "r": recorded}, render.Imports()))
    except render.NotRenderable:
        return False


def _place(place: Place) -> list | None:
    """What a test asserts at one place: what is there or, where that can't be written, what class it is of, how many it holds, an error's
    text, or that something is there under this key."""
    way, mine, theirs = [*place.way], place.mine, place.theirs
    if mine is not None and _can_be_asserted(mine):
        return [way, mine]
    if (mine is None or theirs is None) and way[-1][0] == "item":
        return [[*way[:-1], ["has", way[-1][1]]], {"v": mine is not None}]
    more = _said_of(mine or {"v": None}, theirs or {"v": None})
    return more and [[*way, more[0]], more[1]]


def _said_of(mine: dict, theirs: dict) -> tuple[list, dict] | None:
    (kind, val), (other, held) = *mine.items(), *theirs.items()
    if kind == other == varying.VARIES:
        return _said_of_each(val, held)
    if kind in _KINDS:
        return (["type", "__name__"], {"v": _KINDS[kind]}) if kind != other else (["len"], {"v": len(val)}) if len(val) != len(held) else None
    names, others = _names(mine), _names(theirs)
    differs = next((which for which, name in names.items() if name != others[which]), "")
    return (["type", differs], {"v": names[differs]}) if differs else (["str"], {"v": val[2]}) if kind == "exc" else None


def _said_of_each(mine: dict, theirs: dict) -> tuple[list, dict] | None:
    """What a test asserts of a value that differs from call to call: what each has alike, and each of the other version otherwise."""
    what = varying.otherwise(mine, theirs)
    if what == "type":
        named, other = mine[what], theirs[what]  # ["o", module, class], or "str"
        if isinstance(named, list) and isinstance(other, list):
            return _said_of({named[0]: [*named[1:], None]}, {other[0]: [*other[1:], None]})
        name = named[2].rpartition(".")[2] if isinstance(named, list) else _TYPES.get(named)
        return (["type", "__name__"], {"v": name}) if name else None
    if what == "len":
        return ["len"], {"v": mine[what]}
    if what == "items":
        items = [json.loads(item) for item in mine[what]]
        sorts = {type(item.get("v")) for item in items}
        return (["sorted"], {"l": sorted(items, key=lambda item: item["v"])}) if len(sorts) == 1 and sorts <= {int, str} else None
    return (["sub", *varying.LOOKS[what]], {"v": mine[what]}) if what else None


def _names(recorded: dict) -> dict[str, str]:
    """What Python calls the class of a recorded object; nothing for any other value."""
    (kind, val), = recorded.items()
    module, name = val[:2] if kind in ("o", "dc", "nt", "exc") else ("", "")
    return {"__name__": name.rpartition(".")[2], "__qualname__": name, "__module__": module}


# ---------------------------------------------------------------- in a report

def said(a: dict, b: dict) -> tuple[str, str]:
    """What each of two versions gave, as short text. Two that read alike, as two objects of a class do, with where they differ: "<Line
    object> with price as 6"."""
    one, other = render.contrast(*varying.told_apart(a, b))
    found = [place for place in places(a, b) if place.way] if one == other else []
    if not found:
        return one, other
    mine, theirs = where(found)
    return f"{one} with {mine}", f"{other} with {theirs}"


def where(found: list[Place], name: str = "") -> tuple[str, str]:
    """Where two values differ, in the words for each: "cart.size as 2 and no cart.owner", "cart.size as 3 and cart.owner as 'Ann'". At most
    two places. ``name``: what the values are called."""
    mine: list[str] = []
    theirs: list[str] = []
    for place in found[:2]:
        path = (name + "".join(f".{step[1]}" if step[0] == "attr" else f"[{render.text(step[1])}]" for step in place.way if len(step) > 1)).removeprefix(".")
        pair = render.contrast(*varying.told_apart(place.mine or {"v": None}, place.theirs or {"v": None}))
        for words, held, text in ((mine, place.mine, pair[0]), (theirs, place.theirs, pair[1])):
            words.append(f"no {path}" if held is None else f"{path} as {text}")
    more = len(found) - 2
    after = f" ({more} more differ{'s' * (more == 1)})" if more > 0 else ""
    return " and ".join(mine) + after, " and ".join(theirs) + after
