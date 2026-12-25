"""What a call told the objects it was handed: the mail a mailer was to send, the statement a connection was to run.

Where the code calls a method of an object llmproof makes, that method is a mock (_harness.py), and what it was told is recorded inside
the object's state: {"o": ["types", "SimpleNamespace", {"d": [[{"v": "send"}, {"calls": [1, [[by place, by name]]]}]]}]}. Beside the calls
may stand "used", where the code uses what the method gives, "awaited", how many of the calls it awaited, "new", where only the change
calls it, and "gives", that value's own state where it was told something too: ``conn.cursor().execute("SELECT ...")``. Here two such
records are compared, and taken apart for the report and for the proof.
"""

from __future__ import annotations

from typing import Callable

from . import sql

Same = Callable[[dict, dict], bool]  # outcomes.same_value
CUT = {"trunc": "cut"}  # what canon left out of a value too large or too deep to record whole: nothing can be said of it
_NOTHING: tuple[dict, ...] = ({"l": []}, {"d": []}, {"t": []}, {"s": []}, {"v": ""}, {"v": None})
_SAME = {"trunc": "same"}  # in what differs (differing): the other version left this the same
_SINCE = {"trunc": "changed since"}  # an argument your code changed after the call: what it was then, the mock can't say


def by_name(pairs: list) -> dict[str, dict]:
    """What an object holds, by attribute, or a call was given by name: without a name that was left out (CUT), as nobody knows it."""
    return {key["v"]: value for key, value in pairs if key != CUT}


def same_calls(a: list, b: list, same: Same) -> bool:
    """Whether the second version told a mock what the first one did, call by call. Of a question, whose answer the code uses, it is
    enough that neither asks another in its place: whether it is asked twice, or not at all, shows in what the function does."""
    if _asks(a) or _asks(b):
        lost = [x for x in a[1] if not any(same_call(x, y, same) for y in b[1])]
        more = [y for y in b[1] if not any(same_call(x, y, same) for x in a[1])]
        return not (lost and more)
    return a[0] == b[0] and len(a[1]) == len(b[1]) and all(same_call(x, y, same) for x, y in zip(a[1], b[1]))


def _asks(calls: list) -> bool:
    return len(calls) > 2 and "used" in calls[2]


def new(calls: list) -> bool:
    """Whether only the change calls this method: what it tells it is said in a note, and not compared."""
    return len(calls) > 2 and "new" in calls[2]


def awaited(calls: list) -> int | None:
    """How many of the calls the code awaited, or None of a mock with nothing to await."""
    return calls[2].get("awaited") if len(calls) > 2 else None


def _gives(calls: list) -> dict | None:
    return calls[2].get("gives") if len(calls) > 2 else None


def same_call(a: list, b: list, same: Same) -> bool:
    """Whether two calls tell the same. An argument that one passes by place and the other by name is the same, as nothing here knows
    what the method calls it. So are an SQL statement written otherwise (sql.py), None passed by name or left out, and a time limit where
    there was none."""
    if "t" not in a[0] or "t" not in b[0] or "d" not in a[1] or "d" not in b[1]:
        return True  # recorded in part
    mine, theirs = a[0]["t"], b[0]["t"]
    named, others = (by_name(call[1]["d"]) for call in (a, b))
    asked, now = sql.statement(mine, named), sql.statement(theirs, others)
    if asked is not None and now is not None:
        return sql.same(asked, now)
    if not all(_alike(x, y, same) for x, y in zip(mine, theirs)) or not all(_alike(named[name], others[name], same) for name in named if name in others):
        return False
    if len(named) < len(a[1]["d"]) or len(others) < len(b[1]["d"]):
        return True  # what else the two were given wasn't all recorded
    left = {name: value for name, value in named.items() if name not in others and value != {"v": None}}
    more = {name: value for name, value in others.items() if name not in named and value != {"v": None} and "timeout" not in name}
    both = min(len(mine), len(theirs))
    besides, instead, neither = (mine[both:], more, left) if len(mine) > both else (theirs[both:], left, more)
    return not neither and len(besides) == len(instead) and all(any(_alike(x, y, same) for y in instead.values()) for x in besides)


def _alike(a: dict, b: dict, same: Same) -> bool:
    return _SINCE in (a, b) or same(a, b)


def holds(recorded) -> bool:
    """Whether a recorded value holds the calls a mock got, however deep, or did before what is the same was taken out (differing)."""
    if isinstance(recorded, list):
        return any(map(holds, recorded))
    return isinstance(recorded, dict) and (recorded == _SAME or isinstance(recorded.get("calls"), list) or any(map(holds, recorded.values())))


def calls_in(recorded: dict, name: str) -> list[tuple[str, list]]:
    """The calls a recorded value holds, each as what got them, by the name a test gives it, and the list canon made of them:
    ("conn.cursor.return_value.execute", [1, ...])."""
    (kind, val), = recorded.items()
    if kind == "calls":
        gives = _gives(val)
        return [(name, val), *(calls_in(gives, f"{name}.return_value") if gives else [])]
    if kind == "o" and val[2] is not None:
        return [one for key, held in by_name(val[2].get("d", ())).items() for one in calls_in(held, f"{name}.{key}")]
    if kind == "d":
        return [one for key, held in val if "v" in key for one in calls_in(held, f"{name}[{key['v']!r}]")]
    return [one for at, held in enumerate(val) for one in calls_in(held, f"{name}[{at}]")] if kind in ("l", "t") else []


def differing(a: dict, b: dict, same: Same, shown: Callable[[dict, dict], dict] = lambda a, _: a) -> dict:
    """What an argument was left as, ``a``, without what the other version left the same (_SAME), and None for its calls. ``shown``: what is
    asserted of anything else in it that differs (apart.shown)."""
    (ka, va), = a.items()
    (kb, vb), = b.items()
    if same(a, b):
        return dict(_SAME)
    if ka == kb == "calls":
        gives, theirs = _gives(va), _gives(vb)
        within = {"gives": differing(gives, theirs, same, shown)} if gives and theirs else {}
        beside = {name: held for name, held in (va[2] if len(va) > 2 else {}).items() if name != "awaited" or held != awaited(vb)} | within
        return {"calls": [va[0], None if same_calls(va, vb, same) else va[1], *([beside] if beside else [])]}
    if ka == kb == "o" and va[:2] == vb[:2] and va[2] and vb[2] and "d" in va[2] and "d" in vb[2]:
        mine, others = by_name(va[2]["d"]), by_name(vb[2]["d"])  # which may hold more
        return {"o": [*va[:2], {"d": [[{"v": key}, differing(held, others[key], same, shown) if key in others else held] for key, held in mine.items()]}]}
    if ka == kb == "d" and [key for key, _ in va] == [key for key, _ in vb]:
        return {"d": [[key, differing(x, y, same, shown)] for (key, x), (_, y) in zip(va, vb)]}
    if ka == kb and ka in ("l", "t") and len(va) == len(vb):
        return {ka: [differing(x, y, same, shown) for x, y in zip(va, vb)]}
    return shown(a, b)


def left_out(before: dict | None, now: dict | None, same: Same) -> bool:
    """Whether the new version left out a call that had nothing in it: ``rows = db.fetch(ids)`` with no ids, or ``db.commit()`` after a
    loop over no rows. What such a call would have given or done, a mock can't say."""
    idle = any(state in _NOTHING for state in (before or {}).values())
    for at, state in (before or {}).items():
        theirs = dict(calls_in((now or {}).get(at) or {"trunc": ""}, at))
        for name, calls in calls_in(state, at):
            other = theirs.get(name)
            if other is None or other[0] >= calls[0]:
                continue
            if any(_empty(x) and not any(same_call(x, y, same) for y in other[1]) for x in calls[1]) or idle and not any(map(_given, calls[1])):
                return True
    return False


def elsewhere(before: dict | None, now: dict | None, same: Same) -> tuple[str, str] | None:
    """The call the new version makes less often, and the one of the same object it makes in its place, told all that the first was:
    ``db.executemany(sql, rows)`` for a ``db.execute(sql, row)`` each, ``cache.set(key, value, ex=60)`` for a ``set`` and an ``expire``.
    Whether the two come to the same, a mock can't say. By the names calls_in gives them."""
    for at, state in (before or {}).items():
        mine, theirs = dict(calls_in(state, at)), dict(calls_in((now or {}).get(at) or {"trunc": ""}, at))
        for name, calls in mine.items():
            left = theirs.get(name) or [0, []]
            if left[0] >= calls[0]:
                continue
            told = [value for x in calls[1] if not any(same_call(x, y, same) for y in left[1]) for value in _given(x)]
            for instead, made in theirs.items():
                was = mine.get(instead) or [0, []]
                grown = made[0] > was[0] or max((len(_given(call)) for call in made[1]), default=0) > max((len(_given(call)) for call in was[1]), default=0)
                held = [value for call in made[1] for value in _given(call)]
                if grown and instead.rpartition(".")[0] == name.rpartition(".")[0] != "" and all(any(same(x, y) for y in held) for x in told):
                    return name, instead
    return None


def _given(call: list) -> list:
    """The texts, numbers and other plain values a call was given, however deep; not the names it passes them by."""
    return _values([call[0], *(value for _, value in call[1].get("d", ()))])


def _values(told) -> list:
    if isinstance(told, list):
        return [value for one in told for value in _values(one)]
    (kind, val), = told.items()
    return _values(val) if kind in ("l", "t", "s", "fs", "d") else [told]


def _empty(call: list) -> bool:
    return any(value in _NOTHING for value in (*call[0].get("t", ()), *(value for _, value in call[1].get("d", ()))))
