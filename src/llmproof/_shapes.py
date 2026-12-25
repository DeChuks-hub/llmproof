"""What a function's code reads of a parameter that says little of itself: a dict's keys, an object's attributes, a list's items.

For a parameter with no type hint, or one that says only dict, list or Any, made-up values never have what the code reads:
``total({'a': 1})`` ends in ``KeyError: 'lines'`` in both versions, so nothing is compared. Here the function is called with
stand-ins (Stand), which note what the code does with them: a key read, an attribute, a loop, a sum, a comparison with 'paid'.
From that (Seen) the next call gets real dicts, lists, texts and numbers, for the code that asks what they are and for functions
written in C, which refuse a stand-in. What was seen comes out as plain JSON (Seen.tree), from which _harness.py makes its inputs.

Each version is watched in a process of its own. What the old code reads is what your callers give; a key that only the new code
reads is never an input (agreed). Like the harness, this imports nothing but the standard library.
"""

from __future__ import annotations

import asyncio
import builtins
import collections.abc
import contextlib
import datetime
import decimal
import functools
import inspect
import itertools
import json
import linecache
import numbers
import opcode
import pathlib
import re
import sys
import time
import traceback
import types
import typing

ROUNDS = 60  # calls of one function with stand-ins, at most
DEEP = 4  # a value this deep inside another holds nothing: what walks a tree comes to its end
STEPS = 20_000  # things done with stand-ins in one call: past them it is stopped, as an endless loop
SECONDS = 2.0  # for all the calls of one function, of the processor's time: a machine with other work learns as much as an idle one
SOON = 0.5  # from then on two calls that show nothing new are enough
SLOWER = 4  # times as long by the clock, for calls that wait

_BUILT_IN: dict = {"str": str, "bytes": bytes, "list": list, "dict": dict, "set": set, "date": datetime.date,
                   "datetime": datetime.datetime, "timedelta": datetime.timedelta, "path": pathlib.Path}
_HAS = {kind: {name for name in dir(cls) if not name.startswith("_")} for kind, cls in _BUILT_IN.items()}
_CALLED = {kind: {name for name in names if callable(getattr(_BUILT_IN[kind], name, None))} for kind, names in _HAS.items()}
_BESIDES = {"flush", "getvalue", "isatty", "readable", "seek", "seekable", "tell", "truncate", "writable"}
_OF_A_FILE = {"read", "readline", "readlines", "write", "writelines", *_BESIDES}  # what an in-memory one has too, and keeps what is written
_NUMBER = ("int", "float")
_ORDERED = ("int", "float", "str", "date", "datetime")  # what one is less than another of
_TEXT_OF = {datetime.date: "date", datetime.datetime: "datetime"}
_SAMPLES: dict = {"bytes": b"data", "date": datetime.date(2024, 3, 15), "datetime": datetime.datetime(2024, 3, 15, 10, 30),
                  "timedelta": datetime.timedelta(minutes=1), "path": pathlib.Path("data.txt"), "bool": True, "none": None}
_PRIMES = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)


class Enough(BaseException):
    """A call has done more with its stand-ins than it may, or taken longer: an endless loop, most likely."""


class Seen:
    """What the code did with one value, over all the calls made so far."""

    def __init__(self, name: str = "", holder: Seen | None = None, made: bool = False):
        self.name, self.holder = name, holder
        self.depth: int = holder.depth + 1 if holder is not None else 0
        self.made: bool = made or holder is not None and holder.made  # by the code, in one call: price * qty, or a part of that
        self.real = False  # a function written in C refused its stand-in: it gets a plain value from then on
        self.tested = False  # the code asks whether it is true
        self.other = False  # the code goes on where it is none of the kinds it asks about
        self.hint = ""  # the kind its type hint says: "dict" of dict, "list" of list[dict]
        self.signs: dict[tuple, int] = {}  # kinds it can be, by something done with it that only those can do
        self.asked: list = []  # kinds the code asks about: isinstance(x, dict)
        self.near: list = []  # what it is compared with
        self.keys: dict[str, Seen] = {}  # what it holds by name, as a dict
        self.attrs: dict[str, Seen] = {}
        self.methods: set = set()  # which of its attributes are called
        self.called: set = set()  # how it was, as a method: (1, ("timeout",)), one argument by place and that one by name
        self.maybe: set = set()  # keys and attributes the code can do without
        self.places: dict[int, Seen] = {}  # what it holds by place: row[0]
        self.size = 0  # how many an unpacking asks for: a, b = pair
        self.least = 0  # how many items it must have
        self.item: Seen | None = None  # what a loop over it gives
        self.key: Seen | None = None  # of a table, whose keys the code doesn't name: prices[name]
        self.value: Seen | None = None
        self.looked: list[Seen] = []  # the values it was looked up by
        self.gives: Seen | None = None  # what a call of it gives
        self.enters: Seen | None = None  # what ``with`` gives of it
        self.awaited = False
        self.kept = False  # the code gives it back, passes it on or writes it out
        self.binary = False  # bytes are written to it
        self.unlike: set = set()  # built-in kinds whose method of that name takes no such call: client.get(url, timeout=5)
        self.inner: Seen | None = None  # what json.loads makes of it
        self.form = ""  # of a text: "int", "float", "date", "datetime", or how strptime is told to read it
        self.apart: tuple | None = None  # of a text the code splits: at what, and into how many parts (0: any number)
        self.hashed = False  # it is a key of a dict, or in a set: no list, and no dict

    def news(self) -> None:
        if not self.made:
            _WATCH[0].news += 1

    def expect(self, spec: tuple) -> None:
        """Take in what a type hint says of it, as _harness.py describes that: ("list", ("dict", ...))."""
        kind = {"iter": "list", "tuplevar": "list", "frozenset": "set"}.get(spec[0], spec[0])
        if kind == "union":
            parts = [part for part in spec[1] if part[0] != "none"]
            if len(parts) == 1:
                self.expect(parts[0])
        elif kind in ("list", "set", "dict"):
            self.hint = kind
            if kind == "dict" and spec[2] != ("any",):
                self.part("value", _one_of(self.name)).expect(spec[2])
                self.part("key", "key")
            elif kind == "list" and spec[1] != ("any",):
                self.part("item", _one_of(self.name)).expect(spec[1])
        elif kind in _BUILT_IN or kind in (*_NUMBER, "bool"):
            self.hint = kind
        elif kind == "literal":
            self.near = [value for value in spec[1] if kind_of(value) in ("int", "float", "str")][:12]
            self.hint = kind_of(spec[1][0]) if len(set(map(kind_of, spec[1]))) == 1 else ""

    def keep(self) -> None:
        if not self.kept:
            self.kept = True
            self.news()

    def sign(self, *kinds: str) -> None:
        if kinds not in self.signs:
            self.news()
        self.signs[kinds] = self.signs.get(kinds, 0) + 1

    def beside(self, value) -> None:
        """It is compared with, or added to, a value of the code's own."""
        kind = kind_of(value)
        if kind:
            self.sign(*(_NUMBER if kind in _NUMBER else (kind,)))
        if kind in ("int", "float", "str") and value not in self.near and len(self.near) < 12:
            self.near.append(value)
            self.news()

    def held(self, where: str, key, name: str = "") -> Seen:
        """What it holds under a key, an attribute's name or a place, seen for the first time or again."""
        found = getattr(self, where)
        if key not in found:
            found[key] = Seen(name or str(key), self)
            self.news()
        return found[key]

    def part(self, which: str, name: str = "") -> Seen:
        """Its item, key, value, what it gives or what its text holds."""
        if getattr(self, which) is None:
            part = Seen(name or self.name, self)
            if which in ("gives", "enters", "inner"):  # conn.cursor() is one step in, as conn.cursor is
                part.depth = self.depth
            setattr(self, which, part)
            self.news()
        return getattr(self, which)

    def join(self, other: Seen) -> Seen:
        """The two as one: a list's first item and its last."""
        both = Seen(self.name or other.name, self.holder)
        both.hint = self.hint or other.hint
        for one in (self, other):
            for kinds, times in one.signs.items():
                both.signs[kinds] = both.signs.get(kinds, 0) + times
            for where in ("keys", "attrs", "places"):
                for key, held in getattr(one, where).items():
                    mine = getattr(both, where)
                    mine[key] = mine[key].join(held) if key in mine else held
            for which in ("item", "key", "value", "gives", "inner", "enters"):
                held = getattr(one, which)
                if held is not None:
                    setattr(both, which, getattr(both, which).join(held) if getattr(both, which) is not None else held)
            both.asked += [kind for kind in one.asked if kind not in both.asked]
            both.near += [value for value in one.near if value not in both.near]
            both.looked += one.looked
            both.methods |= one.methods
            both.called |= one.called
            both.size, both.least, both.form = max(both.size, one.size), max(both.least, one.least), both.form or one.form
            both.tested, both.other = both.tested or one.tested, both.other or one.other
            both.apart, both.hashed = both.apart or one.apart, both.hashed or one.hashed
            both.awaited, both.kept, both.unlike = both.awaited or one.awaited, both.kept or one.kept, both.unlike | one.unlike
            both.binary = both.binary or one.binary
        both.maybe = {name for name in self.maybe | other.maybe if all(name in one.maybe or name not in (*one.keys, *one.attrs) for one in (self, other))}
        return both

    # -- what it is, from all that
    def fits(self) -> list[str]:
        """The built-in kinds that have every attribute the code used, those it called as methods and the others as values."""
        if not self.attrs or set(self.attrs) == {"name"}:
            return []
        called = {name for name in self.attrs if name in self.methods}
        return [kind for kind in _BUILT_IN if kind not in self.unlike and set(self.attrs) <= _HAS[kind]
                and called == {name for name in self.attrs if name in _CALLED[kind]}]

    def file(self) -> str:
        """Of what the code writes to, or reads of, and does nothing else with: whether it holds "text" or "bytes"."""
        if not set(self.attrs) <= _OF_A_FILE or self.methods.isdisjoint(_OF_A_FILE - _BESIDES) or self.enters is not None \
                or any(one.gives is not None and one.gives.awaited for one in self.attrs.values()):
            return ""
        read = [one.gives for name, one in self.attrs.items() if name in ("read", "readline") and one.gives is not None]
        if any(one.shape() not in ("", "json") or one.kinds() and not {"str", "bytes"} & {*one.kinds()} for one in read):
            return ""  # sensor.read() * 2
        return "bytes" if self.binary or any(one.kinds() == ["bytes"] for one in read) else "text"

    def used(self) -> bool:
        """Whether the code makes something of it. Of what ``mailer.send(...)`` gives, it makes nothing."""
        return bool(self.kept or self.tested or self.near or self.asked or self.signs or self.shape())

    def votes(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for kinds in [*self.signs, *([tuple(self.fits())] if self.fits() else [])]:
            for kind in kinds:
                found[kind] = found.get(kind, 0) + 1
        return found

    def kinds(self) -> list[str]:
        """The kinds that go with most of what was done with it."""
        votes = self.votes()
        most = max(votes.values(), default=0)
        return [self.hint] if self.hint else [kind for kind, count in votes.items() if count == most]

    def is_table(self) -> bool:
        """Whether what it was looked up by are the keys of a table, and not places in a list."""
        if self.key is not None:
            return True
        return bool(self.looked) and not any(one is self.item or "int" in one.kinds() and "str" not in one.kinds() for one in self.looked) \
            or any(one is self.item for one in self.looked)

    def shape(self) -> str:
        """The structure the code asks of it: "record", "object", "table", "tuple", "list", "json", "call", or "" for a plain value."""
        fits = self.fits()
        if self.hint and self.hint not in ("dict", "list", "set"):
            return ""
        if self.attrs and not fits and not self.hint:
            return "object"
        if self.enters is not None and not self.keys:
            return "context"
        if self.inner is not None and not self.keys:
            return "json"
        if self.keys:
            return "record"
        if self.key is not None or self.value is not None and self.is_table():
            return "table"
        if self.size or self.item is None and len(self.places) > 1 and min(self.places) >= 0:
            return "tuple"
        if (self.item is not None or self.places or self.value is not None) and "str" not in fits and not self.text():
            return "list"
        if self.gives is not None:
            return "call"
        return ""

    def text(self) -> bool:
        """Whether it is a text, though it is looped over or read by place, as a list is."""
        votes = self.votes()
        return self.hint == "str" or not self.hint and votes.get("str", 0) > max(votes.get(kind, 0) for kind in ("list", "dict", "set"))

    def tree(self, depth: int = 0) -> dict:
        """What was seen of it, as JSON: "is" (its shape, or "plain") and what goes with that, and what the code calls it."""
        # A list of lists or anything, a tree whose branches end in None: two deep is enough
        shape, ends = self.shape(), "none" in self.asked
        if shape and depth >= (2 if self.other or ends else 6):
            return {"is": "plain", "name": self.name, "kinds": ["none"] if ends else [], "near": [], "form": "", "apart": None, "hashed": False,
                    "tested": False, "or": []}
        out: dict = {"name": self.name}
        others = [kind for kind in self.asked if kind not in ("bool", *([] if shape else self.kinds()))]
        if shape in ("record", "object"):
            held = self.keys if shape == "record" else self.attrs
            out["of"] = {name: one.tree(depth + 1) for name, one in held.items()}
            out["maybe"] = sorted(name for name in self.maybe if name in held)
            if shape == "object":
                out["methods"] = sorted(name for name in self.methods if name in held)
                out["calls"] = {name: [[count, [*named]] for count, named in sorted(held[name].called)] for name in out["methods"]}
                out["file"] = self.file()
                # besides its attributes: ``for row in cursor``, ``with connection:``
                out["item"] = self.item.tree(depth + 1) if self.item is not None else None
                out["enters"] = self.enters.tree(depth) if self.enters is not None else None
        elif shape == "table":
            looked = next((one for one in self.looked if one is self.item), next(iter(self.looked), Seen("key")))
            out["key"], out["value"] = (self.key or looked).tree(depth + 1), (self.value or Seen("value")).tree(depth + 1)
        elif shape == "tuple":
            size = self.size or max(at + 1 if at >= 0 else -at for at in self.places)
            by_place = {at % size: one for at, one in self.places.items() if -size <= at < size}
            out["of"] = [(by_place.get(at) or self.item or Seen(self.name)).tree(depth + 1) for at in range(size)]
        elif shape == "list":
            items = [one for one in (self.item, self.value, *self.places.values()) if one is not None]
            out["item"] = functools.reduce(Seen.join, items).tree(depth + 1) if items else Seen(self.name).tree()
            out["least"] = max([self.least, *(at + 1 if at >= 0 else -at for at in self.places)])
            others = [kind for kind in others if kind not in ("list", "tuple", "set")]
        elif shape == "json":
            assert self.inner is not None
            out["of"] = self.inner.tree(depth)
        elif shape == "call":
            assert self.gives is not None
            out["of"], out["used"], out["awaited"] = self.gives.tree(depth), self.gives.used(), self.gives.awaited
        elif shape == "context":
            assert self.enters is not None
            out["of"] = self.enters.tree(depth)
        else:
            out["kinds"], out["near"], out["form"], out["tested"] = self.kinds(), self.near, self.form, self.tested
            out["apart"], out["hashed"] = self.apart and [*self.apart], self.hashed
        if shape in ("record", "table"):
            others = [kind for kind in others if kind != "dict"]
        return {"is": shape or "plain", **out, "or": [*others[:3], *(["any"] if self.other else [])]}


def within(tree: dict) -> typing.Iterator[dict]:
    """What was seen of a value (Seen.tree), and of each that it holds."""
    yield tree
    of = tree.get("of") or ()
    held = [*of.values()] if isinstance(of, dict) and "is" not in of else [of] if isinstance(of, dict) else [*of]
    for one in [*held, *(tree[part] for part in ("item", "key", "value", "enters") if tree.get(part))]:
        yield from within(one)


def agreed(old: dict, new: dict, fresh: list) -> dict:
    """What the inputs for two versions of a function are made of, for one value: what the old one reads of it (Seen.tree), as that is
    what your callers give, and what the new one says where the old one leaves it open: its kind, what it is compared with. ``fresh``
    gets the names only the new one reads, each with those of the old one's that it no longer does: no input has them."""
    shape = old["is"]
    if shape != new["is"]:
        if {shape, new["is"]} == {"record", "object"}:  # a dict before, an object now: so may your callers' be
            fresh += [{"name": name, "of": old["name"], "is": new["is"], "needed": name not in new["maybe"], "gone": [], "class": None} for name in new["of"]]
        return old if shape != "plain" or old["kinds"] or old["form"] or old["apart"] or old["or"] else new
    out = dict(old)
    if shape in ("record", "object"):
        gone = [name for name in old["of"] if name not in new["of"]]
        out["of"] = {name: one if name in gone else agreed(one, new["of"][name], fresh) for name, one in old["of"].items()}
        if not gone and new.get("class"):  # a class of yours that has what both of them read
            out["class"] = new["class"]
        for name in new["of"]:
            if name in old["of"] or old.get("file") and name in _OF_A_FILE:
                continue
            # conn.close(): the old code never asked it of its conn, and the new one makes nothing of what that gives
            told = shape == "object" and name in new["methods"] and not (new["of"][name]["is"] == "call" and new["of"][name]["used"]) and not out["class"]
            if told:
                out["of"][name], out["methods"] = dict(new["of"][name], new=True), [*out["methods"], name]
            fresh.append({"name": name, "of": old["name"], "is": "told" if told else shape, "needed": name not in new["maybe"], "gone": gone,
                          "class": out.get("class")})
    elif shape == "tuple":
        out["of"] = [agreed(one, other, fresh) for one, other in zip(old["of"], new["of"])] + old["of"][len(new["of"]):]
        fresh += [{"name": at, "of": old["name"], "is": shape, "needed": True, "gone": [], "class": None}
                  for at in range(len(old["of"]), len(new["of"]))]
    elif shape == "call":
        out["used"] = old["used"] or new["used"]
        if new["awaited"] and not old["awaited"]:
            fresh.append({"name": "await", "of": old["name"], "is": "await", "needed": True, "gone": [], "class": None})
    elif shape == "plain":
        out["kinds"] = [kind for kind in old["kinds"] if kind in new["kinds"]] or old["kinds"] or new["kinds"]
        out["near"] = [*old["near"], *(value for value in new["near"] if value not in old["near"])]
        out.update({name: old[name] or new[name] for name in ("form", "apart", "tested", "hashed")})
    for part in ("key", "value", "item", "enters", *(["of"] if shape in ("json", "call", "context") else [])):
        if out.get(part) is not None and new[part] is not None:
            out[part] = agreed(out[part], new[part], fresh)
        elif new.get(part) is not None:
            fresh.append({"name": part, "of": old["name"], "is": part, "needed": True, "gone": [], "class": None})
    return out


def kind_of(value) -> str:
    """The kind of a value of the code's own."""
    if isinstance(value, Stand):
        return ""
    for kind, cls in (("bool", bool), ("int", int), ("float", float), ("str", str), ("bytes", bytes), ("datetime", datetime.datetime),
                      ("date", datetime.date), ("timedelta", datetime.timedelta), ("list", (list, tuple)), ("dict", dict),
                      ("set", (set, frozenset)), ("path", pathlib.PurePath), ("int", numbers.Number)):
        if isinstance(value, cls):
            return kind
    return ""


def _kinds_of(classes) -> list[str]:
    """The kinds an ``isinstance`` asks about, and the project's own classes by name."""
    out: list = []
    for cls in classes if isinstance(classes, tuple) else getattr(classes, "__args__", None) or (classes,):
        if isinstance(cls, tuple):
            out += _kinds_of(cls)
        elif cls in (bool, int, float, str, bytes, list, dict, set, tuple):
            out.append(cls.__name__)
        elif cls is frozenset:
            out.append("set")
        elif cls in _TEXT_OF:
            out.append(_TEXT_OF[cls])
        elif cls is type(None):
            out.append("none")
        elif cls in (numbers.Number, numbers.Real, decimal.Decimal):
            out += _NUMBER
        elif cls in (collections.abc.Mapping, collections.abc.MutableMapping):
            out.append("dict")
        elif cls in (collections.abc.Sequence, collections.abc.Iterable, collections.abc.Collection, collections.abc.MutableSequence):
            out.append("list")
        elif isinstance(cls, type) and issubclass(cls, pathlib.PurePath):
            out.append("path")
    return list(dict.fromkeys(out))


class Watch:
    """The calls of one function with stand-ins, and what they have in common."""

    def __init__(self, own: typing.Callable[[str], bool] = lambda module: True) -> None:
        self.own = own  # whether a module is the project's: what the standard library asks of a value says nothing of it
        self.news = 0  # how often something was seen for the first time
        self.answers: dict[tuple, int] = {}  # a place in the code that asks yes or no -> how often it did
        self.bad: set = set()  # answers, (place, yes or no), after which the code raised an error of its own
        self.asked: tuple | None = None  # the last answer given
        self.denied: list[Seen] = []  # values said in this call to be none of the kinds asked about
        self.nothing: list[Seen] = []  # and those given as None
        self.parted: tuple | None = None  # the text the code took apart last, and at what: line.split("=")
        self.looped: tuple | None = None  # what the code looped over last, and the line: up to Python 3.10 it may be a, b, c = row
        self.tried: dict[tuple, tuple] = {}  # an error of a function written in C, and where -> (the values it may have refused, those
        # that got a plain value to no avail)
        self.whole: set[tuple] = set()  # the errors after which all of those got one
        self.steps, self.began = 0, (time.process_time(), time.monotonic())
        self.taken: list[Seen] = []  # what the code took in this call and has made nothing plain of: one of them a function written in C refused
        self.derived: list[tuple] = []  # (what was made, how, of what), in the order made: price * qty
        self.alike: list[tuple] = []  # values compared with, or added to, one another
        self.copied: list[Seen] = []  # those a dict was made of: dict(order), {**order}, User(**row)
        self.order: list[Seen] = []  # the numbers given for real, each one of its own
        self.guess: tuple | None = None  # the error, and the value given for real since
        self.texts: dict[str, Seen] = {}  # the texts given for real: an error that quotes one says how it should be written

    def listens(self, frame: types.FrameType) -> bool:
        """Whether it is the project's code that asks there."""
        return frame.f_code.co_filename != __file__ and self.own(frame.f_globals.get("__name__", ""))

    def spent(self) -> float:
        """How much of its time it has used, in seconds."""
        used, began = self.began
        return max(time.process_time() - used, (time.monotonic() - began) / SLOWER)

    def step(self) -> None:
        self.steps += 1
        if self.steps > STEPS or self.steps % 256 == 0 and self.spent() > SECONDS:
            raise Enough

    def answer(self, first: bool = True) -> bool:
        """Yes the first time this place in the code asks, no the next: so that both of its ways are taken, and loops end."""
        frame = _asker()
        place = (frame.f_code, _at(frame)) if frame is not None else (None, 0)
        self.answers[place] = times = self.answers.get(place, 0) + 1
        said = first if times % 2 else not first
        if (place, said) in self.bad and (place, not said) not in self.bad:
            said = not said
        self.asked = (place, said)
        return said

    def mend(self, error: BaseException) -> bool:
        """Whether an error says something of a value: a key that a copy of it lacks, that a function written in C takes no
        stand-in for it, or how a text is to be written."""
        said, given = str(error), error.args[0] if error.args else None
        if isinstance(error, KeyError) and type(given) is Stand:
            _seen(given).real = fresh = not _seen(given).real
            return fresh
        lacks = [given] if isinstance(error, KeyError) and type(given) is str else re.findall(r"'(\w+)'", said.partition("required")[2]) \
            if isinstance(error, TypeError) and "missing" in said else []
        for one in reversed(self.copied) if lacks else ():
            if any(name not in one.keys for name in lacks):
                for name in lacks:
                    one.held("keys", name)
                one.sign("dict")
                return True
        if isinstance(error, TypeError) and not _raised_here(error):
            return self._refusal((said, _place_in(error)), _refused(error, self.taken), next((kinds for pattern, kinds in _WANTS if pattern.search(said)), ()))
        parts = re.search(r"values to unpack \(expected (\d+)", said)
        if parts and self.looped is not None and self.looped[1:] == _line_of(error) and self.looped[0].size != int(parts[1]):
            self.looped[0].size = int(parts[1])
            return True
        if self.parted is not None and (isinstance(error, IndexError) or "to unpack" in said):  # key, value = line.split("=")
            seen, at = self.parted
            wanted = re.search(r"expected (?:at least )?(\d+)", said)
            if not seen.apart or not seen.apart[1]:
                seen.apart = (at, min(int(wanted[1]) if wanted else 6, 9))
                return True
        for pattern, form in _WRITTEN:
            found = pattern.search(said)
            seen = self.texts.get(found[1]) if found else None
            if found and seen is not None and not seen.form:
                seen.form = form or found[2]
                return True
        if isinstance(error, decimal.InvalidOperation):
            left = [one for one in self.texts.values() if not one.form]
            for one in left:
                one.form = "float"
            return bool(left)
        return False

    def _refusal(self, this: tuple, now: list[Seen], kinds: tuple) -> bool:
        """Give a plain value for one of those that a function written in C may have refused (``now``, the likeliest first), or for the next
        one where that made no difference; for all of them where none alone did. ``this``: the error, and where."""
        first, back = self.tried.setdefault(this, (now, []))
        if self.guess is not None and self.guess[0] == this:
            if any(one not in first for one in now):  # it was that one: the code went on to the next, in a loop
                first, back = self.tried[this] = now, []
            else:
                self.guess[1].real = False
                if kinds:
                    self.guess[1].signs.pop(kinds, None)
                back.append(self.guess[1])
        chosen = [one for one in now if one not in back][:1]
        if not chosen and len(back) > 1 and this not in self.whole:  # it refuses each of them: compare(row["a"], row["b"])
            self.whole.add(this)
            chosen = back
        for one in chosen:
            one.real = True
            if kinds and not one.shape():
                one.sign(*kinds)
        self.guess = (this, chosen[0]) if len(chosen) == 1 else None
        return bool(chosen)

    def settle(self) -> None:
        """After a call: what was seen of a value made of others is true of them too, and values compared are of one kind."""
        for made, how, parents in reversed(self.derived):
            kinds, fits = made.kinds(), made.fits()
            if how == "-" and "timedelta" in fits:
                for one in parents:
                    one.sign("date", "datetime")
            elif how == "-":  # a number less another, or a date less another, or less some days
                known = next((one.kinds() for one in parents if one.kinds()), kinds or _NUMBER)
                other = _NUMBER if set(known) & set(_NUMBER) else ("timedelta",) if "date" in kinds else ("date", "datetime")
                for one in parents:
                    if not one.signs and not one.shape():
                        one.sign(*other)
            elif how == "+" and kinds and not set(kinds) & set(_NUMBER) or how == "same" and kinds:
                for one in parents:
                    one.sign(*kinds)
        for _ in range(2):
            for one, other in self.alike:
                for here, there in ((one, other), (other, one)):
                    if not here.signs and not here.shape() and there.signs and not there.shape():
                        here.sign(*there.kinds())
                        here.near += [value for value in there.near if value not in here.near]
        for made, how, parents in reversed(self.derived):
            if how == "+" and not any(one.signs or one.shape() for one in (made, *parents)):
                for one in parents:
                    one.sign(*_NUMBER)
        self.derived.clear()
        self.alike.clear()

    @contextlib.contextmanager
    def asking(self) -> typing.Iterator[None]:
        """While a call runs: isinstance, hasattr, getattr with a default, callable and json.loads know a stand-in."""
        real = {name: getattr(builtins, name) for name in ("isinstance", "hasattr", "getattr", "setattr", "callable")}
        loads, default, is_a = json.loads, json.JSONEncoder.default, isinstance

        def _isinstance(value, classes, /):
            if type(value) is not Stand or not self.listens(sys._getframe(1)):
                return is_a(value, classes)
            kinds = _kinds_of(classes)
            seen = _seen(value)
            if not kinds or seen.depth > DEEP or not self.answer(first=kinds != ["bool"] and kinds != ["none"]):
                self.denied.append(seen)
                return False
            seen.asked += [kind for kind in kinds if kind not in seen.asked]
            if kinds != ["bool"]:
                seen.sign(*(_NUMBER if set(kinds) == set(_NUMBER) else kinds))
            return True

        def _hasattr(value, name, /):
            if type(value) is not Stand:
                return real["hasattr"](value, name)
            if name.startswith("__") or _seen(value).depth > DEEP or not self.answer():
                return False
            _seen(value).held("attrs", name)
            _seen(value).maybe.add(name)
            return True

        def _getattr(value, name, *default):
            if type(value) is not Stand or not default or name.startswith("__"):
                return real["getattr"](value, name, *default)
            new = name not in _seen(value).attrs
            found = real["getattr"](value, name)
            if new:
                _seen(value).maybe.add(name)
            return found if self.answer() else default[0]

        def _setattr(value, name, new, /):
            if type(name) is Stand:
                _seen(name).sign("str")
                name = str(name)
            real["setattr"](value, name, new)

        def _callable(value, /):
            return real["callable"](value) if type(value) is not Stand else self.answer(first=False)

        def _loads(text, *more, **options):
            if type(text) is not Stand:
                return loads(text, *more, **options)
            _seen(text).sign("str", "bytes")
            return _kid(text, "inner", None, _seen(text).part("inner"))

        def _default(encoder, value):
            if type(value) is not Stand:
                return default(encoder, value)
            _seen(value).other = True  # json.dumps(value): anything JSON has
            return str(value)

        try:
            builtins.isinstance, builtins.hasattr, builtins.getattr = _isinstance, _hasattr, _getattr  # type: ignore[assignment]
            builtins.setattr, builtins.callable = _setattr, _callable  # type: ignore[assignment]
            json.loads, json.JSONEncoder.default = _loads, _default  # type: ignore[assignment,method-assign]
            yield
        finally:
            for name, was in real.items():
                setattr(builtins, name, was)
            json.loads, json.JSONEncoder.default = loads, default  # type: ignore[method-assign]


_WANTS = ((re.compile(r"\bstr(?:ing)?\b|\btext\b|bytes"), ("str",)),
          (re.compile(r"number|integer|\bint\b|\bfloat\b|Decimal|numeric|timedelta"), _NUMBER))
_WRITTEN = ((re.compile(r"invalid literal for int\(\) with base \d+: '(.*)'"), "int"),
            (re.compile(r"could not convert string to float: '(.*)'"), "float"),
            (re.compile(r"Invalid isoformat string: '(.*)'"), "date"),
            (re.compile(r"time data '(.*)' does not match format '(.*)'"), ""))


def _refused(error: BaseException, taken: list[Seen]) -> list[Seen]:
    """The values that a function written in C may have taken no stand-in for: those the line that called it names, or the last ones taken."""
    frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__) if frame.f_code.co_filename != __file__]
    for frame in reversed(frames[-3:]):
        named = [frame.f_locals.get(name) for name in dict.fromkeys(re.findall(r"\w+", _line(frame)))]
        found = [_seen(value) for value in named if type(value) is Stand and not _seen(value).shape()]
        if found:
            return found
    return sorted(taken[:-5:-1], key=lambda one: bool(one.shape()))


def _place_in(error: BaseException) -> tuple:
    """Where the code that called what raised an error stands: two calls of strptime refuse what they are given in the same words."""
    place: tuple = (None, 0)
    at = error.__traceback__
    while at is not None:
        if at.tb_frame.f_code.co_filename != __file__:
            place = at.tb_frame.f_code, at.tb_lasti
        at = at.tb_next
    return place


def _line_of(error: BaseException) -> tuple:
    """The code and the line that an error came of."""
    frame, line = [*traceback.walk_tb(error.__traceback__)][-1]
    return frame.f_code, line


def _line(frame: types.FrameType) -> str:
    return linecache.getline(frame.f_code.co_filename, frame.f_lineno, frame.f_globals)


def _tables(frame: types.FrameType) -> list:
    """The keys of the code's own tables and sets that a line names: RATES[currency], kind in {"a", "b"}."""
    line, found = _line(frame), []
    for name in dict.fromkeys(re.findall(r"[A-Za-z_][\w.]*", line)):
        first, *rest = name.split(".")
        value = frame.f_locals.get(first, frame.f_globals.get(first))
        for part in rest:
            if type(value) is Stand or isinstance(value, (dict, set, frozenset)):
                break
            value = getattr(value, "__dict__", {}).get(part)
        found += list(value) if isinstance(value, (dict, set, frozenset)) else []
    if "{" in line:
        found += [one for value in frame.f_code.co_consts if isinstance(value, frozenset) for one in value]
    return [one for one in found if type(one) in (str, int)][:12]


def look(roots: list[Seen], call: typing.Callable[[], object], named: typing.Iterable[str] = (),
         own: typing.Callable[[str], bool] = lambda module: True, quiet: int = 2) -> str:
    """Call a function with stand-ins, or plain values once they were refused, until so many calls in a row (``quiet``) show nothing
    new of the values at ``roots``. ``named``: the keys its code names, of which some may be read from a copy the watch can't
    follow. Gives how the last call ended: "" where it returned."""
    watch = _WATCH[0] = Watch(own)
    ended = _rounds(watch, call, quiet)
    known = {name for root in roots for one in _walk(root) for name in one.keys}
    unread = [name for name in dict.fromkeys(named) if name not in known] if watch.copied else []
    for name in unread:
        watch.copied[-1].held("keys", name)
        watch.copied[-1].maybe.add(name)
    return _rounds(watch, call, quiet) if unread else ended


def _rounds(watch: Watch, call: typing.Callable[[], object], enough: int) -> str:
    """Call it until so many calls in a row show nothing new. Gives how the last one ended."""
    quiet, ended = 0, ""
    for _ in range(ROUNDS):
        before = watch.news, len(watch.bad)
        watch.steps, watch.asked = 0, None
        watch.taken.clear()
        watch.denied.clear()
        watch.nothing.clear()
        mended, ended = False, ""
        try:
            with watch.asking():
                _keep(_whole(call()))
            for seen in watch.denied:
                seen.other = True
            for seen in watch.nothing:  # so may what holds it be, under the same name: node.left
                above = seen.holder
                while above is not None:
                    if above.name == seen.name and "none" not in above.asked:
                        above.asked.append("none")
                        above.news()
                    above = above.holder
        except KeyboardInterrupt:
            raise
        except BaseException as error:
            ended = f"{type(error).__name__}: {error}"
            watch.settle()
            mended = watch.mend(error)
            if not mended and watch.asked is not None and _raised_here(error):
                watch.bad.add(watch.asked)
        watch.settle()
        quiet = 0 if mended or before != (watch.news, len(watch.bad)) else quiet + 1
        if quiet == enough or watch.spent() > (SOON if quiet > 1 else SECONDS):
            break
    return ended


def _raised_here(error: BaseException) -> bool:
    """Whether the project's code raised the error itself, with a raise or an assert."""
    frame, line = [*traceback.walk_tb(error.__traceback__)][-1]
    return _WATCH[0].listens(frame) and re.match(r"\s*(?:raise|assert)\b", linecache.getline(frame.f_code.co_filename, line)) is not None


def _whole(result):
    """What a lazy result comes to: a coroutine is run, and a generator read, a little."""
    if type(result) is Stand:
        return result
    if isinstance(result, collections.abc.AsyncIterator):
        async def read():
            items = []
            async for item in result:
                items.append(item)
                if len(items) == 20:
                    break
            return items

        return asyncio.run(read())
    if inspect.isawaitable(result):
        async def wait():
            return await result

        return _whole(asyncio.run(wait()))
    return [*itertools.islice(result, 20)] if isinstance(result, collections.abc.Iterator) else result


def _keep(value, depth: int = 0) -> None:
    """The code gives a value back, or passes it on: noted for each stand-in in it."""
    if type(value) is Stand:
        _seen(value).keep()
    elif depth < 3 and type(value) in (list, tuple, set, dict):
        for one in list(value.values() if type(value) is dict else value)[:50]:
            _keep(one, depth + 1)


def _walk(seen: Seen, depth: int = 0) -> typing.Iterator[Seen]:
    yield seen
    if depth < 6:
        for one in (*seen.keys.values(), *seen.attrs.values(), *seen.places.values(), seen.item, seen.key, seen.value):
            if one is not None:
                yield from _walk(one, depth + 1)
        for one in (seen.gives, seen.inner, seen.enters):
            if one is not None:
                yield from _walk(one, depth)


def _asker() -> types.FrameType | None:
    """The frame of the code that asked, past the ones here."""
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    return frame


def _at(frame: types.FrameType) -> int:
    """Where in its code a frame is: on Python 3.11 and 3.12 it may stand in the cache behind the instruction it runs."""
    code, at = frame.f_code.co_code, frame.f_lasti
    while at > 0 and opcode.opname[code[at]] == "CACHE":
        at -= 2
    return at


def _unpacks(frame: types.FrameType | None) -> tuple[str, int]:
    """Whether the code there takes a value apart, a, b = pair ("all") or a, *more = row ("least"), and into how many."""
    if frame is None or frame.f_lasti < 0:
        return "", 0
    code, at = frame.f_code.co_code, _at(frame)
    name = opcode.opname[code[at]]
    if name == "UNPACK_SEQUENCE":
        return "all", code[at + 1]
    return ("least", code[at + 1]) if name == "UNPACK_EX" else ("", 0)


def _named_place(frame: types.FrameType | None) -> bool:
    """Whether the place asked for is written in the code, row[0], and not counted to, row[i]."""
    if frame is None or frame.f_lasti < 2:
        return True
    return opcode.opname[frame.f_code.co_code[_at(frame) - 2]] in ("LOAD_CONST", "LOAD_SMALL_INT")


_WATCH: list[Watch] = [Watch()]


def _seen(stand: Stand) -> Seen:
    return object.__getattribute__(stand, "_llmproof_seen")


def _kids(stand: Stand) -> dict:
    return object.__getattribute__(stand, "_llmproof_kids")


def _kid(stand: Stand, where: str, key, seen: Seen, owner: Stand | None = None):
    """The same stand-in each time the code takes the same thing from a value in one call."""
    kids = _kids(stand)
    if (where, key) not in kids:
        kids[(where, key)] = given(seen, owner)
    if type(kids[(where, key)]) is Stand:
        _used(seen)
        _WATCH[0].taken.append(seen)
    return kids[(where, key)]


def _used(seen: Seen) -> Seen:
    """Once the code has made a text or a number of a value, that is what a function written in C is given."""
    taken = _WATCH[0].taken
    taken[:] = [one for one in taken if one is not seen]
    return seen


def given(seen: Seen, owner: Stand | None = None):
    """A stand-in for a value; or a plain one like it, once a function written in C has refused the stand-in; or None, for what
    is too deep inside another: a tree's leaf has no branches."""
    if seen.depth > DEEP + 1:
        _WATCH[0].nothing.append(seen)
        return None
    return plain(seen) if seen.real and (owner is None or seen.name not in _seen(owner).methods) else Stand(seen, owner)


def plain(seen: Seen, depth: int = 0):
    """A plain value of the shape seen so far."""
    shape = seen.shape() if depth < 6 else ""
    if shape == "record":
        return {name: plain(one, depth + 1) for name, one in seen.keys.items()}
    if shape == "object":
        return types.SimpleNamespace(**{name: plain(one, depth + 1) if name not in seen.methods else _giving(one, depth)
                                        for name, one in seen.attrs.items()})
    if shape == "table":
        return {(sample(seen.key) if seen.key is not None else "a"): plain(seen.value or Seen("value"), depth + 1)}
    if shape == "tuple":
        return tuple(plain(seen.places.get(at) or seen.item or Seen(seen.name), depth + 1) for at in range(seen.size or max(seen.places) + 1))
    if shape == "list":
        held = [one for one in (seen.item, seen.value, *seen.places.values()) if one is not None]
        one = functools.reduce(Seen.join, held) if held else Seen(seen.name)
        return [plain(one, depth + 1) for _ in range(max(seen.least, 2))]
    if shape == "json" and seen.inner is not None:
        return json.dumps(plain(seen.inner, depth), default=str)
    if shape == "context" and seen.enters is not None:
        return contextlib.nullcontext(plain(seen.enters, depth))
    return _giving(seen, depth) if shape == "call" else sample(seen)


def _giving(seen: Seen, depth: int):
    gives = plain(seen.gives, depth) if seen.gives is not None else None
    return lambda *args, **kwargs: gives


def _apart(value):
    """A stand-in's place taken by a plain sample, for a function written in C."""
    return sample(_seen(value)) if type(value) is Stand else value


class Stand:
    """Stands for a value llmproof knows nothing of, does whatever the code asks, and notes it."""

    __slots__ = ("_llmproof_kids", "_llmproof_owner", "_llmproof_seen")

    def __init__(self, seen: Seen, owner: Stand | None = None):
        object.__setattr__(self, "_llmproof_seen", seen)
        object.__setattr__(self, "_llmproof_owner", owner)
        object.__setattr__(self, "_llmproof_kids", {})

    # -- attributes and calls
    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        _WATCH[0].step()
        if ("set", name) in _kids(self):
            return _kids(self)[("set", name)]
        return _kid(self, "attrs", name, _seen(self).held("attrs", name), self)

    def __setattr__(self, name: str, value) -> None:
        _WATCH[0].step()
        _keep(value)
        _kids(self)[("set", name)] = value
        _seen(self).held("attrs", name).beside(value)
        _seen(self).maybe.add(name)

    def __call__(self, *args, **kwargs):
        watch = _WATCH[0]
        watch.step()
        seen, owner = _seen(self), object.__getattribute__(self, "_llmproof_owner")
        _keep(args)
        _keep(kwargs)
        if owner is not None and seen.name == "write" and args and isinstance(args[0], (bytes, bytearray)):
            _seen(owner).binary = True
        if owner is None:
            return _kid(self, "gives", None, seen.part("gives"))
        seen.called.add((len(args), tuple(sorted(kwargs))))
        if seen.name not in _seen(owner).methods:
            _seen(owner).methods.add(seen.name)
            watch.news += 1
        named = [kind for kind in _BUILT_IN if seen.name in _CALLED[kind]]
        kinds = [kind for kind in named if _takes(kind, seen.name, args, kwargs)] if not _asks_a_server(_seen(owner), seen.name, args) else []
        _seen(owner).unlike |= {*named} - {*kinds}
        return _method(owner, seen.name, kinds, args, kwargs) if kinds else _kid(self, "gives", None, seen.part("gives"))

    # -- awaited, or entered by a with
    def __await__(self):
        seen = _seen(self)
        if not seen.awaited:
            seen.awaited = True
            seen.news()
        return self
        yield  # a generator, as Python asks of what is awaited

    def __enter__(self):
        _WATCH[0].step()
        return _kid(self, "enters", None, _seen(self).part("enters"))

    def __exit__(self, *error) -> None:
        pass

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *error) -> None:
        pass

    # -- a container
    def __getitem__(self, key):
        _WATCH[0].step()
        if type(key) is not Stand and not isinstance(key, slice) and ("[]", key) in _kids(self):
            return _kids(self)[("[]", key)]
        return _look(self, key)

    def __setitem__(self, key, value) -> None:
        _WATCH[0].step()
        seen = _seen(self)
        if type(key) is str:
            seen.sign("dict")
        elif type(key) is int:
            seen.sign("list")
        elif type(key) is Stand:
            _note_lookup(seen, _seen(key))
        if type(value) is Stand and type(key) is Stand:
            seen.part("value")
        if type(key) is not slice:
            _kids(self)[("[]", key)] = value
        _keep(value)

    def __delitem__(self, key) -> None:
        self[key]
        _kids(self).pop(("[]", key), None)

    def __contains__(self, value) -> bool:
        watch, seen = _WATCH[0], _seen(self)
        watch.step()
        if type(value) is Stand:
            _note_lookup(seen, _seen(value))
        elif _made_up(value):
            seen.part("key", "key").sign("str")
        elif type(value) is str:
            seen.sign("dict", "list", "str", "set")
            seen.maybe.add(value)
        else:
            seen.sign("list", "set", "dict")
        return watch.answer()

    def __iter__(self):
        watch, seen = _WATCH[0], _seen(self)
        watch.step()
        frame = _asker()
        how, count = _unpacks(frame)
        if not how and seen.size:
            how, count = "all", seen.size
        if not how and frame is not None:
            watch.looped = seen, frame.f_code, frame.f_lineno
        if how == "all":
            seen.size = max(seen.size, count)
            return iter([_kid(self, "places", at, seen.held("places", at, f"{seen.name}")) for at in range(count)])
        seen.least = max(seen.least, count)
        seen.sign("list", "str", "dict", "set")
        if seen.depth > DEEP:
            return iter(())
        return iter([_kid(self, "item", at, seen.part("item", _one_of(seen.name))) for at in range(count + 2)])

    def __reversed__(self):
        return iter(self)

    def __next__(self):
        seen, kids = _seen(self), _kids(self)
        seen.sign("iterator")
        kids["next"] = kids.get("next", 0) + 1
        if kids["next"] > 2:
            raise StopIteration
        return _kid(self, "item", kids["next"], seen.part("item", _one_of(seen.name)))

    def __len__(self) -> int:
        _WATCH[0].step()
        _seen(self).sign("list", "str", "dict", "set")
        return 0 if _seen(self).depth > DEEP else _seen(self).size or 2

    def __bool__(self) -> bool:
        _WATCH[0].step()
        _seen(self).tested = True
        return _seen(self).depth <= DEEP and _WATCH[0].answer()

    # -- a text
    def __str__(self) -> str:
        seen = _used(_seen(self))
        seen.keep()
        return str(sample(seen))

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        seen = _used(_seen(self))
        seen.keep()
        if spec[-1:] and spec[-1:] in "eEfFgG%n,":
            seen.sign(*_NUMBER)
        elif spec[-1:] and spec[-1:] in "dxXob":
            seen.sign("int")
        elif "%" in spec:
            seen.sign("date", "datetime")
        try:
            return format(sample(seen), spec)
        except (TypeError, ValueError):
            return str(self)

    def __fspath__(self) -> str:
        _used(_seen(self)).sign("path", "str")
        return str(sample(_seen(self)))

    # -- a number
    def __int__(self) -> int:
        _used(_seen(self)).sign("int", "float", "str")
        return 2

    def __float__(self) -> float:
        _used(_seen(self)).sign("float", "int", "str")
        return 2.0

    def __index__(self) -> int:
        _used(_seen(self)).sign("int")
        return 1

    def __hash__(self) -> int:
        _seen(self).hashed = True
        frame = _asker()
        if frame is not None:
            for key in _tables(frame):
                _seen(self).beside(key)
        return id(self)

    # -- compared
    def __eq__(self, other):
        return _compared(self, other)

    def __ne__(self, other):
        return _compared(self, other, first=False)

    def __lt__(self, other):
        _seen(self).sign(*_ORDERED)
        return _compared(self, other)

    __le__ = __gt__ = __ge__ = __lt__

    # -- kept as it is by a copy
    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


def _compared(stand: Stand, other, first: bool = True) -> bool:
    watch = _WATCH[0]
    watch.step()
    if type(other) is Stand:
        watch.alike.append((_seen(stand), _seen(other)))
    else:
        _seen(stand).beside(other)
    return watch.answer(first)


def _one_of(name: str) -> str:
    """What one of these is called: "line" of "lines"."""
    lowered = name.lower()
    if lowered.endswith("ies") and len(name) > 4:
        return name[:-3] + "y"
    return name[:-1] if lowered.endswith("s") and not lowered.endswith("ss") and len(name) > 2 else ""


def _note_lookup(seen: Seen, key: Seen) -> None:
    if not any(key is one for one in seen.looked):
        seen.looked.append(key)
        seen.news()


def _look(stand: Stand, key):
    """What ``value[key]`` gives."""
    seen = _seen(stand)
    if _made_up(key):
        seen.sign("dict")
        seen.part("key", "key").sign("str")
        return _kid(stand, "value", key, seen.part("value", _one_of(seen.name)))
    if type(key) is str:
        seen.sign("dict")
        return _kid(stand, "keys", key, seen.held("keys", key))
    if type(key) is int:
        if seen.key is not None or any("dict" in kinds and "list" not in kinds for kinds in seen.signs):
            seen.part("key").beside(key)
            return _kid(stand, "value", key, seen.part("value", _one_of(seen.name)))
        seen.sign("list", "str")
        if not _named_place(_asker()):
            return _kid(stand, "item", key, seen.part("item", _one_of(seen.name)))
        return _kid(stand, "places", key, seen.held("places", key, _one_of(seen.name) or seen.name))
    if isinstance(key, slice):
        seen.sign("list", "str")
        for end in (key.start, key.stop, key.step):
            if type(end) is Stand:
                _seen(end).sign("int")
        return stand
    if type(key) is Stand:
        _note_lookup(seen, _seen(key))
        return _kid(stand, "value", id(key), seen.part("value", _one_of(seen.name)))
    seen.part("key").beside(key)
    return _kid(stand, "value", None, seen.part("value", _one_of(seen.name)))


def _method(holder: Stand, name: str, kinds: list, args: tuple, kwargs: dict):
    """What a method that texts, lists, dicts, dates or paths have gives, on a stand-in for one."""
    watch, owner, key = _WATCH[0], _seen(holder), args[0] if args else None
    if name in ("get", "pop", "setdefault") and args and type(key) is not int:
        where = "value"
        at: object = None
        if type(key) is Stand:
            _note_lookup(owner, _seen(key))
            at, seen = id(key), owner.part("value", _one_of(owner.name))
        elif _made_up(key):
            owner.part("key", "key").sign("str")
            at, seen = key, owner.part("value", _one_of(owner.name))
        elif type(key) is str:
            new = key not in owner.keys
            where, at, seen = "keys", key, owner.held("keys", key)
            if new and (name != "pop" or len(args) > 1):
                owner.maybe.add(key)
        else:
            owner.part("key").beside(key)
            seen = owner.part("value", _one_of(owner.name))
        if len(args) > 1:
            seen.beside(args[1])
        given = _kid(holder, where, at, seen)
        return given if watch.answer() else args[1] if len(args) > 1 else None if name != "pop" else given
    if name in ("items", "keys", "values", "popitem") and not args:
        return _table(holder, owner, name)
    if name in ("append", "add", "insert", "remove", "discard", "index", "count") and args and "str" not in _likely(owner, kinds):
        value = args[-1]
        if type(value) is Stand:
            watch.alike.append((owner.part("item", _one_of(owner.name)), _seen(value)))
        elif owner.item is not None or name in ("append", "add", "remove"):
            owner.part("item", _one_of(owner.name)).beside(value)
        return 1 if name in ("index", "count") else None
    if name == "pop":
        return _kid(holder, "item", 0, owner.part("item", _one_of(owner.name)))
    if name in ("extend", "update", "sort", "reverse", "clear"):
        for one in args:
            if type(one) is Stand:
                watch.alike.append((owner, _seen(one)))
        return None
    if name == "copy":
        return holder
    likely = _likely(owner, kinds)
    for one in (*args, *kwargs.values()):
        if type(one) is Stand and likely == ["str"]:
            _seen(one).sign("str")
    if name in ("split", "rsplit", "partition", "rpartition") and likely == ["str"]:
        at = _apart(key if args else kwargs.get("sep"))
        watch.parted = (owner, at if type(at) is str else " ")
        owner.apart = owner.apart or (watch.parted[1], 2 if "partition" in name else 0)
    of = next((_SAMPLES[kind] for kind in likely if kind in _SAMPLES), None) if likely != ["str"] and likely else None
    of = sample(owner, text=True) if of is None else of
    return getattr(of, name)(*map(_apart, args), **{k: _apart(v) for k, v in kwargs.items()})


_CLIENT = re.compile(r"client|session|http|request|api$|conn|gateway|service", re.IGNORECASE)


def _asks_a_server(owner: Seen, name: str, args: tuple) -> bool:
    """Whether it is client.get(url), and no dict's get: by the name, where the code doesn't write the key itself."""
    return name in ("get", "pop") and bool(args) and _CLIENT.search(owner.name) is not None and not owner.keys \
        and (type(args[0]) is Stand or _made_up(args[0]))


def _made_up(key) -> bool:
    """Whether the code put a key together from what it was given, f"{sku}-{size}", and doesn't write it out itself."""
    frame = _asker()
    return type(key) is str and frame is not None and key not in frame.f_code.co_consts and \
        any(len(text) < len(key) and text in key for text in _WATCH[0].texts if text)


@functools.lru_cache(maxsize=None)
def _signature(kind: str, name: str) -> inspect.Signature | None:
    try:
        return inspect.signature(getattr(_BUILT_IN[kind], name))
    except ValueError:  # Python doesn't say what it takes
        return None


def _takes(kind: str, name: str, args: tuple, kwargs: dict) -> bool:
    """Whether a method of a built-in kind takes such a call. A dict's get doesn't take ``client.get(url, timeout=5)``."""
    signature = _signature(kind, name)
    try:
        if signature is not None:
            signature.bind(None, *args, **kwargs)
    except TypeError:
        return False
    return True


def _likely(owner: Seen, kinds: list) -> list:
    """Of the kinds that have a method, those that go with what else was seen."""
    votes = owner.votes()
    most = max((votes.get(kind, 0) for kind in kinds), default=0)
    left = [kind for kind in kinds if votes.get(kind, 0) == most]
    return ["str"] if "str" in left else left


def _table(holder: Stand, owner: Seen, name: str) -> list | tuple:
    """What items(), keys() and values() give: of a table, two of each; to a copy, dict(order), the keys known by now."""
    frame = _asker()
    if name == "keys" and frame is not None and "keys" not in frame.f_code.co_names:
        if not any(owner is one for one in _WATCH[0].copied):
            _WATCH[0].copied.append(owner)
        return list(owner.keys)
    pairs: list[tuple] = [(key, _kid(holder, "keys", key, owner.keys[key])) for key in owner.keys] if owner.keys else \
        [(_kid(holder, "key", at, owner.part("key", "key")), _kid(holder, "value", at, owner.part("value", _one_of(owner.name))))
         for at in range(2)]
    return pairs[0] if name == "popitem" else pairs if name == "items" else [pair[name == "values"] for pair in pairs]


def _reckon(how: str, first, second=None, *, whole: bool = False):
    """What an operator gives: a value made of the others, whose kind says theirs."""
    watch = _WATCH[0]
    watch.step()
    parents = [_seen(one) for one in (first, second) if type(one) is Stand]
    beside = next((one for one in (first, second) if type(one) is not Stand and one is not None), None)
    made = Seen(made=True)
    if how == "+" or how == "-" and kind_of(beside) not in ("", *_NUMBER):
        kind = kind_of(beside)
        if kind == "timedelta":
            kinds: tuple = ("date", "datetime")
        elif kind in ("date", "datetime") and how == "-":
            kinds = ("date", "datetime")
        else:
            kinds = _NUMBER if kind in _NUMBER else (kind,) if kind else ()
        if kinds:
            for one in parents:
                one.sign(*kinds)
            made.sign(*(("timedelta",) if how == "-" and kinds[0] == "date" else kinds))
        elif len(parents) > 1:
            watch.alike.append(tuple(parents))
    elif how in ("&", "|", "^") and not isinstance(beside, int):
        for one in parents:
            one.sign("set", "dict") if how == "|" else one.sign("set")
        return first if type(first) is Stand else second
    elif how != "-" or beside is not None:
        for one in parents:
            one.sign("int") if whole else one.sign(*_NUMBER)
        made.sign(*_NUMBER)
    watch.derived.append((made, how, parents))
    return Stand(made)


def _operators() -> None:
    """Give Stand the operators, each both ways round."""
    for name, how in (("add", "+"), ("sub", "-"), ("mul", "*"), ("truediv", "/"), ("floordiv", "//"), ("mod", "%"), ("pow", "**"),
                      ("and", "&"), ("or", "|"), ("xor", "^"), ("lshift", "<<"), ("rshift", ">>")):
        def forth(self, other, *_, how=how):
            return _reckon(how, self, other, whole=how in ("<<", ">>"))

        def back(self, other, *_, how=how):
            return _reckon(how, other, self, whole=how in ("<<", ">>"))

        setattr(Stand, f"__{name}__", forth)
        setattr(Stand, f"__r{name}__", back)
    for name in ("neg", "pos", "abs", "invert", "round", "trunc", "floor", "ceil"):
        def alone(self, *_, whole=name == "invert"):
            return _reckon("1", self, whole=whole)

        setattr(Stand, f"__{name}__", alone)
    setattr(Stand, "__divmod__", lambda self, other: (_reckon("//", self, other), _reckon("%", self, other)))
    setattr(Stand, "__rdivmod__", lambda self, other: (_reckon("//", other, self), _reckon("%", other, self)))


_operators()


def sample(seen: Seen, text: bool = False):
    """A plain value of the kind a value seems to be: a number of its own for each, or a text that is its name."""
    kinds = seen.kinds()
    if text or "str" in kinds or not kinds:
        said = seen.apart[0].join("123456789"[:seen.apart[1]]) if seen.apart and seen.apart[1] else written(seen.form) if seen.form else \
            next((one for one in seen.near if isinstance(one, str) and one), "") or seen.name or "a"
        _WATCH[0].texts[said] = seen
        return said
    for kind in kinds:
        if kind in _SAMPLES:
            return _SAMPLES[kind]
    order = _WATCH[0].order
    if not any(one is seen for one in order):
        order.append(seen)
    number = _PRIMES[next(at for at, one in enumerate(order) if one is seen) % len(_PRIMES)]
    return number if "int" in kinds else float(number)


def written(form: str) -> str:
    """A text as a number or a date is written."""
    if form in ("int", "float"):
        return "12" if form == "int" else "2.5"
    moment = datetime.datetime(2024, 3, 15, 10, 30)
    return moment.date().isoformat() if form == "date" else moment.isoformat() if form == "datetime" else moment.strftime(form)
