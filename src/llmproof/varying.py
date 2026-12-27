"""What calls with the same input have alike where they don't come to the same: all but the time, a made-up id, what was drawn at random.

A function that stamps what it gives with the time gives something else on each call, and compared whole nothing can be said of it. So the
places at which like calls differ are looked for (places), and put aside in what each version gave (masked). What is left is compared as
ever. Of such a place itself, what is the same on each call still counts (stays): that it is a text, how long it is and what it looks
like, or which items a shuffled list holds.
"""

from __future__ import annotations

import copy
import json
import re

VARIES = "~"  # the kind of a recorded value that stands for one that differs from call to call, by what stays the same of it
# What a text looks like: a time by its digits, an id by its hexadecimal ones, a code by its capitals, anything else by its letters
LOOKS = {"digits": ("[0-9]", "9"), "hex": ("[0-9a-f]", "x"), "capitals": ("[0-9A-Z]", "X"), "letters": ("[0-9A-Za-z]", "x")}
PLAINEST = ("type", "len", "items", *LOOKS)  # what a test asserts of such a place: the first of these that the change made otherwise


def places(likes: list[list[dict]]) -> dict[tuple, set] | None:
    """Where the outcomes of like calls differ, given those of each input, on each version: {the way to a place: what like calls have alike
    there}. None where that says nothing of the rest: one raises and another returns, or one changes an argument that another leaves alone."""
    found: set[tuple] = set()
    for first, *others in likes:
        for other in others:
            if (first["k"], first.get("x")) != (other["k"], other.get("x")):
                return None
            found.update(_apart(_as_one(first), _as_one(other), ()))
    if () in found:
        return None
    alike = {way: {*PLAINEST} for way in found if not any(way[:n] in found for n in range(1, len(way)))}
    for calls in likes:
        for way, kept in alike.items():
            for ones in zip(*(_at(_as_one(call), way) for call in calls)):
                first, *others = map(stays, ones)
                kept.difference_update([what for what in kept if any(other.get(what) != first.get(what) for other in others)])
    return alike


def masked(outcome: dict, alike: dict[tuple, set]) -> dict:
    """An outcome with these places put aside: in the stead of each, what every call has alike there."""
    if outcome["k"] not in ("ok", "raise"):
        return outcome
    whole = _as_one(outcome)
    for way, kept in alike.items():
        whole = _replaced(whole, way, kept)
    parts = whole["dc"][2]
    left = {name[1:]: one for name, one in parts.items() if name not in ("r", "e")}
    return {**outcome, **{name: parts[name] for name in ("r", "e") if name in parts}, **({"m": left} if left else {})}


def same(a: dict, b: dict) -> bool:
    """Whether two versions have the same alike at such a place."""
    return all(b[what] == said for what, said in a.items() if what in b and what != "say")


def holds(recorded: dict) -> bool:
    """Whether a part of a recorded value is put aside."""
    return f'{{"{VARIES}": ' in json.dumps(recorded)


def otherwise(a: dict, b: dict) -> str | None:
    """The first thing that each call has alike at such a place in one version, and otherwise in the other (PLAINEST)."""
    return next((what for what in PLAINEST if what in a and what in b and a[what] != b[what]), None)


def told_apart(one: dict, other: dict) -> tuple[dict, dict]:
    """Two recorded values with, at each place put aside that is otherwise in the other one, what is to be said of it ("say")."""
    one, other = copy.deepcopy((one, other))
    for way in _apart(one, other, ()):
        for pair in zip(_at(one, way), _at(other, way)):
            if all(VARIES in side for side in pair):
                a, b = (side[VARIES] for side in pair)
                say = otherwise(a, b)
                if say:
                    a["say"] = b["say"] = say
    return one, other


def says(outcome: dict) -> bool:
    """Whether an outcome tells anything but the type of what differs from call to call."""
    def tells(one: dict) -> bool:
        (kind, held), = one.items()
        return bool({*held} - {"type"}) if kind == VARIES else bool(held) if _parts(one) is not None else one != {"v": None}
    return outcome["k"] == "raise" or tells(outcome["r"]) or any(kind == "calls" for one in (outcome.get("m") or {}).values() for kind in one)


def said(way: tuple, names: list[str]) -> str:
    """The way to a place as code would write it: result['id'], result[...].at, error.id. names: those of the arguments."""
    first, *steps = way
    text, attribute = {"r": "result", "e": "error"}.get(first) or names[int(first[1:])], False
    for step in steps:
        if step != "vars" and step.startswith("{"):
            key = next(iter(json.loads(step).values()))
            text += f".{key}" if attribute else f"[{key!r}]"
        elif step != "vars":
            text += "[...]" if step == "*" else f"[{step}]" if step.isdigit() else f".{step}"
        attribute = step == "vars"
    return text


def _as_one(outcome: dict) -> dict:
    """What a call gave back, or what the error it raised holds, and how it left what it was handed, as one recorded value."""
    given = {name: outcome[name] for name in ("r", "e") if name in outcome}
    return {"dc": ["", "", {**given, **{f"m{at}": one for at, one in (outcome.get("m") or {}).items()}}]}


def _parts(one: dict) -> list[tuple[str, dict]] | None:
    """What a recorded value is made of (_harness.canon), each part by the step that leads to it: "*" for any item of a list, as another
    call's may be longer. None for one without parts; a set counts as one, since its items have no place."""
    (kind, held), = one.items()
    if kind in ("l", "it"):
        return [("*", item) for item in held]
    if kind == "t":
        return [(str(at), item) for at, item in enumerate(held)]
    if kind == "d":
        return [(json.dumps(key, sort_keys=True), item) for key, item in held]
    if kind == "dc":
        return [*held[2].items()]
    if kind == "nt":
        return [(str(at), item) for at, item in enumerate(held[2])]
    if kind == "o" and held[2] is not None:
        return [("vars", held[2])]
    if kind == "calls":
        return [(name, item) for args, named in held[1] for name, item in (("args", args), ("named", named))]
    return None


def _made(one: dict, parts: list[dict]) -> dict:
    """The recorded value ``one`` with these in the stead of its parts."""
    (kind, held), = one.items()
    if kind == "d":
        return {kind: [[key, part] for (key, _), part in zip(held, parts)]}
    if kind == "dc":
        return {kind: [*held[:2], dict(zip(held[2], parts))]}
    if kind in ("nt", "o"):
        return {kind: [*held[:2], parts if kind == "nt" else parts[0]]}
    if kind == "calls":
        return {kind: [held[0], [[args, named] for args, named in zip(parts[::2], parts[1::2])], *held[2:]]}
    return {kind: parts}


def _apart(one: dict, two: dict, way: tuple) -> list[tuple]:
    """The ways to the places at which two recorded values differ, as deep as they are made alike."""
    if one == two:
        return []
    ones, twos = _parts(one), _parts(two)
    if ones is None or twos is None or [*one] != [*two] or stays(one)["type"] != stays(two)["type"] or \
            [step for step, _ in ones] != [step for step, _ in twos] or "items" in stays(one) and stays(one)["items"] == stays(two)["items"]:
        return [way]
    return [place for (step, a), (_, b) in zip(ones, twos) for place in _apart(a, b, (*way, step))]


def _at(one: dict, way: tuple) -> list[dict]:
    """The values that a way leads to in a recorded one."""
    return [found for step, part in _parts(one) or () if step == way[0] for found in _at(part, way[1:])] if way else [one]


def _replaced(one: dict, way: tuple, kept: set) -> dict:
    if not way:
        return {VARIES: {what: said for what, said in stays(one).items() if what in kept}}
    parts = _parts(one)
    return one if parts is None else _made(one, [_replaced(part, way[1:], kept) if step == way[0] else part for step, part in parts])


def stays(one: dict) -> dict:
    """What two values that differ may have alike all the same: {what it is of them: what it says}."""
    (kind, held), = one.items()
    if kind == VARIES:
        return held
    said: dict = {"type": type(held).__name__ if kind == "v" else [kind, *held[:2]] if kind in ("dc", "nt", "o", "exc") else kind}
    if kind == "v" and isinstance(held, str):
        said.update({"len": len(held), **{name: re.sub(chars, sign, held) for name, (chars, sign) in LOOKS.items()}})
    elif kind in ("l", "t", "it", "s", "fs", "d"):
        said["len"] = len(held)
        if kind in ("l", "t", "it"):  # the same items, in another order
            said["items"] = sorted(json.dumps(item, sort_keys=True) for item in held)
    return said
