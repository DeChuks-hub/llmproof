"""Simpler versions of a breaking input (engine._shrink). A finding is best shown on a short call that looks like an ordinary one:
score({'a': {'b': 0}}, 'a', 'b') says what score({'d': {'\\n': 266, 'odrwn': 5}}, 'd', '\\n') hides.

A change to an input is {place: what goes there, or None where nothing does}. A place is the keys and numbers that lead to a value in
the row of recipes (_harness.build reads them): (0, "d", 1, 0) is the second key of a table that is the first argument.
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from typing import Dict, Iterator, List, Optional, Tuple

Change = Dict[tuple, Optional[object]]

_HOLD = ("l", "t", "s", "fs", "it", "d")  # recipes of what holds other values: a list, a tuple, a set, an iterator, a dict
_NAMES = "abcdefghxyz"
_SIGNS = "!#$%&'()*+/;<=>?@\\^`|~"
_LETTERS = re.compile(r"[^A-Za-z]+")
_MANY = 24  # values looked at in an input, and lists


def weight(row: list, typical: list) -> tuple:
    """Sort key for inputs: closest to a typical call first, then shortest (a sign counts twice), then the most letters. An empty key
    counts as longer than 'a': it reads as if its being empty made the difference."""
    text = json.dumps(row)
    signs = sum(map(text.count, _SIGNS)) + 2 * (text.count('[[{"v": ""}') + text.count('], [{"v": ""}'))
    return len(_unlike(row, typical)), len(text) + signs, -len(_LETTERS.sub("", text)), text.swapcase()  # 'a' before 'A'


def _unlike(row: list, typical: list) -> list[int]:
    """The arguments that aren't a typical call's. To Python, {"v": True} equals {"v": 1}."""
    return [i for i, (a, b) in enumerate(zip(row, typical)) if a != b or json.dumps(a) != json.dumps(b)]


def rows(row: list, typical: list, limit: int = 60) -> list[list]:
    """Simpler versions of an input, the simplest first."""
    return [one for _, one in plan(row, typical, limit)]


def plan(row: list, typical: list, limit: int = 60) -> list[tuple[Change, list]]:
    """Each change that makes an input simpler, and the input it makes: the simplest first."""
    least = weight(row, typical)
    found: dict[tuple, tuple[Change, list]] = {}
    for change in itertools.islice(_changes(row, typical), max(100, 400_000 // least[1])):  # a test of yours can pass a huge one
        one = made(row, change)
        heavy = weight(one, typical)
        if heavy < least:
            found.setdefault(heavy, (change, one))
    kept: list[tuple[Change, list]] = []
    for heavy in sorted(found):
        if len(kept) < limit and not any(_repeats(recipe) for recipe in found[heavy][1]):
            kept.append(found[heavy])
    return kept


def made(row: list, change: Change) -> list:
    """The input with a change made in it. What the change leaves as it is, is shared with the input."""
    out, own = list(row), {}
    for at in sorted(change, reverse=True):  # what is in a value before the value itself, and a list's last items first
        holder = out
        for step in at[:-1]:
            inner = holder[step]
            if id(inner) not in own:
                inner = holder[step] = copy.copy(inner)
                own[id(inner)] = inner
            holder = inner
        if change[at] is None:
            del holder[at[-1]]
        else:
            holder[at[-1]] = change[at]
    return out


def together(changes: list[Change]) -> list[Change]:
    """These changes, each of which still showed the finding, made at once: all of them, and parts, as what holds alone may not hold
    together. The first of two that touch the same place counts, and of the other nothing, or what touches no place of the first."""
    found = []
    for part in (changes, changes[:len(changes) // 2], changes[::2], changes[1::2]):
        for whole_only in (False, True):
            whole: Change = {}
            for change in part:
                free = {at: what for at, what in change.items() if not any(at[:len(a)] == a[:len(at)] for a in whole)}
                if len(free) == len(change) or not whole_only:
                    whole.update(free)
            if whole and whole not in found and whole not in changes:
                found.append(whole)
    return found


def _parts(recipe: dict, at: tuple) -> Iterator[Tuple[tuple, dict]]:
    """Each value in a recipe, with its place: itself, what it holds, the fields of an object."""
    yield at, recipe
    (kind, val), = recipe.items()
    inner: list = []
    if kind == "d":
        inner = [((kind, i, j), pair[j]) for i, pair in enumerate(val) for j in (0, 1)]
    elif kind in _HOLD:
        inner = [((kind, i), item) for i, item in enumerate(val)]
    elif kind == "new":
        inner = [((kind, 2, name), item) for name, item in val[2].items()]
    for step, item in inner:
        if isinstance(item, dict) and len(item) == 1:
            yield from _parts(item, (*at, *step))


def _repeats(recipe: dict) -> bool:
    """Whether a dict in it has one key twice, or a set one item: it would be another dict than the one written down."""
    for _, part in _parts(recipe, ()):
        (kind, val), = part.items()
        if kind in ("d", "s", "fs"):
            keys = [json.dumps(item[0] if kind == "d" else item) for item in val]
            if len(set(keys)) < len(keys):
                return True
    return False


def _changes(row: list, typical: list) -> Iterator[Change]:
    unlike = _unlike(row, typical)
    for i in unlike:
        yield {(i,): typical[i]}
        yield {(j,): typical[j] for j in unlike if j != i}
    usual = {at: part for i, recipe in enumerate(typical) for at, part in _parts(recipe, (i,))}
    held: list[tuple] = []
    values: dict[str, tuple[dict, list]] = {}  # each plain value in it, and all the places that have it
    for i, recipe in enumerate(row):
        for at, part in _parts(recipe, (i,)):
            (kind, _), = part.items()
            if kind in _HOLD:
                held.append((at, part))
            elif kind != "new":
                values.setdefault(json.dumps(part), (part, []))[1].append(at)
            if len(at) > 1 and usual.get(at, part) != part and next(iter(usual[at])) == kind:
                yield {at: usual[at]}  # a field, or an item, as a typical call has it
    for at, part in held[:_MANY]:
        (kind, val), = part.items()
        if val:
            yield {(*at, kind): []}
            places = [(*at, kind, i) for i in range(len(val))]
            yield {place: None for place in places[:len(val) // 2]}
            yield {place: None for place in places[len(val) // 2:]}
            for place in places[:8]:
                yield {place: None}
            for only in places[:_MANY] if len(val) > 2 else ():  # the one refund among twenty orders
                yield {place: None for place in places if place != only}
    texts = {text: [(at, part["v"]) for at in places] for text, (part, places) in values.items() if isinstance(part.get("v"), str)}
    kept = [found[0][1] for found in texts.values() if any(at[0] not in unlike for at, _ in found)]  # a typical argument has them
    letters = [letter for letter in _NAMES if letter not in kept]
    if len(texts) - len(kept) <= len(letters):  # 'a', 'b' and 'c' for all the others, in turn
        yield {at: {"v": letter} for letter, found in zip(letters, [found for found in texts.values() if found[0][1] not in kept])
               for at, _ in found}
    for text, (part, places) in list(values.items())[:_MANY]:
        others = [found for other, found in texts.items() if other != text]
        for what in [usual[at] for at in places if at in usual] + _simpler(part, [found[0][1] for found in others]):
            if next(iter(what)) not in part or type(what.get("v")) is not type(part.get("v")):
                continue
            change: Change = {at: what for at in places}  # in every place that has it: a key and the name looked up are one value
            old, new = part.get("v"), what.get("v")
            if isinstance(old, str) and isinstance(new, str) and old and any(old in found[0][1] for found in others):
                yield {**change, **{at: {"v": other.replace(old, new)} for found in others for at, other in found if old in other}}
            yield change
            if len(places) > 1:
                for i in {at[0]: None for at in places}:  # in one argument alone, and in one place of it
                    yield {at: what for at in places if at[0] == i}
                for place in places[:8]:
                    yield {place: what}


def _simpler(recipe: dict, texts: List[str]) -> list[dict]:
    """Simpler values of the same sort as a plain one. ``texts``: the other texts of the input."""
    (kind, val), = recipe.items()
    if kind == "v" and isinstance(val, str):
        return [{"v": text} for text in _plainer(val, texts) if text != val]
    if kind == "v" and isinstance(val, int) and not isinstance(val, bool):
        sign = -1 if val < 0 else 1
        near = [0, 1, sign, -val if val < 0 else 0, val // 2, val - sign, *(sign * 10 ** n for n in range(1, min(len(str(abs(val))), 12)))]
        return [{"v": n} for n in dict.fromkeys(near) if abs(n) < abs(val) or n == -val != val]
    if kind == "f":
        x = float(val)
        if x != x or abs(x) == float("inf"):
            return []
        tens = [float(10 ** n) * (-1 if x < 0 else 1) for n in range(1, 12) if 10 ** n < abs(x)]
        return [{"f": repr(float(y))} for y in (0.0, 1.0, float(round(x)), round(x, 1), x / 2, -x if x < 0 else 0.0, *tens) if y != x]
    if kind == "b" and val:
        return [{"b": ""}, {"b": val[:len(val) // 4 * 2]}]
    if kind == "dec":
        return [{"dec": n} for n in ("0", "1") if n != val]
    return []


def _plainer(text: str, others: List[str]) -> list[str]:
    """Shorter texts, and texts of plainer characters. One of the input's other texts that is in this one is still in some of them."""
    n = len(text)
    fresh = [letter for letter in _NAMES if not any(letter in other for other in others)]
    found = [*fresh[:1], "", text[:n // 2], text[n // 2:], text[1:], text[:-1], text[:n // 4] + text[n - n // 4:], "a" * n,
             "".join(letter if letter.isascii() and letter.isprintable() else "a" for letter in text)]
    for held in others:
        if held and held in text:
            pieces, letters = text.split(held), [letter for letter in _NAMES if letter not in held] or ["_"]
            found += [held, held * (len(pieces) - 1),
                      held.join(letters[i % len(letters)] if piece else "" for i, piece in enumerate(pieces))]
    return list(dict.fromkeys(found))
