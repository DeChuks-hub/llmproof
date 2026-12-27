"""Objects of your own classes: what counts as a change in one, how a proof shows it, and how a report says it.

Found on 25 December 2026. Of 24 plain breaks inside such objects (in a list of them, in one that another holds, in any that also holds a
lock), llmproof proved 4: it had no way to write the test, and said nothing of the others. And ``self.note = ""``, added to an ``__init__``,
was "Behaviour changed", as was a private attribute by another name: 6 of 8 correct changes to a class were called broken.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from llmproof import _harness as h
from llmproof import apart, engine, render, report
from llmproof import outcomes as oc
from llmproof.engine import Options, check

V1, V2, V3 = {"v": 1}, {"v": 2}, {"v": 3}
CUT = {"trunc": "cut"}  # past what is recorded of one value


def obj(cls: str = "Cart", **held) -> dict:
    return {"o": ["shop", cls, {"d": [[{"v": name}, value] for name, value in held.items()]}]}


def item(cls: str = "Item", **held) -> dict:
    return {"dc": ["shop", cls, held]}


def values(*held) -> dict:
    return {"l": [*held]}


def in_part(**held) -> dict:
    """An object of which one attribute was past what is recorded of a value: the sort puts it first, and nobody knows its name."""
    (_, (module, cls, held)), = obj(**held).items()
    return {"o": [module, cls, {"d": [[CUT, CUT], *held["d"]]}]}


# ---------------------------------------------------------------- what counts as a change

@pytest.mark.parametrize("old, new, same", [
    (obj(size=V1), obj(size=V1), True),
    (obj(size=V1), obj(size=V2), False),
    (obj(size=V1), obj(size=V1, note={"v": ""}), True),  # one more breaks nothing that was there
    (obj(size=V1, note={"v": ""}), obj(size=V1), False),
    (item(size=V1), item(size=V1, note={"v": ""}), True),
    (item(size=V1, note={"v": ""}), item(size=V1), False),
    (item(size=V1), item(size=V2, note={"v": ""}), False),
    (item(size=V1), {"o": ["shop", "Item", {"d": [[{"v": "size"}, V1]]}]}, True),  # a dataclass that says how it is equal now
    (obj(size=V1), obj("Basket", size=V1), False),
    (obj(_held=values(V1)), obj(_items=values(V1)), True),  # a private one is the class's own affair: by another name
    (obj(_held=values(V1)), obj(_held={"d": [[{"v": 0}, V1]]}), True),  # or kept in another way
    (obj(_held={"v": None}), obj(_held=values()), True),
    (obj(_held={"v": "3"}), obj(_held=V3), True),
    (obj(_held=values(V1)), obj(_held={"t": [V1]}), True),
    (obj(_held={"s": [V1]}), obj(_held={"fs": [V1]}), True),
    (obj(_held=values(V1)), obj(_held=values(V2)), False),  # but the same list with something else in it isn't that
    (obj(_held=values(V1)), obj(_held={"t": [V2]}), False),
    (obj(_total=V2), obj(_total={"f": "2.5"}), False),
    (obj(_open={"v": True}), obj(_open={"v": False}), False),
    (obj(cart=obj(size=V1)), obj(cart=obj(size=V1, note=V1)), True),  # the same of an object that it holds
    (obj(cart=obj(size=V1)), obj(cart=obj(size=V2)), False),
    (values(obj(size=V1), obj(size=V1)), values(obj(size=V1), obj(size=V2)), False),
    ({"o": ["shop", "Cart", None]}, {"o": ["shop", "Cart", None]}, True),
    ({"o": ["shop", "Cart", None]}, obj(), False),
    ({"t": [V1, V2]}, {"nt": ["shop", "Pair", [V1, V2]]}, True),  # a tuple whose parts have names now
    ({"nt": ["shop", "Pair", [V1, V2]]}, {"t": [V1, V2]}, False),
    ({"new": ["shop", "Item", {"size": V1}]}, {"new": ["shop", "Item", {"size": V1, "note": V1}]}, False),  # a call that makes one
    ({"cycle": ["shop", "Node"]}, obj("Node", name=V1), True),  # it was compared where it holds itself
    (obj("Node", name=V1), {"cycle": ["shop", "Node"]}, True),
    ({"cycle": ["shop", "Node"]}, {"cycle": ["shop", "Leaf"]}, False),
    ({"cycle": ["shop", "Node"]}, {"v": None}, False),
    ({"cycle": ["builtins", "list"]}, values(V1), True),
    (CUT, V1, True),  # nothing is said of it
    ({"d": [[CUT, CUT], [V1, V1]]}, {"d": [[V1, V1], [V2, V2]]}, True),  # nor of a key that one of the two recordings hasn't
    ({"d": [[V1, V1], [V2, V2]]}, {"d": [[CUT, CUT], [V1, V1]]}, True),
    ({"d": [[CUT, CUT], [V1, V1]]}, {"d": [[V1, V3], [V2, V2]]}, False),  # but what both have is compared
    ({"d": [[CUT, CUT], [V1, V1]]}, {"d": [[V1, V1]]}, False),  # and how many there are
    ({"s": [CUT, V2]}, {"s": [V1, V2]}, True),
    ({"s": [CUT, V2]}, {"s": [V1, V2, V3]}, False),
    (obj(_held={"s": [V1, V2]}), obj(_held={"fs": [CUT, V1]}), True),
    (in_part(size=V1), obj(size=V1, note=V1), True),
    (obj(size=V1, note=V1), in_part(size=V1), True),
    (obj(size=V1, note=V1), in_part(size=V2), False),
    ({"o": ["shop", "Cart", CUT]}, obj(size=V1), True),
    (obj(size=V1), {"o": ["shop", "Cart", CUT]}, True),
    (obj(size=V1), {"o": ["shop", "Basket", CUT]}, False),
])
def test_an_object_is_compared_by_what_code_that_reads_it_can_tell(old, new, same):
    assert oc.same_value(old, new) is same


@pytest.mark.parametrize("old, new, places", [
    (values(V1), values(V2), [((), values(V1), values(V2))]),  # no object in it: one place
    (obj(size=V1, items=values(V1), note=V1), obj(size=V1, items=values()), [
        ((["attr", "items"],), values(V1), values()), ((["attr", "note"],), V1, None)]),
    (values(obj(size=V1), obj(size=V2)), values(obj(size=V1), obj(size=V3)), [((["item", V1], ["attr", "size"]), V2, V3)]),
    (values(obj(size=V1)), values(), [((), values(obj(size=V1)), values())]),
    ({"d": [[{"v": "a"}, obj(size=V1)], [{"v": "b"}, V1]]}, {"d": [[{"v": "a"}, obj(size=V2)], [{"v": "c"}, V1]]}, [
        ((["item", {"v": "b"}],), V1, None), ((["item", {"v": "c"}],), None, V1), ((["item", {"v": "a"}], ["attr", "size"]), V1, V2)]),
    ({"nt": ["shop", "Pair", [obj(size=V1), V1]]}, {"nt": ["shop", "Pair", [obj(size=V2), V1]]}, [((["item", {"v": 0}], ["attr", "size"]), V1, V2)]),
    ({"it": [obj(size=V1)]}, {"it": [obj(size=V2)]}, [((["list"], ["item", {"v": 0}], ["attr", "size"]), V1, V2)]),
    ({"s": [obj(size=V1)]}, {"s": [obj(size=V2)]}, [((["list"], ["item", {"v": 0}], ["attr", "size"]), V1, V2)]),
    ({"s": [obj(size=V1), obj(size=V2)]}, {"s": [obj(size=V1), obj(size=V3)]}, [  # in no order: none of them is the second
        ((), {"s": [obj(size=V1), obj(size=V2)]}, {"s": [obj(size=V1), obj(size=V3)]})]),
    (item(line=obj(size=V1), more=V1), item(line=obj(size=V2), more=V1), [((["attr", "line"], ["attr", "size"]), V1, V2)]),
    (obj(size=V1), obj("Basket", size=V1), [((), obj(size=V1), obj("Basket", size=V1))]),
    (obj(a=obj(b=obj(size=V1)), size=V1), obj(a=obj(b=obj(size=V2)), size=V2), [  # the nearest first
        ((["attr", "size"],), V1, V2), ((["attr", "a"], ["attr", "b"], ["attr", "size"]), V1, V2)]),
    (obj(_held=values(V1), size=V1), obj(_held=values(V2), size=V1), [((["attr", "_held"],), values(V1), values(V2))]),
    (obj(_held=values(V1), lines=values(obj(size=V1))), obj(_held=values(V2), lines=values(obj(size=V2))), [  # only what others see too
        ((["attr", "lines"], ["item", {"v": 0}], ["attr", "size"]), V1, V2)]),
    (obj(size=V1), obj(size=V1, note=V1), []),
    ({"d": [[CUT, CUT], [{"v": "a"}, obj(size=V1)]]}, {"d": [[{"v": "a"}, obj(size=V2)], [{"v": "b"}, V1]]}, [
        ((["item", {"v": "a"}], ["attr", "size"]), V1, V2)]),
    ({"d": [[{"v": "a"}, obj(size=V1)], [{"v": "b"}, V1]]}, {"d": [[CUT, CUT], [{"v": "a"}, obj(size=V2)]]}, [
        ((["item", {"v": "a"}], ["attr", "size"]), V1, V2)]),
    (obj(size=V1, note=V1), in_part(size=V2), [((["attr", "size"],), V1, V2)]),
], ids=["no object", "attributes", "in a list", "one fewer", "in a dict", "in a named tuple", "in what a generator gives", "alone in a set", "in a set",
        "in a dataclass", "another class", "nested", "private", "private and not", "the same", "a dict recorded in part", "now in part", "an object recorded in part"])
def test_the_places_where_two_values_differ(old, new, places):
    assert [tuple(place) for place in apart.places(old, new)] == places


def test_a_value_too_large_to_record_whole_is_compared_by_what_both_recordings_hold():
    """The two rarely end at the same place: a class that keeps one thing more leaves a little less room for what comes after it."""
    prices = {f"p{n}": n for n in range(3000)}
    for held in (prices, set(range(5000)), [prices], types.SimpleNamespace(**prices), list(range(5000))):
        whole, shorter = h.canon(held), h.canon(held, budget=[3900])
        assert whole != shorter
        assert oc.same_value(whole, shorter) and oc.same_value(shorter, whole)
        assert apart.places(whole, shorter) == apart.places(shorter, whole) == []
    other = h.canon({**prices, "p7": 0}, budget=[3900])
    assert not oc.same_value(h.canon(prices), other)
    one, two = (h.canon(types.SimpleNamespace(**{**prices, "p7": n}), budget=budget) for n, budget in ((7, None), (0, [3900])))
    assert [tuple(place) for place in apart.places(one, two)] == [((["attr", "p7"],), {"v": 7}, {"v": 0})]


def test_a_value_that_can_be_written_is_asserted_whole_and_any_other_where_the_two_differ():
    assert apart.shown(values(V1), values(V2)) == values(V1)
    assert apart.shown(item(size=V1), item(size=V2)) == item(size=V1)
    logger = {"r": "<Logger shop>"}
    assert apart.shown(obj(size=V1, log=logger), obj(size=V2, log=logger)) == {"at": [[[["attr", "size"]], V1]]}
    assert apart.shown(values(obj(), V1), values(obj(), V2)) == {"at": [[[["item", V1]], V1]]}
    assert apart.shown(values(obj(size=V1)), values(obj(size=V1))) == {"at": []}  # the same: there is nothing to say of it
    assert apart.shown(obj(size=V1), None) == {"at": []}  # the other version raised
    assert apart.shown({"s": [obj(size=V1), obj(size=V2)]}, {"s": [obj(size=V1), obj(size=V3)]}) == {"at": None}  # none of it can be written
    many, others = (obj(**{name: value for name in "abcde"}) for value in (V1, V2))
    assert [way for way, _ in apart.shown(many, others)["at"]] == [[["attr", "a"]], [["attr", "b"]], [["attr", "c"]]]


# ---------------------------------------------------------------- how a proof shows it

GOODS = '''import functools
import logging
import threading
from dataclasses import dataclass, field


class Line:
    def __init__(self, name, price):
        self.name = name
        self.price = price


class Free(Line):
    pass


class Bin:
    __slots__ = ("size", "__lid")

    def __init__(self, size):
        self.size = size


class Order:
    def __init__(self, *lines, **more):
        self.lines = list(lines)
        vars(self).update(more)

    def add(self, line):
        self.lines.append(line)


class Job:
    def __init__(self, size):
        self.log = logging.getLogger("goods")
        self.lock = threading.Lock()
        self.size = size


class Worker(threading.Thread):
    def __init__(self, size):
        super().__init__()
        self.size = size


class Basket:
    def __init__(self, *prices):
        self.prices = prices

    @functools.cached_property
    def total(self):
        return sum(self.prices)


@dataclass
class Kept:
    size: int
    total: int = field(init=False)

    def __post_init__(self):
        self.total = self.size * 2


@dataclass
class Noted:
    size: int
    note: str = field(default="", compare=False)


@dataclass(eq=False)
class Alone:
    size: int


@dataclass
class Unset:
    size: int
    total: int = field(init=False)


@dataclass
class Plain:
    size: int


def ring(name):
    one = Order(name=name)
    one.own = [one]
    return one


'''
ORDER, LINES, PLAIN = {"new": ["goods", "Order", {}]}, {"l": []}, {"new": ["goods", "Plain", {"size": V1}]}
# what a function does before the change and after it, what it is handed, and what the test asserts
CHANGES = {
    "an attribute": ("return Line('a', 6)", "return Line('a', 9)", {}, ["assert f().price == 6"]),
    "two attributes": ("return Line('a', 6)", "return Line('b', 9)", {}, ["result = f()", "assert result.name == 'a'", "assert result.price == 6"]),
    "an attribute that is gone": ("return Order(note='a')", "return Order()", {}, ["assert f().note == 'a'"]),
    "in a list": ("return [Line('a', 1), Line('b', 2)]", "return [Line('a', 1), Line('b', 3)]", {}, ["assert f()[1].price == 2"]),
    "one fewer in a list": ("return [Line('a', 1), Line('b', 2)]", "return [Line('a', 1)]", {}, ["assert len(f()) == 2"]),
    "in a dict": ("return {'a': Line('a', 1)}", "return {'a': Line('a', 2)}", {}, ["assert f()['a'].price == 1"]),
    "a key that is gone": ("return {'a': Line('a', 1), 'b': Line('b', 1)}", "return {'a': Line('a', 1)}", {}, ["assert 'b' in f()"]),
    "a key that is new": ("return {'a': Line('a', 1)}", "return {'a': Line('a', 1), 'b': 2}", {}, ["assert 'b' not in f()"]),
    "in a tuple": ("return Line('a', 1), 1", "return Line('a', 2), 1", {}, ["assert f()[0].price == 1"]),
    "in what a generator gives": ("return (Line(n, 1) for n in 'ab')", "return (Line(n, 2) for n in 'ab')", {}, [
        "result = list(f())", "assert result[0].price == 1", "assert result[1].price == 1"]),
    "alone in a set": ("return {Line('a', 1)}", "return {Line('a', 2)}", {}, ["assert list(f())[0].price == 1"]),
    "in an object that it holds": ("return Order(Line('a', 1))", "return Order(Line('a', 2))", {}, ["assert f().lines[0].price == 1"]),
    "beside a lock": ("return Job(1)", "return Job(2)", {}, ["assert f().size == 1"]),
    "another class": ("return [Line('a', 1)]", "return [Free('a', 1)]", {}, ["assert type(f()[0]).__name__ == 'Line'"]),
    "an object, and none now": ("return [Line('a', 1)]", "return [None]", {}, ["assert type(f()[0]).__name__ == 'Line'"]),
    "none, and an object now": ("return [None, Line('a', 1)]", "return [Line('a', 1), Line('a', 1)]", {}, ["assert f()[0] is None"]),
    "a tuple of them, and a list now": ("return Line('a', 1),", "return [Line('a', 1)]", {}, ["assert type(f()).__name__ == 'tuple'"]),
    "in slots": ("return [Bin(1)]", "return [Bin(2)]", {}, ["assert f()[0].size == 1"]),
    "an error": ("return ValueError('below zero')", "return ValueError('negative')", {}, ["assert str(f()) == 'below zero'"]),
    "another error": ("return [ValueError('a')]", "return [TypeError('a')]", {}, ["assert type(f()[0]).__name__ == 'ValueError'"]),
    "a list in it": ("return Order(1, 2)", "return Order(2, 1)", {}, ["assert f().lines == [1, 2]"]),
    "nan in it": ("return Order(rate=float('nan'))", "return Order(rate=1.5)", {}, ["assert math.isnan(f().rate)"]),
    "one that holds itself": ("return ring('a')", "return ring('b')", {}, ["assert f().name == 'a'"]),
    "a field that no call gives": ("return Kept(1)", "return Kept(2)", {}, ["result = f()", "assert result.size == 1", "assert result.total == 2"]),
    "a plain dataclass": ("return Plain(1)", "return Plain(2)", {}, ["assert f() == Plain(size=1)"]),
    "four places": ("return Order(a=1, b=1, c=1, d=1)", "return Order(a=2, b=2, c=2, d=2)", {}, [
        "result = f()", "assert result.a == 1", "assert result.b == 1", "assert result.c == 1"]),
    "what a partial calls": ("return functools.partial(round, ndigits=1)", "return functools.partial(round, ndigits=2)", {}, [
        "assert f().keywords == {'ndigits': 1}"]),
    "in what it was handed": ("order.size = 1", "order.size = 2", {"order": ORDER}, [
        "order = Order()", "result = f(order)", "assert result is None", "assert order.size == 1"]),
    "in a list that it was handed": ("lines.append(Line('a', 1))", "lines.append(Line('a', 2))", {"lines": LINES}, [
        "lines = []", "result = f(lines)", "assert result is None", "assert lines[0].price == 1"]),
    "in that and in what it gives": ("order.size = 1\n    return Line('a', 1)", "order.size = 2\n    return Line('a', 2)", {"order": ORDER}, [
        "order = Order()", "result = f(order)", "assert result.price == 1", "assert order.size == 1"]),
    "only in that": ("order.size = 1\n    return Line('a', 1)", "order.size = 2\n    return Line('a', 1)", {"order": ORDER}, [
        "order = Order()", "f(order)", "assert order.size == 1"]),
    "a dataclass that it was handed": ("one.size = 5", "one.size = 6", {"one": PLAIN}, [
        "one = Plain(size=1)", "result = f(one)", "assert result is None", "assert one == Plain(size=5)"]),
}


@contextlib.contextmanager
def loaded(folder: Path, source: str):
    """The module goods, for as long as it is looked at: every module that is loaded is one of yours to llmproof's own tests too."""
    folder.mkdir()
    (folder / "goods.py").write_bytes(source.encode())
    sys.path.insert(0, str(folder))
    importlib.invalidate_caches()
    h._is_yours.cache_clear()
    try:
        yield importlib.import_module("goods")
    finally:
        sys.path.remove(str(folder))
        sys.modules.pop("goods", None)
        h._is_yours.cache_clear()


@pytest.fixture
def goods(tmp_path):
    with loaded(tmp_path / "goods", GOODS) as module:
        yield module


@pytest.fixture(scope="module")
def proofs(tmp_path_factory):
    """For each of CHANGES: the lines of its test, and whether that passes on the code before the change and on the code after it."""
    top = tmp_path_factory.mktemp("proofs")
    sources = [GOODS + "".join(f"def f{n}({', '.join(given)}):\n    {code[at]}\n\n\n" for n, (*code, given, _) in enumerate(CHANGES.values())) for at in (0, 1)]
    outcomes = []
    for folder, source in zip(("before", "after"), sources):
        with loaded(top / folder, source) as module:
            outcomes.append([h.call_with(h.resolve_target(module, f"f{n}"), [h.build(recipe) for recipe in given.values()], h.Watchdog(lambda: None), 5)
                             for n, (*_, given, _) in enumerate(CHANGES.values())])
    written = {}
    for n, (name, (*_, given, _)) in enumerate(CHANGES.items()):
        params = [{"name": one, "kind": "POSITIONAL_OR_KEYWORD", "default": None} for one in given]
        meta, imp = {"module": "goods", "qualname": f"f{n}", "kind": "function", "params": params}, render.Imports()
        lines, _ = render.body(meta, [*given.values()], outcomes[0][n], imp, engine._arg_changes(outcomes[0][n], outcomes[1][n]))
        written[name] = [re.sub(rf"\bf{n}\(", "f(", line) for line in lines]
        for folder in ("before", "after"):
            (top / folder / f"test_{n}.py").write_text(render.module_text(["doc"], "test_it", lines, imp), encoding="utf-8")
    passed = []
    for folder in ("before", "after"):
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider"], cwd=top / folder, capture_output=True, text=True)
        passed.append({int(n) for n in re.findall(r"^PASSED test_(\d+)\.py", run.stdout, re.MULTILINE)})
    return {name: (lines, n in passed[0], n in passed[1]) for n, (name, lines) in enumerate(written.items())}


@pytest.mark.parametrize("name", CHANGES)
def test_the_proof_asserts_the_places_that_differ_and_only_the_code_before_the_change_passes_it(proofs, name):
    lines, before, after = proofs[name]
    assert lines == CHANGES[name][3]
    assert before and not after


def test_where_nothing_of_it_differs_the_call_is_made_and_where_none_of_it_can_be_written_there_is_no_test():
    imp = render.Imports()
    assert render.assertion("price(3)", {"k": "ok", "r": {"at": []}}, imp) == ["price(3)"]
    assert render.assertion("order", {"k": "ok", "r": {"at": []}}, imp) == []  # a name alone is no call: there is nothing to do
    with pytest.raises(render.NotRenderable, match="what differs"):
        render.assertion("price(3)", {"k": "ok", "r": {"at": None}}, imp)


def test_one_test_for_several_planted_bugs_looks_at_the_places_of_each():
    def bug(*results):
        return engine._Survivor(None, "untested", 0, None, {0: tuple({"k": "ok", "r": result} for result in results)})

    was = obj(a=V1, b=V1, c=V1)
    first, second, neither = bug(was, obj(a=V2, b=V1, c=V1)), bug(was, obj(a=V1, b=V2, c=V1)), bug(was, was)
    a, b = [[["attr", "a"]], V1], [[["attr", "b"]], V1]
    assert engine._Run._args_for([first, second], 0) == {"result": {"at": [a, b]}}
    assert engine._Run._args_for([first, neither], 0) == engine._Run._args_for([neither, first], 0) == {"result": {"at": [a]}}
    assert engine._Run._args_for([first, bug({"s": [was, obj()]}, {"s": [obj(), obj()]})], 0) == {"result": {"at": None}}, "one can't be shown"


# ---------------------------------------------------------------- how a report says it

@pytest.mark.parametrize("old, new, said", [
    (V1, V2, ("1", "2")),
    (obj(size=V1), obj(size=V2), ("<Cart object> with size as 1", "<Cart object> with size as 2")),
    (obj(size=V1), obj("Basket", size=V1), ("<Cart object>", "<Basket object>")),
    (values(obj(size=V1)), values(obj(size=V2)), ("[<Cart object>] with [0].size as 1", "[<Cart object>] with [0].size as 2")),
    (values(obj(size=V1)), values(), ("[<Cart object>]", "[]")),
    (obj(owner=V1, size=V1), obj(size=V2), ("<Cart object> with owner as 1 and size as 1", "<Cart object> with no owner and size as 2")),
    (obj(a=V1, b=V1, c=V1), obj(a=V2, b=V2, c=V2), ("<Cart object> with a as 1 and b as 1 (1 more differs)", "<Cart object> with a as 2 and b as 2 (1 more differs)")),
    ({"exc": ["builtins", "ValueError", "a"]}, {"exc": ["builtins", "ValueError", "b"]}, ("ValueError('a')", "ValueError('b')")),
    ({"s": [obj(size=V1), obj()]}, {"s": [obj(size=V2), obj()]}, ("{<Cart object>, <Cart object>}", "{<Cart object>, <Cart object>}")),
])
def test_two_objects_that_read_alike_are_told_apart_by_what_they_hold(old, new, said):
    assert apart.said(old, new) == said


def test_a_value_that_makes_no_sense_reads_as_a_value():
    assert render.text(values(V1, {"f": "1e"})) == "<value>"  # in a report's JSON that something else wrote


def test_what_a_call_left_in_what_it_was_handed_is_told_by_place():
    def left(*held):
        return {"k": "ok", "r": {"v": None}, "m": {"0": obj(lines=values(*held), size=V1)}}

    for line in (item, obj):
        assert engine._describe_pair(left(line(price=V1)), left(line(price=V2)), [{"name": "self"}]) == (
            "returned None and left self.lines[0].price as 1", "returned None and left self.lines[0].price as 2")


# ---------------------------------------------------------------- what is recorded of an object

def held(recorded: dict) -> dict:
    """What a recorded object holds, by attribute."""
    return oc.attributes(recorded)


def test_an_object_is_recorded_by_what_it_holds_in_its_slots_too(goods):
    assert h.canon(goods.Bin(1)) == {"o": ["goods", "Bin", {"d": [[{"v": "size"}, V1]]}]}  # one that isn't set isn't there
    assert held(h.canon(functools.partial(round, ndigits=2))) == {
        "args": {"t": []}, "func": {"ref": ["builtins", "round"]}, "keywords": {"d": [[{"v": "ndigits"}, V2]]}}
    assert h._snapshot(goods.Bin(1)) == h.canon(goods.Bin(1)) and h._mutable(goods.Bin(1))


def test_what_pythons_own_machines_hold_is_nothing_of_yours(goods):
    """A logger's cache of what it writes changed with every line that a change added, and used up what is recorded of one value."""
    assert held(h.canon(goods.Job(1))) == {"lock": {"o": ["_thread", "lock", None]}, "log": {"o": ["logging", "Logger", {"d": [[{"v": "name"}, {"v": "goods"}]]}]}, "size": V1}
    assert held(h.canon(goods.Worker(1))) == {"size": V1}  # a thread's name and number, which go up with each that is made
    basket = goods.Basket(1, 2)
    before = h.canon(basket)
    assert basket.total == 3 and h.canon(basket) == before, "what a property keeps once it is asked"


def test_a_dataclass_is_written_whole_only_where_its_fields_make_it_and_compare_it(goods):
    assert h.canon(goods.Plain(1)) == {"dc": ["goods", "Plain", {"size": V1}]}
    assert h.canon(goods.Kept(1)) == {"o": ["goods", "Kept", {"d": [[{"v": "size"}, V1], [{"v": "total"}, V2]]}]}
    assert h.canon(goods.Unset(1)) == {"o": ["goods", "Unset", {"d": [[{"v": "size"}, V1]]}]}  # was an "error of the function's"
    assert "o" in h.canon(goods.Noted(1)) and "o" in h.canon(goods.Alone(1))


def test_an_object_that_holds_itself_ends_where_it_does(goods):
    ring = h.canon(goods.ring("a"))
    assert held(ring) == {"lines": values(), "name": {"v": "a"}, "own": values({"cycle": ["goods", "Order"]})}
    loop: list = [1]
    loop.append(loop)
    assert h.canon(loop) == values(V1, {"cycle": ["builtins", "list"]})
    twice = goods.Line("a", 1)
    assert "cycle" not in str(h.canon([twice, twice])), "held twice, it doesn't hold itself"


def test_a_large_object_of_a_librarys_leaves_room_for_what_is_beside_it(goods, monkeypatch):
    class Session:
        def __init__(self):
            self.rows = list(range(5000))

    monkeypatch.setattr(h, "_is_yours", lambda name: name == "goods")
    recorded = held(h.canon(goods.Order(a=Session(), size=1)))
    assert recorded["size"] == V1 and recorded["a"]["o"][2] is not None
    assert oc.same_value(h.canon([*range(5000)]), h.canon([*range(4500), *range(500)])), "past 4,000 parts nothing is said"


def test_a_call_that_gives_an_object_more_or_works_out_what_it_keeps_changed_nothing_in_it():
    def left(size=V1, line=V1, **more):
        return {"0": {"d": [[V1, obj(size=size, lines=values(item(size=line)), **more)]]}}

    was = left(_total={"v": None})
    for now, law in ((left(_total=V2, note=V1), "held"), (left(size=V2), "broke"), (left(line=V2), "broke"), (left(size={"v": True}), "broke"),
                     ({"0": {"d": [[V1, obj(size=V1, lines=values())]]}}, "broke"), ({"0": {"d": [[V1, obj(size=V1)]]}}, "broke"), ({"0": {"d": []}}, "broke")):
        assert h._pure(was, now) == law, now


# ---------------------------------------------------------------- an attribute that the other version works out, or has as the class's own

READ = '''import functools
from dataclasses import dataclass


class Cart:
    currency = "eur"

    def __init__(self, price, count):
        self.price, self.count = price, count

    @property
    def total(self):
        return self.price * self.count

    @property
    def broken(self):
        raise RuntimeError("no such thing")

    def size(self):
        return self.count


class Offer(Cart):
    pass


@dataclass
class Line:
    price: int

    @functools.cached_property
    def total(self):
        return self.price * 2


@dataclass
class Kept:
    price: int
'''


def test_what_the_other_version_keeps_on_an_object_is_read_wherever_this_one_has_it(tmp_path, monkeypatch):
    names = {"names": ["broken", "currency", "price", "size", "total", "vanished"], "fields": True}
    monkeypatch.setitem(h.READS, "goods", {"Cart": names, "Line": {"names": ["price", "total"], "fields": False}, "Kept": {"names": ["price"], "fields": True}})
    cart = {"price": {"v": 3}, "count": V2, "currency": {"v": "eur"}, "total": {"v": 6}}  # no method, and nothing that can't be read
    with loaded(tmp_path / "read", READ) as goods:
        assert held(h.canon(goods.Cart(3, 2))) == cart and held(h.canon(goods.Offer(3, 2))) == cart
        assert held(h.canon(goods.Line(3))) == {"price": {"v": 3}, "total": {"v": 6}}  # its fields aren't those it had: never written as Line(price=3)
        assert h.canon(goods.Kept(3)) == {"dc": ["goods", "Kept", {"price": {"v": 3}}]}


def test_each_version_is_told_what_to_read_by_the_names_its_own_modules_have(tmp_path):
    """A file that moved into a package is another module there, and one whose package your code names in full is known by both names."""
    for name in ("new/shop/__init__.py", "new/shop/carts.py", "base/carts.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"")
    found = {"Cart": {"names": ["total"], "fields": True}}
    run = types.SimpleNamespace(root=tmp_path / "new", ws=types.SimpleNamespace(base=tmp_path / "base"), lifts={("carts", ""): ("old.carts", "")}, kept_in={},
                                kept=[(types.SimpleNamespace(path="shop/carts.py", old_path="carts.py"), found),
                                      (types.SimpleNamespace(path="shop/plain.py", old_path="plain.py"), {})])
    assert engine._Run._reads(run, False) == {"shop.carts": found}
    assert engine._Run._reads(run, True) == {"carts": found, "old.carts": found}


# ---------------------------------------------------------------- the whole way

LEDGER = '''from dataclasses import dataclass


class Cart:
    def __init__(self, price: int, count: int):
        self.price = price
        self.count = count
        self.total = price * count


class Account:
    def __init__(self, balance: int):
        self.balance = balance


class Shop:
    def __init__(self, name: str):
        self.name = name
        self.currency = "eur"


@dataclass
class Line:
    price: int
    count: int
    total: int


class Page:
    def __init__(self, rows: int):
        self.rows = rows

    @property
    def last(self) -> int:
        return self.rows // 10


def cart(price: int, count: int) -> Cart:
    return Cart(price, count)


def account(balance: int) -> Account:
    return Account(balance)


def shop(name: str) -> Shop:
    return Shop(name)


def line(price: int, count: int) -> Line:
    return Line(price, count, price * count)


def page(rows: int) -> Page:
    return Page(rows)
'''
OTHERWISE = '''from dataclasses import dataclass


class Cart:
    def __init__(self, price: int, count: int):
        self.price = price
        self.count = count

    @property
    def total(self) -> int:
        return self.price * self.count


class Account:
    def __init__(self, balance: int):
        self.balance = balance

    @property
    def balance(self) -> int:
        return self._balance

    @balance.setter
    def balance(self, value: int) -> None:
        self._balance = value


class Shop:
    currency = "eur"

    def __init__(self, name: str):
        self.name = name


@dataclass
class Line:
    price: int
    count: int

    @property
    def total(self) -> int:
        return self.price * self.count


class Page:
    def __init__(self, rows: int):
        self.rows = rows
        self.last = rows // 10


def cart(price: int, count: int) -> Cart:
    return Cart(price=price, count=count)


def account(balance: int) -> Account:
    return Account(balance=balance)


def shop(name: str) -> Shop:
    return Shop(name=name)


def line(price: int, count: int) -> Line:
    return Line(price=price, count=count)


def page(rows: int) -> Page:
    return Page(rows=rows)
'''


def test_an_attribute_that_became_a_property_or_the_classs_own_reads_as_it_did(make_repo):
    repo = make_repo({"ledger.py": LEDGER}, {"ledger.py": OTHERWISE})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    assert not result.findings, report.text(result)
    assert not [note for note in result.notes if "left out a difference" in note or "can't write" in note], result.notes


def test_what_changed_beside_it_and_a_property_that_gives_something_else_are_proven(make_repo):
    new = OTHERWISE.replace("Cart(price=price, count=count)", "Cart(price=price, count=min(count, 1))").replace("return self._balance", "return self._balance + 1").replace(
        'currency = "eur"', 'currency = "usd"').replace("Line(price=price, count=count)", "Line(price=price, count=abs(count))").replace("self.last = rows // 10", "self.last = rows // 9")
    repo = make_repo({"ledger.py": LEDGER}, {"ledger.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    tests = {finding.function.partition(".")[2]: finding.test_source for finding in result.findings}
    assert {"cart", "account", "shop", "line", "page"} <= set(tests), report.text(result)
    asserted = {name: re.findall(r"    assert (.+)\n", tests[name]) for name in ("cart", "account", "shop", "line", "page")}
    for name, attribute in (("cart", "count"), ("account", "balance"), ("shop", "currency"), ("line", "count"), ("page", "last")):
        assert any(re.search(rf"\.{attribute} == ", one) for one in asserted[name]), (name, asserted[name])
    assert "Line(" not in "".join(asserted["line"]), asserted["line"]  # which takes no total now


SHOP = '''import logging


class Line:
    def __init__(self, name, price):
        self.name = name
        self.price = price


class Price:
    __slots__ = ("amount",)

    def __init__(self, amount: int) -> None:
        self.amount = amount

    def double(self) -> None:
        self.amount = self.amount * 2


class Cart:
    def __init__(self) -> None:
        self.log = logging.getLogger("shop")
        self.lines = []
        self._last = None

    def add(self, price: int) -> None:
        self.log.debug("one more")
        self.lines.append(Line("a", price * 2))

    def put(self, price: int) -> None:
        self._last = Line("b", price)

    def last(self) -> Line:
        return self._last


def lines(prices: list[int]) -> list[Line]:
    return [Line(str(i), p * 2) for i, p in enumerate(prices)]


def halves(prices: list[int]) -> list[Line]:
    return [Line("a", p / 2) for p in prices]


def both(price: int) -> set[Line]:
    return {Line("a", price), Line("b", price * 2)}
'''


def test_a_change_inside_objects_of_your_own_is_proven_wherever_they_sit(make_repo):
    new = SHOP.replace('Line("a", price * 2)', 'Line("a", price * 3)').replace("self.amount * 2", "self.amount * 3").replace("Line(str(i), p * 2)", "Line(str(i), p * 3)") \
        .replace('Line("a", p / 2)', 'Line("a", p / (len(prices) - 1))').replace('Line("b", price * 2)', 'Line("b", price * 3)') \
        .replace('self._last = Line("b", price)', 'self._last = Line("b", price + bool(self._last))')
    repo = make_repo({"shop.py": SHOP}, {"shop.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    found = {finding.function.partition(".")[2]: finding for finding in result.findings}
    assert {name: finding.kind for name, finding in found.items()} == dict.fromkeys(("lines", "halves", "Price.double", "Cart.add", "Cart.put"), "changed"), report.text(result)
    assert "    result = lines([1, 2, 3])\n    assert result[0].price == 2\n    assert result[1].price == 4\n" in found["lines"].test_source, found["lines"].test_source
    assert "ZeroDivisionError" in found["halves"].actual and found["halves"].expected.startswith("returned [<Line object>"), found["halves"]
    assert "    assert result is None\n    assert obj.amount == 6\n" in found["Price.double"].test_source, found["Price.double"].test_source
    assert "    assert result is None\n    assert obj.lines[0].price == 6\n" in found["Cart.add"].test_source, found["Cart.add"].test_source
    assert re.search(r"    obj\.put\(.+\)\n    obj\.put\((.+)\)\n    assert obj\.last\(\)\.price == \1\n", found["Cart.put"].test_source), found["Cart.put"].test_source
    assert any("both: does something else on " in note and "can't write as a test" in note for note in result.notes), result.notes


def test_a_class_that_keeps_more_or_keeps_it_otherwise_does_what_it_did(make_repo):
    stack = ("class Stack:\n    def __init__(self) -> None:\n        self._held = []\n\n    def push(self, item: int) -> None:\n        self._held.append(item)\n\n"
             "    def pop(self) -> int:\n        return self._held.pop() if self._held else -1\n")
    cart = ("class Cart:\n    def __init__(self, owner: str) -> None:\n        self.owner = owner\n        self.items = []\n\n"
            "    def add(self, item: int) -> None:\n        self.items.append(item)\n\n    def total(self) -> int:\n        return sum(self.items)\n\n\n"
            "def carts(owners: list[str]) -> list[Cart]:\n    return [Cart(o) for o in owners]\n")
    noted = cart.replace("        self.items = []\n", '        self.items = []\n        self.note = ""\n        self._cache = {}\n').replace(
        "return sum(self.items)", "self._total = sum(self.items)\n        return self._total").replace("return [Cart(o) for o in owners]", "return list(map(Cart, owners))")
    by_place = stack.replace("self._held = []", "self._by_place = {}").replace("self._held.append(item)", "self._by_place[len(self._by_place)] = item").replace(
        "self._held.pop() if self._held", "self._by_place.pop(len(self._by_place) - 1) if self._by_place")
    goods = "from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str\n\n\ndef items(names: list[str]) -> list[Item]:\n    return [Item(n) for n in names]\n"
    more = goods.replace("    name: str\n", '    name: str\n    note: str = ""\n').replace("[Item(n) for n in names]", "[*map(Item, names)]")
    repo = make_repo({"stack.py": stack, "cart.py": cart, "goods.py": goods}, {"stack.py": by_place, "cart.py": noted, "goods.py": more})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    assert not result.findings and result.stats.functions == 8, report.text(result)  # the call that makes an Item, too
    assert not [note for note in result.notes if "left out a difference" in note or "can't write" in note], result.notes
