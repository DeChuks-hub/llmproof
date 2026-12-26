"""A class in use: which calls to make in turn on one object, for the old version and the new.

Most objects are filled by calls. ``Cart().total()`` is 0 whatever total() does, as only add() puts anything into a cart. So a changed
method is called after others, and others after it: add(3), add(1) and then total(); push(3), push(1) and then pop(); get('a'),
put('a', 1) and then get('a') again. First come the short runs that show most changes, each with a few plain arguments, and then longer
ones drawn by lot, for what takes more: a cache that forgets the wrong key once it is full. A long run that shows a change is cut down to
the calls that matter (shorter), and which function did it is told by what ran (blame). engine._Run._compare_sequences makes the runs.

Found on 25 December 2026: ``pop`` that took the first of a stack's items in place of the last was "held", and so were 13 of 27 plain breaks
in classes that only their own methods fill. The runs were 40 for a class, drawn by lot, and mostly gave each call the same value.
"""

from __future__ import annotations

import collections
import itertools
import json
import random
import re
from typing import Iterable, Iterator, NamedTuple, Sequence

NEAR, FAR, DRAWN = 400, 200, 500  # runs of calls made on objects of a class: short ones, longer ones, and ones drawn by lot
OBJECTS = 4  # ways to make the object
TURNS = 4  # how often a short run is made, each time with other arguments
ROWS = 8  # inputs of a method that its calls take turns with
LONG = 8  # calls in the longest run,
FEW = 3  # which are of a changed method and of so many others,
ASKED = 8  # and calls after them that ask what the object holds


class Method(NamedTuple):
    """A method, or a property, as the calls of it, each on an object of its own, showed it."""

    rows: list  # the arguments of each call, the plainest first (varied)
    params: list  # what the harness says of its parameters, but for the object itself
    changed: bool = False
    fills: bool = True  # whether a call left something else in its object
    gives: bool = True  # whether one gave something, or raised


def varied(rows: list, most: int = ROWS) -> list:
    """So many of these arguments, the plainest first, each parameter in its turn with a value it hasn't had: of add(price, qty) the
    quantity is never 1 each time while only the price beside it changes."""
    left = {json.dumps(row, sort_keys=True): row for row in rows}
    chosen: list[list] = []
    had: list[set] = [set() for _ in rows[0]] if rows else []
    while left and len(chosen) < most:
        turn = (len(chosen) - 1) % len(had) if chosen and had else None
        key = next((key for key, row in left.items() if turn is None or _key(row[turn]) not in had[turn]), next(iter(left)))
        chosen.append(left.pop(key))
        for held, value in zip(had, chosen[-1]):
            held.add(_key(value))
    return chosen


def runs(methods: dict[str, Method], objects: list, rng: random.Random) -> list[dict]:
    """The runs of calls to make, those that are the likeliest to show a change first: {"self": how to make the object, "steps":
    [[method, arguments], ...]}. ``objects``: ways to make one, the plainest first."""
    found: dict[str, dict] = {}

    def take(most: int, made: Iterable[tuple[dict, list]]) -> None:
        enough = len(found) + most
        for how, steps in made:
            if len(found) >= enough:
                break
            run = {"self": how, "steps": steps}
            found.setdefault(_key(run), run)

    objects = objects[:OBJECTS]
    for most, patterns in ((NEAR, _NEAR), (FAR, _FAR)):
        shapes = _shapes(methods, patterns)
        take(most, ((how, steps) for turn in range(TURNS) for how in objects for names in shapes for steps in _values(names, methods, turn)))
    take(DRAWN, itertools.islice(_drawn(methods, objects, rng), DRAWN * 2))
    return [*found.values()]


def asked(methods: dict[str, Method], made: list, rng: random.Random) -> list[dict]:
    """The runs of calls on objects that changed code made, or changed (``made``: how, the plainest first), which look as they did and may
    hold something else: each is asked everything first, then filled and asked, and then used as it comes."""
    found: dict[str, dict] = {}
    gives = [(name, one.rows) for name, one in methods.items() if one.gives]
    every = {name: one._replace(changed=True) for name, one in methods.items()}
    alone = ((how, [[name, rows[turn]]]) for turn in range(TURNS) for how in made for name, rows in gives if turn < min(len(rows), ROWS))
    filled = ((how, steps) for turn in range(TURNS) for how in made[:OBJECTS] for names in _shapes(methods, _AFTER)
              for steps in _values(names, methods, turn))
    for most, runs in ((NEAR, alone), (FAR, filled), (FAR, itertools.islice(_drawn(every, made, rng), FAR * 2) if made else ())):
        for how, steps in itertools.islice(runs, most):
            run = {"self": how, "steps": steps}
            found.setdefault(_key(run), run)
    return [*found.values()]


def shorter(run: dict, most: int = 800) -> Iterator[dict]:
    """A run without some of the calls before its last one, the shortest first."""
    *before, last = run["steps"]
    cut = itertools.chain.from_iterable(itertools.combinations(before, size) for size in range(len(before)))
    return ({"self": run["self"], "steps": [*kept, last]} for kept in itertools.islice(cut, most))


def blame(shown: Sequence[tuple[list[str], set[str]]], known: set[str]) -> dict[str, list[int]]:
    """Which changed functions the runs show to do something else, each with the runs that show it. ``shown``: of each run on which the
    versions part, the functions it calls and the changed ones that ran, within others too. ``known``: those that a call of their own
    already shows to do something else, for which there is a finding. A run in which one of these ran within another call says nothing of
    the rest, and nor does one that a function takes part in which alone does it in another run."""
    alone = {next(iter(ran)) for _, ran in shown if len(ran) == 1}
    found: dict[str, list[int]] = {}
    for i, (calls, ran) in enumerate(shown):
        if not ran or ran - {*calls} & known:
            continue  # what did it isn't in this file, or has its finding
        if len(ran) > 1 and ran & alone:
            continue
        called = [name for name in calls if name in ran]
        found.setdefault(called[-1] if called else min(ran), []).append(i)
    return {name: which for name, which in found.items() if name not in known}


def its_own(name: str) -> bool:
    """Whether an attribute is its class's own affair, by its name: what a cache holds shows in what the methods answer, or is no matter."""
    return name[:1] == "_" or _CACHE.search(name) is not None


_CACHE = re.compile(r"(?i)cache|memoi[sz]")

# Which methods follow which: c one that changed, x one that fills the object, o one that gives something
_NEAR = ("o", "co", "xc", "cco", "xxc", "oco")
_FAR = ("xco", "xyc", "xxco", "cxo", "xxcc", "xcxo", "xxxc", "ccco")
_AFTER = ("xo", "xxo", "xyo")  # on an object that changed code made


def _shapes(methods: dict[str, Method], patterns: Sequence[str]) -> list[tuple[str, ...]]:
    """The methods that each pattern puts one after another, every changed one having its turn."""
    changed = [name for name, one in methods.items() if one.changed]
    kinds = {"x": [name for name, one in methods.items() if one.fills or one.changed],
             "o": [name for name, one in methods.items() if one.gives or one.changed]}
    kinds["y"] = kinds["x"]
    found: dict[tuple[str, ...], None] = {}
    for pattern in patterns:
        free = sorted({*pattern} - {"c"})
        each = [[tuple({**dict(zip(free, names)), "c": c}[letter] for letter in pattern) for names in itertools.product(*(kinds[k] for k in free))]
                for c in (changed if "c" in pattern else [""])]
        found.update(dict.fromkeys(names for turn in itertools.zip_longest(*each) for names in turn if names))
    return [*found]


def _values(names: tuple[str, ...], methods: dict[str, Method], turn: int) -> Iterator[list]:
    """The steps of a run, with arguments: other ones for each call, and then with what the first call was given in the others, as a key
    that is written and read again."""
    yield _steps(names, methods, turn, None)
    if len(names) > 1:
        most = max(len(methods[name].params) for name in names)
        ways: list[int | str] = [0, 1, "all"] if most > 1 else ["all"] if most else []
        yield from (_steps(names, methods, turn, way) for way in ways)


def _steps(names: tuple[str, ...], methods: dict[str, Method], turn: int, way: int | str | None) -> list:
    steps: list = []
    times, used = collections.Counter(names), dict.fromkeys(names, 0)
    theirs, given = [], []  # type: tuple[list, list]  # the parameters and the arguments of the first call that has any
    for name in names:
        rows, params = methods[name][:2]
        row = rows[(turn * times[name] + used[name]) % min(len(rows), ROWS)]
        used[name] += 1
        if way is not None and given:
            row = _linked(row, params, theirs, given, way)
        if not given:
            theirs, given = params, row
        steps.append([name, row])
    return steps


def _linked(row: list, params: list, theirs: list, given: list, way: int | str) -> list:
    """These arguments, with one that the first call was given (``way``: which) in the place that takes such a value, or with each that has
    a place here."""
    row, free = [*row], [*range(len(row))]
    for i in range(len(given)) if way == "all" else [way] if isinstance(way, int) and way < len(given) else []:
        places = [j for j in free if _akin(params[j], theirs[i]) and _sort(row[j]) == _sort(given[i])]
        if places:
            at = min(places, key=lambda j: params[j]["name"] != theirs[i]["name"])
            free.remove(at)
            row[at] = given[i]
    return row


def _drawn(methods: dict[str, Method], objects: list, rng: random.Random) -> Iterator[tuple[dict, list]]:
    """Runs drawn by lot: some calls of a changed method and of a few others, and then every method that gives something is asked, about
    what those calls were given. Any method may fill the object: undo() does nothing to an empty one. The arguments are of the plainest few
    that parameters of that name, or of that type, are given anywhere in the class: so a key comes again, and an amount meets the same one."""
    changed = [name for name, one in methods.items() if one.changed]
    gives = [name for name, one in methods.items() if one.gives or one.changed]
    every = [(param, value) for one in methods.values() for i, param in enumerate(one.params)
             for value in [*{_key(row[i]): row[i] for row in one.rows}.values()][:3]]

    def call(name: str, among: list, share: float) -> list:
        row = rng.choice(methods[name].rows[:4])
        for i, param in enumerate(methods[name].params):
            kin = [value for other, value in among if _akin(param, other) and _sort(value) == _sort(row[i])]
            if kin and rng.random() < share:
                row = [*row[:i], rng.choice(kin), *row[i + 1:]]
        return [name, row]

    while changed:
        first = rng.choice(changed)
        few = [first, *sorted((name for name in methods if name != first), key=lambda name: rng.random() / (2 if methods[name].fills else 1))[:FEW]]
        weights = [3, *(2 if methods[name].fills else 1 for name in few[1:])]
        body = [call(name, every, 0.7) for name in rng.choices(few, weights, k=rng.randint(2, LONG))]
        used = [(param, value) for name, row in body for param, value in zip(methods[name].params, row)]
        asked = [call(name, used, 1.0) for name in gives for _ in range(3 if methods[name].params else 1)]
        rng.shuffle(asked)
        ends = {_key(step): step for step in sorted(asked, key=lambda step: (methods[step[0]].fills, step[0] not in few))}
        steps = [*body, *[*ends.values()][:ASKED]]
        if any(methods[name].changed for name, _ in steps):
            yield rng.choice(objects), steps


def _akin(param: dict, other: dict) -> bool:
    """Whether what one parameter is given is something that the other takes too: they have one name, or one type written."""
    return param["name"] == other["name"] or bool(param.get("annotation")) and param.get("annotation") == other.get("annotation")


def _sort(recipe: dict) -> str:
    (kind, value), = recipe.items()
    return type(value).__name__ if kind == "v" else kind


def _key(recipe) -> str:
    return json.dumps(recipe, sort_keys=True)
