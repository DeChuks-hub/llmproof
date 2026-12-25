"""Writing findings as readable pytest code, and comparing recorded behaviour."""

from __future__ import annotations

import ast
import importlib
import io
import subprocess
import sys
from pathlib import Path

import pytest

from llmproof import _harness as h
from llmproof import outcomes as oc
from llmproof import render

META = {"module": "shop.pricing", "qualname": "total", "kind": "function",
        "params": [{"name": "price", "kind": "POSITIONAL_OR_KEYWORD", "default": None},
                   {"name": "tax", "kind": "POSITIONAL_OR_KEYWORD", "default": {"f": "0.2"}},
                   {"name": "currency", "kind": "KEYWORD_ONLY", "default": {"v": "USD"}}]}


def test_calls_leave_defaults_out_and_name_the_arguments_after_them():
    imp = render.Imports()
    assert render.call(META, [{"f": "9.5"}, {"f": "0.2"}, {"v": "EUR"}], imp)[1] == "total(9.5, currency='EUR')"
    assert render.call(META, [{"f": "9.5"}, {"f": "0.5"}, {"v": "USD"}], imp)[1] == "total(9.5, 0.5)"
    assert imp.lines() == ["from shop.pricing import total"]


STAR = {"module": "shop.pricing", "qualname": "total", "kind": "function",
        "params": [{"name": "first", "kind": "POSITIONAL_OR_KEYWORD", "default": None},
                   {"name": "tax", "kind": "POSITIONAL_OR_KEYWORD", "default": {"f": "0.2"}},
                   {"name": "amounts", "kind": "VAR_POSITIONAL", "default": {"t": []}},
                   {"name": "currency", "kind": "KEYWORD_ONLY", "default": {"v": "USD"}},
                   {"name": "options", "kind": "VAR_KEYWORD", "default": {"d": []}}]}
SPREAD = [{"v": 1}, {"f": "0.2"}, {"t": [{"v": 2}, {"v": 3}]}, {"v": "USD"},
          {"d": [[{"v": "rate"}, {"v": 5}], [{"v": "a-b"}, {"v": 1}], [{"v": "class"}, {"v": 2}]]}]


def test_values_in_args_and_kwargs_are_spread_into_the_call():
    imp = render.Imports()
    # what goes in *args goes by place, so tax is written even at its default; a name that is no identifier (or is
    # a keyword) can't be passed as name=value, so it goes in a dict
    assert render.call(STAR, SPREAD, imp)[1] == "total(1, 0.2, 2, 3, rate=5, **{'a-b': 1, 'class': 2})"
    assert render.call(STAR, [{"v": 1}, {"f": "0.2"}, {"t": []}, {"v": "EUR"}, {"d": []}], imp)[1] == \
        "total(1, currency='EUR')"  # nothing in them: nothing written, and defaults left out as before
    setup, expr, names = render.call(STAR, SPREAD, imp, as_vars=(2, 4))
    assert setup == ["amounts = (2, 3)", "options = {'rate': 5, 'a-b': 1, 'class': 2}"], setup
    assert expr == "total(1, 0.2, *amounts, **options)" and names == {2: "amounts", 4: "options"}
    empty = [{"v": 1}, {"f": "0.2"}, {"t": []}, {"v": "USD"}, {"d": []}]
    assert render.call(STAR, empty, imp, given={2: "once", 4: "more"})[1] == "total(1, 0.2, *once, **more)"
    assert render._spread("VAR_POSITIONAL", {"l": [{"v": 1}]}, imp) == ["*[1]"]  # not written as a tuple
    assert render._spread("VAR_KEYWORD", {"v": None}, imp) == ["**None"]
    assert render._spread("VAR_KEYWORD", {"d": [[{"t": [{"v": 1}]}, {"v": 2}]]}, imp) == ["**{(1,): 2}"]


def test_classes_functions_and_callbacks_are_written_by_name_and_as_lambdas():
    imp = render.Imports()
    assert render.value({"ref": ["shop.pricing", "Tax"]}, imp) == "Tax"
    assert render.value({"ref": ["builtins", "len"]}, imp) == "len"
    assert render.value({"lam": ["arg"]}, imp) == "lambda first, *args, **kwargs: first"
    assert render.value({"lam": ["ret", {"l": [{"v": 0}]}]}, imp) == "lambda *args, **kwargs: [0]"
    assert imp.lines() == ["from shop.pricing import Tax"]


def test_a_callback_that_records_its_calls_is_written_as_a_mock_and_checked_by_its_calls():
    imp = render.Imports()
    assert render.value({"mock": {"ret": {"v": 7}}}, imp) == "unittest.mock.Mock(return_value=7)"
    failing = {"mock": {"raise": ["builtins", "RuntimeError", "callback failed"]}}
    assert render.value(failing, imp) == "unittest.mock.Mock(side_effect=RuntimeError('callback failed'))"
    calls = {"calls": [2, [[{"t": [{"v": 1}]}, {"d": [[{"v": "key"}, {"v": "a"}]]}], [{"t": []}, {"d": []}]]]}
    assert render.assertion("load", {"k": "ok", "r": calls}, imp) == [
        "assert load.call_count == 2",
        "assert load.call_args_list == [unittest.mock.call(1, key='a'), unittest.mock.call()]"]
    assert render.assertion("load", {"k": "ok", "r": {"calls": [0, []]}}, imp) == ["assert load.call_count == 0"]
    some = {"calls": [60, [[{"t": [{"v": 0}]}, {"d": []}]]]}  # past 50 calls, only the first were kept one by one
    assert render.assertion("load", {"k": "ok", "r": some}, imp)[1] == \
        "assert load.call_args_list[:1] == [unittest.mock.call(0)]"
    odd = {"calls": [1, [[{"t": [{"o": ["m", "C", None]}]}, {"d": []}]]]}  # what it was given can't be written
    assert render.assertion("load", {"k": "ok", "r": odd}, imp) == ["assert load.call_count == 1"]
    assert render.assertion("load", {"k": "ok", "r": {"calls": [1, [[{"trunc": "tuple"}, {"d": []}]]]}}, imp) == \
        ["assert load.call_count == 1"]
    assert imp.lines() == ["import unittest.mock"]  # Python's own errors need no import
    # it raised, as before, yet called the callback a different number of times: both are checked
    meta = {"module": "shop.net", "qualname": "fetch", "kind": "function",
            "params": [{"name": "load", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    raised = {"k": "raise", "x": ["builtins", "RuntimeError"], "msg": "callback failed"}
    lines, call_text = render.body(meta, [failing], raised, render.Imports(), {"0": {"calls": [3, []]}})
    assert lines == ["load = unittest.mock.Mock(side_effect=RuntimeError('callback failed'))",
                     "with pytest.raises(RuntimeError):", "    fetch(load)", "assert load.call_count == 3"], lines
    assert call_text == "fetch(load)"


def test_numpy_arrays_and_numbers_are_written_as_numpy_makes_them_and_compared_with_its_own_tools():
    imp = render.Imports()
    grid = {"nd": ["int64", [2, 2], {"l": [{"l": [{"v": 1}, {"v": 2}]}, {"l": [{"v": 3}, {"v": 4}]}]}]}
    assert render.value(grid, imp) == "numpy.array([[1, 2], [3, 4]], dtype='int64')"
    empty = {"nd": ["float64", [0, 3], {"l": []}]}
    assert render.value(empty, imp) == "numpy.array([], dtype='float64').reshape((0, 3))"  # [] alone is (0,)
    assert render.value({"nd": ["int64", [], {"v": 5}]}, imp) == "numpy.array(5, dtype='int64')"
    assert render.value({"ng": ["int64", {"v": 3}]}, imp) == "numpy.int64(3)"
    assert render.value({"ng": ["bool", {"v": True}]}, imp) == "numpy.bool_(True)"  # numpy.bool is NumPy 2's alone
    assert imp.lines() == ["import numpy"]
    nan = {"nd": ["float64", [2], {"l": [{"f": "1.0"}, {"f": "nan"}]}]}
    assert render.assertion("scale(x)", {"k": "ok", "r": nan}, imp) == [
        "result = scale(x)", "assert result.dtype == numpy.dtype('float64')",
        "numpy.testing.assert_array_equal(result, numpy.array([1.0, float(\"nan\")], dtype='float64'))"]
    assert render.assertion("result", {"k": "ok", "r": grid}, imp)[0] == "assert result.dtype == numpy.dtype('int64')"
    # arrays in a tuple, a list or a dict: == can't compare them, numpy.testing.assert_equal can
    assert render.assertion("f()", {"k": "ok", "r": {"t": [grid, {"v": 2}]}}, imp) == [
        "numpy.testing.assert_equal(f(), (numpy.array([[1, 2], [3, 4]], dtype='int64'), 2))"]
    long = {"ndh": ["float64", [2000], "ab12"]}  # compared by a digest: too long to write out
    assert render.text(long) == "<float64 array of shape (2000,)>"
    with pytest.raises(render.NotRenderable):
        render.value(long, imp)
    assert render._nested_shape({"l": [{"l": []}, {"l": []}]}) == [2, 0] and render._nested_shape({"v": 1}) == []


def test_methods_build_their_object_first():
    meta = {"module": "shop.cart", "qualname": "Cart.add", "kind": "method",
            "params": [{"name": "self", "kind": "SELF", "default": None},
                       {"name": "qty", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    imp = render.Imports()
    setup, expr, _ = render.call(meta, [{"new": ["shop.cart", "Cart", {"owner": {"v": "ann"}}]}, {"v": 2}], imp)
    assert setup == ["obj = Cart(owner='ann')"] and expr == "obj.add(2)"


def test_a_call_as_a_report_says_it_has_the_object_in_it():
    # Until 25 December 2026 a finding on a method said "input obj.rate()": only its test said what obj was
    this, off = {"name": "self", "kind": "SELF", "default": None}, {"name": "off", "kind": "POSITIONAL_OR_KEYWORD", "default": {"v": 0}}
    meta = {"module": "shop", "qualname": "Price.rate", "kind": "method", "params": [this, off]}
    price = {"new": ["shop", "Price", {"amount": {"v": 3}}]}
    assert render.spoken(meta, [price, {"v": 2}]) == "Price(amount=3).rate(2)"
    assert render.spoken(meta, [price, {"v": 0}]) == "Price(amount=3).rate()"
    assert render.spoken(dict(meta, awaits="run"), [price, {"v": 2}]) == "await Price(amount=3).rate(2)"
    assert render.spoken(dict(meta, kind="property", params=[this]), [price]) == "Price(amount=3).rate"
    assert render.spoken({"module": "shop", "qualname": "total", "kind": "function", "params": [off]}, [{"v": 2}]) == "total(2)"


def test_values_are_written_as_plain_python():
    imp = render.Imports()
    assert render.value({"l": [{"f": "nan"}, {"t": [{"v": 1}]}, {"s": []}]}, imp) == '[float("nan"), (1,), set()]'
    assert render.value({"dec": "1.10"}, imp) == "Decimal('1.10')"
    assert render.value({"date": "2024-02-29"}, imp) == "date(2024, 2, 29)"
    assert render.value({"e": ["shop.models", "Tier", "GOLD"]}, imp) == "Tier.GOLD"
    assert imp.lines() == ["from datetime import date", "from decimal import Decimal", "from shop.models import Tier"]
    with pytest.raises(render.NotRenderable):
        render.value({"o": ["shop", "Cart", None]}, imp)


# The names in a recording come from the code under test: a class's __module__ and __qualname__, an enum member's
# name (Enum("Tier", {name: 1}) takes any text), a keyword's, a parameter's (through __signature__). Written into a
# test as they are, text that is still Python would run whenever the test does, hidden in what reads as a proof.
INJECTED = "x) or open('owned', 'w') or (x"


@pytest.mark.parametrize("recipe", [
    {"e": ["shop.models", "Tier", INJECTED]},
    {"e": ["shop.models", INJECTED, "GOLD"]},
    {"e": [INJECTED, "Tier", "GOLD"]},
    {"e": ["shop.models", "Tier", "GOLD.real"]},  # one name, not a path
    {"e": ["shop.models", "Tier", "class"]},  # a keyword is not a name either
    {"dc": ["shop.cart", "Cart", {INJECTED: {"v": 1}}]},
    {"new": ["shop.cart", "Cart", {INJECTED: {"v": 1}}]},
    {"newp": ["shop.cart", "Cart", [], {INJECTED: {"v": 1}}]},
    {"nt": ["shop.geo", INJECTED, [{"v": 1}]]},
    {"call": ["builtins", INJECTED]},
    {"f": "1.5 if open('owned', 'w') else 0"},
])
def test_a_recorded_name_or_number_that_is_not_one_is_never_written_into_a_test(recipe):
    with pytest.raises(render.NotRenderable):
        render.value(recipe, render.Imports())


def test_names_in_outcomes_and_signatures_that_are_not_names_are_never_written_into_a_test():
    imp = render.Imports()
    hostile = {"k": "raise", "x": ["shop", "Error\nopen('owned', 'w')"], "msg": "boom"}
    with pytest.raises(render.NotRenderable):
        render.assertion("f()", hostile, imp)
    with pytest.raises(render.NotRenderable):  # the exception's name goes into a comment: a line break would end it
        render.crash_lines(META, [{"f": "9.5"}, {"f": "0.2"}, {"v": "USD"}], hostile, imp)
    passed_by_name = dict(META, params=[*META["params"][:2], dict(META["params"][2], name=INJECTED)])
    with pytest.raises(render.NotRenderable):
        render.call(passed_by_name, [{"f": "9.5"}, {"f": "0.2"}, {"v": "EUR"}], imp)
    assert imp.lines() and not any("owned" in line for line in imp.lines())  # nothing hostile waits among the imports


def test_a_function_that_changes_its_first_argument_is_checked_through_a_variable_of_its_own():
    # Position 0 was kept for a method's object, `obj`, even in a plain function: its test asserted on an `obj` it
    # never made, failed on the old code too, and the change went unproven.
    meta = {"module": "shop.cart", "qualname": "fill", "kind": "function",
            "params": [{"name": "items", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    lines, expr = render.body(meta, [{"l": []}], {"k": "ok", "r": {"v": None}}, render.Imports(),
                              {"0": {"l": [{"v": 1}]}})
    assert lines == ["items = []", "result = fill(items)", "assert result is None", "assert items == [1]"]
    assert expr == "fill(items)"


def test_objects_compare_by_their_class_and_fields_as_pythons_eq_sees_them():
    # G4: the recorded forms no test compared. A field's order isn't behaviour; another class, field or value is.
    def dc(cls, **fields):
        return {"dc": ["shop", cls, {k: {"v": v} for k, v in fields.items()}]}

    assert oc.same_value(dc("Item", a=1, b=2), dc("Item", b=2, a=1))
    assert not oc.same_value(dc("Item", a=1), dc("Item", a=2)) and not oc.same_value(dc("Item", a=1), dc("Bag", a=1))
    assert not oc.same_value(dc("Item", a=1, b=2), dc("Item", a=1))
    assert oc.same_value(dc("Item", a=1), dc("Item", a=1, b=2))  # code that reads the first finds the same in the second
    attrs = {"d": [[{"v": "n"}, {"v": 1}]]}
    assert oc.same_value({"o": ["shop", "Cart", attrs]}, {"o": ["shop", "Cart", attrs]})
    assert oc.same_value({"o": ["shop", "Cart", None]}, {"o": ["shop", "Cart", None]})  # only the type known, on both
    assert not oc.same_value({"o": ["shop", "Cart", None]}, {"o": ["shop", "Cart", attrs]})
    assert not oc.same_value({"o": ["shop", "Cart", None]}, {"o": ["shop", "Bag", None]})
    point = [{"v": 1}, {"v": 2}]
    assert oc.same_value({"nt": ["geo", "Point", point]}, {"nt": ["geo", "Point", point]})
    assert not oc.same_value({"nt": ["geo", "Point", point]}, {"nt": ["geo", "Point", point[:1]]})
    assert oc.same_value({"trunc": 1}, {"trunc": 2})  # too big to record on both sides: never counted as a change


def test_each_outcome_is_said_in_plain_words_and_a_crash_with_no_place_is_not_blamed(tmp_path):
    assert oc.describe(None, str) == "was not run"
    assert oc.describe({"k": "timeout"}, str) == "did not finish within the time limit"
    assert oc.describe({"k": "skip", "why": "its argument could not be built"}, str) == "its argument could not be built"
    assert oc.describe({"k": "odd"}, str) == "could not be run"
    assert not oc.is_crash({"k": "raise", "x": ["builtins", "KeyError"]}, tmp_path)  # raised from nowhere it can show


def test_each_kind_of_outcome_gets_the_right_assertion():
    imp = render.Imports()
    assert render.assertion("f()", {"k": "ok", "r": {"v": None}}, imp) == ["assert f() is None"]
    assert render.assertion("f()", {"k": "ok", "r": {"f": "nan"}}, imp) == ["assert math.isnan(f())"]
    assert render.assertion("f()", {"k": "raise", "x": ["builtins", "ValueError"]}, imp) == \
        ["with pytest.raises(ValueError):", "    f()"]
    with pytest.raises(render.NotRenderable):  # NaN never equals itself, so this could never pass
        render.assertion("f()", {"k": "ok", "r": {"l": [{"f": "nan"}]}}, imp)


def test_generated_files_are_valid_python_whatever_the_text():
    imp = render.Imports()
    lines, _ = render.body(META, [{"v": 'quote """ and \\ backslash'}, {"f": "0.2"}, {"v": "USD"}],
                           {"k": "ok", "r": {"v": 1}}, imp)
    source = render.module_text(['doc with """ quotes and a trailing \\'], "test_total", lines, imp)
    ast.parse(source)


def test_values_compare_the_way_python_equality_does():
    assert oc.same_value({"v": 2}, {"f": "2.0"})
    assert oc.same_value({"f": "0.30000000000000004"}, {"f": "0.3"})
    assert oc.same_value({"f": "nan"}, {"f": "nan"})
    assert not oc.same_value({"f": "1.0"}, {"f": "1.1"})
    assert not oc.same_value({"v": "1"}, {"v": 1})


def test_inputs_the_reference_rejected_are_only_compared_when_their_types_were_declared():
    raised = {"k": "raise", "x": ["builtins", "TypeError"]}
    ok = {"k": "ok", "r": {"v": 1}}
    assert oc.same_outcome(raised, ok, declared=True) is False
    assert oc.same_outcome(raised, ok, declared=False) is None
    assert oc.same_outcome({"k": "timeout"}, ok) is None


def test_long_values_that_start_alike_are_shown_from_where_they_differ():
    # Found on a real repository: two lists of experts read the same for their first 80 characters.
    old, new = {"v": "x" * 200 + "old"}, {"v": "x" * 200 + "new"}
    before, now = render.contrast(old, new)
    assert before.startswith("...") and "old" in before and "new" in now and len(before) <= 86
    assert render.text(old) == render.text(new)  # what a report showed before
    assert render.contrast({"v": 1}, {"v": 2}) == ("1", "2")


# Every kind of value the harness records, asserted the way a proof asserts it

SAMPLES = r'''"""Values a recording can hold, and the classes behind some of them."""
import dataclasses
import datetime
import decimal
import enum
import fractions
import io
import os
import pathlib
from typing import NamedTuple


class Tier(enum.Enum):
    GOLD = 1


@dataclasses.dataclass
class Cart:
    owner: str
    items: list


class Point(NamedTuple):
    x: int
    y: int


class Account:
    def __init__(self, owner, limit=0):
        self.owner, self.limit = owner, limit

    def __eq__(self, other):
        return type(other) is Account and vars(self) == vars(other)

    @classmethod
    def empty(cls):
        return cls("nobody")


class Pair:
    __slots__ = ("left", "right")  # no __dict__: pickle makes it from its slots alone

    def __init__(self, left, right):
        self.left, self.right = left, right

    def __eq__(self, other):
        return type(other) is Pair and (self.left, self.right) == (other.left, other.right)


class Basket:
    def __init__(self, owner):
        self.owner, self.items = owner, []

    def add(self, item):
        self.items.append(item)
        return self

    def __eq__(self, other):
        return type(other) is Basket and vars(self) == vars(other)


class Sealed:
    def __init__(self, code):
        self.code = code

    def __getstate__(self):
        return {"c": self.code}

    def __setstate__(self, state):
        self.code = state["c"]

    def __eq__(self, other):
        return type(other) is Sealed and self.code == other.code


class Gauge:
    """Pickled as Python's own __reduce_ex__ pickles sympy's Float: __new__ is given its reading, and its unit is
    state of its own."""

    __slots__ = ("reading", "unit")

    def __new__(cls, reading, unit="m"):
        made = super().__new__(cls)
        made.reading, made.unit = reading, unit
        return made

    def __getnewargs__(self):
        return (self.reading,)

    def __getstate__(self):
        return {"unit": self.unit}

    def __setstate__(self, state):
        self.unit = state["unit"]

    def __eq__(self, other):
        return type(other) is Gauge and (self.reading, self.unit) == (other.reading, other.unit)


class Reading:
    """Pickled as older sympy's own __reduce_ex__ pickles a Float: a call of its class, then its state."""

    def __init__(self, digits, precision=15):
        self.digits, self.precision = digits, precision

    def __reduce_ex__(self, protocol):
        return type(self), (self.digits,), {"precision": self.precision}

    def __eq__(self, other):
        return isinstance(other, Reading) and vars(self) == vars(other)


TEXT = "quote ' and \" and \\ and" + chr(10) + "a new line"
RECORDED = [None, True, 3, 2.5, -0.0, float("inf"), float("nan"), bytes([0, 255]), TEXT, [1, (2,)], (1,), (), {1, 2},
            set(), frozenset({1}), frozenset(), {"a": [1], 2: None}, Tier.GOLD, Cart("ann", [1]), Point(1, 2),
            decimal.Decimal("1.10"), fractions.Fraction(1, 3), datetime.date(2024, 2, 29),
            datetime.datetime(2024, 3, 15, 10, 30), datetime.timedelta(minutes=1), pathlib.Path("data", "in.csv"),
            iter([1, 2]), slice(1, 2), Account("bob", limit=1)]
MADE = [Account("ann", limit=3), Account("nobody"), Pair(1, "x"), Basket("ann").add(2).add(3), Sealed("k-1"),
        Gauge(2.5, "km"), Reading("1.5", precision=53)]
CLOSED = io.StringIO("gone")
CLOSED.close()
RECORDED += [io.StringIO("kept"), io.BytesIO(bytes([1, 2])), CLOSED, open(os.devnull, "w")]  # streams, never read
'''


def test_every_kind_of_recorded_value_is_asserted_by_code_that_holds_against_it(tmp_path, monkeypatch):
    # The harness records a value, render writes the assertion a proof makes about it, and that assertion, run in
    # a process of its own, holds against the value itself: a proof checks exactly what it says it checks.
    (tmp_path / "render_samples.py").write_text(SAMPLES, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    imp, lines = render.Imports(), ["from render_samples import MADE, RECORDED", ""]
    try:
        samples = importlib.import_module("render_samples")
        for i, x in enumerate(samples.RECORDED):
            lines += render.assertion(f"RECORDED[{i}]", {"k": "ok", "r": h.canon(x)}, imp)
        kept = [h.capture_recipe(x) for x in samples.MADE[2:]]  # as a test's call left them, made again from their state
    finally:
        for x in getattr(sys.modules.pop("render_samples", None), "RECORDED", ()):
            if isinstance(x, io.IOBase):
                x.close()  # the null device among them: closed now, not whenever the garbage collector finds it
    made = [{"newp": ["render_samples", "Account", [{"v": "ann"}], {"limit": {"v": 3}}]},  # as your tests make one
            {"call": ["render_samples", "Account.empty"]}]  # a factory of yours that takes nothing
    assert [recipe and list(recipe) for recipe in kept] == [["obj"]] * 5, kept
    assert len(kept[3]["obj"]) == 4  # what Gauge's __new__ is given, then its state
    assert kept[4]["obj"][3:] == [[{"v": "1.5"}], "call"]  # a call of Reading, then its state
    made += kept
    lines += [f"assert MADE[{i}] == {render.value(recipe, imp)}" for i, recipe in enumerate(made)]
    source = render.module_text(["Every kind of value, asserted as a proof asserts it."], "test_values_hold", lines,
                                imp)
    assert source.count("\n    assert ") == len(samples.RECORDED) + len(made)
    (tmp_path / "test_values_hold.py").write_text(source, encoding="utf-8")
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_values_hold.py"],
                         cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout[-3000:] + source


def test_what_cannot_be_written_as_code_is_refused_and_still_shown_in_reports():
    imp = render.Imports()
    for recipe in ({"e": ["shop", "make.<locals>.Tier", "GOLD"]}, {"call": ["__main__", "make"]}):
        with pytest.raises(render.NotRenderable):  # no test could import them
            render.value(recipe, imp)
    with pytest.raises(render.NotRenderable):  # an object without readable attributes has nothing to compare
        render.assertion("f()", {"k": "ok", "r": {"o": ["shop", "Cart", None]}}, imp)
    with pytest.raises(render.NotRenderable):  # a call that never finished asserts nothing
        render.assertion("f()", {"k": "timeout"}, imp)
    with pytest.raises(render.NotRenderable):  # a stream of your own, recorded with neither a mode nor what it holds
        render.assertion("f()", {"k": "ok", "r": {"io": ["shop", "Pipe", "open"]}}, imp)
    assert render.text({"io": ["_io", "TextIOWrapper", "w"]}) == "<TextIOWrapper, w>"  # a file, never read
    assert render.text({"io": ["_io", "StringIO", {"v": "kept"}]}) == "StringIO('kept')"  # what it held
    with pytest.raises(render.NotRenderable):
        render.module_text(["A test that would not parse."], "test_broken", ["assert f(1 2)"], imp)
    assert render.text({"o": ["shop", "Cart", None]}) == "<Cart object>"
    assert render.text({"r": "slice(1, 2, None)"}) == "slice(1, 2, None)"
    assert render.text({"trunc": "str"}) == "<value>"


def test_a_class_is_built_by_calling_it_and_a_crash_proven_by_making_the_call():
    meta = {"module": "shop.cart", "qualname": "Cart.__init__", "kind": "init",
            "params": [{"name": "owner", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    imp = render.Imports()
    crash = {"k": "raise", "x": ["builtins", "ValueError"], "msg": "owner\n   must not be 'ann'"}
    lines, expr = render.crash_lines(meta, [{"v": "ann"}], crash, imp)
    assert lines == ["Cart('ann')  # raises ValueError: owner must not be 'ann'"] and expr == "Cart('ann')"
    assert imp.lines() == ["from shop.cart import Cart"]


def test_a_sequence_of_calls_builds_one_object_and_checks_the_last_call():
    self_param = {"name": "self", "kind": "SELF", "default": None}
    add = {"module": "shop.cart", "qualname": "Cart.add",
           "params": [self_param, {"name": "qty", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    total = {"module": "shop.cart", "qualname": "Cart.total", "params": [self_param]}
    lines, shown = render.sequence({"new": ["shop.cart", "Cart", {}]}, [(add, [{"v": 2}]), (total, [])],
                                   {"k": "ok", "r": {"v": 2}}, render.Imports())
    assert lines == ["obj = Cart()", "obj.add(2)", "assert obj.total() == 2"]
    assert shown == "obj = Cart(); obj.add(2); obj.total()"


@pytest.mark.parametrize("where, check", [
    ("result", "isinstance(result, int)"),
    ("items", "all(isinstance(item, int) for item in result)"),
    ("keys", "all(isinstance(key, int) for key in result)"),
    ("values", "all(isinstance(item, int) for item in result.values())"),
])
def test_a_result_is_checked_against_the_functions_own_return_annotation(where, check):
    meta = {"module": "shop.pricing", "qualname": "count", "kind": "function", "params": []}
    lines, expr = render.contract_lines(meta, [], {"expected": [["builtins", "int"]], "where": where}, "int",
                                        render.Imports())
    assert lines == ["result = count()", f"assert {check}, 'declared to return int'"] and expr == "count()"


def test_a_result_declared_as_one_of_several_classes_is_checked_against_all_of_them():
    meta = {"module": "shop.pricing", "qualname": "price", "kind": "function", "params": []}
    imp = render.Imports()
    lines, _ = render.contract_lines(meta, [], {"expected": [["builtins", "int"], ["decimal", "Decimal"]],
                                                "where": "result"}, "int | Decimal", imp)
    assert lines[1] == "assert isinstance(result, (int, Decimal)), 'declared to return int | Decimal'"
    assert imp.lines() == ["from decimal import Decimal", "from shop.pricing import price"]


def test_test_names_and_the_findings_conftest():
    assert render.name_for_test("Cart.add-item", "changed") == "test_cart_add_item_changed"
    text = render.conftest("..\\..", ["src", "src", "."])
    assert "ROOT = Path(__file__).resolve().parent / '../..'\n" in text and "for folder in reversed(['.', 'src']):" in text
    ast.parse(text)


def test_argument_variables_never_take_a_name_already_used_or_a_keyword():
    meta = {"module": "shop.cart", "qualname": "fill", "kind": "function",
            "params": [{"name": name, "kind": "POSITIONAL_ONLY", "default": None} for name in ("result", "class", "def")]}
    lines, expr = render.body(meta, [{"l": []}] * 3, {"k": "ok", "r": {"v": None}}, render.Imports(),
                              {"0": {"l": []}, "1": {"l": []}, "2": {"l": []}})
    assert lines == ["result2 = []", "arg = []", "arg2 = []", "result = fill(result2, arg, arg2)", "assert result is None",
                     "assert result2 == []", "assert arg == []", "assert arg2 == []"]
    assert expr == "fill(result2, arg, arg2)"


def _law_meta(qualname: str, kind: str, *names: str, module: str = "shop") -> dict:
    params = [{"name": "self", "kind": "SELF", "default": None}] if kind == "method" else []
    params += [{"name": n, "kind": "POSITIONAL_OR_KEYWORD", "default": None} for n in names]
    return {"module": module, "qualname": qualname, "kind": kind, "params": params}


def _made(cls: str, **fields) -> dict:
    return {"new": ["shop", cls, {k: {"v": v} for k, v in fields.items()}]}


def test_each_law_is_written_as_the_check_that_found_it_broken():
    def law(meta, row, name, info=None, check_args=None):
        imp = render.Imports()
        lines, text = render.law_lines(meta, row, name, info or {}, imp, check_args)
        render.module_text(["doc"], "test_it", lines, imp)  # every one is valid Python
        return lines, text

    squeeze = {"module": "shop", "qualname": "squeeze", "kind": "function",
               "params": [{"name": "text", "kind": "POSITIONAL_OR_KEYWORD", "default": None},
                          {"name": "sep", "kind": "POSITIONAL_OR_KEYWORD", "default": {"v": " "}}]}
    assert law(squeeze, [{"v": " a "}, {"v": " "}], "idem") == (
        ["once = squeeze(' a ')", "assert squeeze(once) == once"], "squeeze(' a ')")
    assert law(_law_meta("Path.tidy", "method", "deep"), [_made("Path", text="a"), {"v": 1}], "idem")[0] == [
        "obj = Path(text='a')", "once = obj.tidy(1)", "assert once.tidy(1) == once"]
    module = {"partner": "decode", "does": True, "on": "module", "at": 0}
    assert law(_law_meta("encode", "function", "text"), [{"v": "a b"}], "undo", module)[0] == [
        "assert decode(encode('a b')) == 'a b'"]
    assert law(_law_meta("decode", "function", "text"), [{"v": "a%20b"}], "undo",
               dict(module, partner="encode", does=False))[0] == [
        "decoded = decode('a%20b')", "assert decode(encode(decoded)) == decoded"]
    point = [_made("Point", x=1)]
    assert law(_law_meta("Point.to_dict", "method"), point, "undo",
               {"partner": "from_dict", "does": True, "on": "class", "at": 0})[0] == [
        "obj = Point(x=1)", "assert Point.from_dict(obj.to_dict()) == Point(x=1)"]
    assert law(_law_meta("Point.from_dict", "classmethod", "data"), [{"d": [[{"v": "x"}, {"v": 1}]]}], "undo",
               {"partner": "to_dict", "does": False, "on": "self", "at": 0})[0] == [
        "decoded = Point.from_dict({'x': 1})", "assert Point.from_dict(decoded.to_dict()) == decoded"]
    codec = [_made("Codec"), {"v": "a"}]
    on_object = {"partner": "decode", "does": True, "on": "object", "at": 1}
    assert law(_law_meta("Codec.encode", "method", "text"), codec, "undo", on_object)[0] == [
        "obj = Codec()", "assert Codec().decode(obj.encode('a')) == 'a'"]
    assert law(_law_meta("Codec.decode", "method", "text"), codec, "undo",
               dict(on_object, partner="encode", does=False))[0] == [
        "obj = Codec()", "decoded = obj.decode('a')", "assert obj.decode(Codec().encode(decoded)) == decoded"]
    assert law(_law_meta("Tag.__init__", "init", "name"), [{"v": "a"}], "alike") == (
        ["a = Tag('a')", "b = Tag('a')", "assert a == b", "assert hash(a) == hash(b)"], "Tag('a')")
    assert law(_law_meta("Tag.__hash__", "method"), [_made("Tag", name="a")], "alike")[0][:2] == [
        "a = Tag(name='a')", "b = Tag(name='a')"]
    assert law(_law_meta("Tag.__eq__", "method", "other"), [_made("Tag", name="a"), _made("Tag", name=" a")],
               "eqhash") == (["a = Tag(name='a')", "b = Tag(name=' a')", "assert not (a == b) or hash(a) == hash(b)"],
                             "Tag(name='a') == Tag(name=' a')")
    assert law(_law_meta("gap", "function", "a", "b"), [{"v": 1}, {"v": 3}], "comm")[0] == [
        "assert gap(1, 3) == gap(3, 1)"]
    items = {"l": [{"v": 2}, {"v": 1}]}
    assert law(_law_meta("middle", "function", "values"), [items], "pure", check_args={"0": items}) == (
        ["values = [2, 1]", "middle(values)", "assert values == [2, 1]"], "middle([2, 1])")
    assert law(_law_meta("Cart.add", "method", "items"), [_made("Cart"), items], "pure",
               check_args={"0": {"o": ["shop", "Cart", None]}, "1": items})[0] == [
        "obj = Cart()", "items = [2, 1]", "obj.add(items)", "assert items == [2, 1]"]  # what it does to itself is its own


def test_a_law_with_nothing_to_assert_is_refused():
    meta = _law_meta("Cart.add", "method", "items")
    with pytest.raises(render.NotRenderable):  # only its own object changed: not a law about what it is handed
        render.law_lines(meta, [_made("Cart"), {"v": 1}], "pure", {}, render.Imports(), {"0": _made("Cart")})
    with pytest.raises(render.NotRenderable):
        render.law_lines(meta, [_made("Cart"), {"v": 1}], "gravity", {}, render.Imports())


def test_a_property_is_read_not_called():
    meta = {"module": "shop", "qualname": "Order.total", "kind": "property",
            "params": [{"name": "self", "kind": "SELF", "default": None}]}
    imp = render.Imports()
    lines, text = render.body(meta, [_made("Order", price=2.5)], {"k": "ok", "r": {"f": "5.0"}}, imp)
    assert text == "obj.total" and lines[0] == "obj = Order(price=2.5)"
    assert any(line.startswith("assert obj.total == ") for line in lines), lines
    assert "from shop import Order" in "\n".join(imp.lines())


# What a reader sees, word for word: why a value is refused, each value's code, a report's short text, a test file


def _refusal(make) -> str:
    with pytest.raises(render.NotRenderable) as refused:
        make()
    return str(refused.value)


def _fn(*params) -> dict:
    return {"module": "shop", "qualname": "f", "kind": "function",
            "params": [{"name": name, "kind": kind, "default": default} for name, kind, default in params]}


ORDER = {"module": "shop", "qualname": "Order.total", "kind": "property",
         "params": [{"name": "self", "kind": "SELF", "default": None}]}
REFUSED = [
    (lambda imp: render.value({"e": ["shop", "Tier", "a b"]}, imp), "'a b' is not a Python name"),
    (lambda imp: render.value({"ng": ["float64.real", {"f": "1.0"}]}, imp), "'float64.real' is not a Python name"),
    (lambda imp: render.value({"new": ["shop", "Cart", {"os.system": {"v": 1}}]}, imp),
     "'os.system' is not a Python name"),  # one name, where a keyword goes: not a path
    (lambda imp: render.value({"newp": ["shop", "Cart", [], {"os.system": {"v": 1}}]}, imp),
     "'os.system' is not a Python name"),
    (lambda imp: render.call(_fn(("a", "POSITIONAL_OR_KEYWORD", None), ("os.system", "KEYWORD_ONLY", None)),
                             [{"v": 1}, {"v": 2}], imp), "'os.system' is not a Python name"),
    (lambda imp: render.law_lines(_fn(("text", "POSITIONAL_OR_KEYWORD", None)), [{"v": "a"}], "undo",
                                  {"partner": "os.system", "does": True, "on": "module", "at": 0}, imp),
     "'os.system' is not a Python name"),
    (lambda imp: render.value({"e": ["shop", "make.<locals>.Tier", "GOLD"]}, imp),
     "shop.make.<locals>.Tier cannot be imported by a test"),
    (lambda imp: render.value({"call": ["__main__", "make"]}, imp), "__main__.make cannot be imported by a test"),
    (lambda imp: render.value({"f": "1e"}, imp), "'1e' is not a number"),
    (lambda imp: render.value({"o": ["shop", "Cart", None]}, imp), "a recorded 'o' value cannot be written as code"),
    (lambda imp: render.value({"obj": ["shop", "Cart", {"d": []}, [], "new"]}, imp), "an object made by ['new']"),
    (lambda imp: render._mock_call([{"l": []}, {"d": []}], imp), "a call recorded in part"),
    (lambda imp: render.assertion("f()", {"k": "timeout"}, imp), "a timeout outcome cannot be asserted"),
    (lambda imp: render.assertion("f()", {"k": "ok", "r": {"l": [{"f": "nan"}]}}, imp),
     "NaN inside a container never equals itself"),
    (lambda imp: render.assertion("f()", {"k": "ok", "r": {"o": ["shop", "Cart", None]}}, imp),
     "an object without readable attributes"),
    (lambda imp: render.assertion("f()", {"k": "ok", "r": {"io": ["shop", "Pipe", "trunc"]}}, imp),
     "a stream recorded without its mode or what it holds"),  # cut short: neither a mode nor what it held
    (lambda imp: render.law_lines(ORDER, [_made("Order")], "pure", {}, imp, {"0": _made("Order")}),
     "the new version changes no argument it is handed"),  # what a property does to its own object is its own
    (lambda imp: render.law_lines(ORDER, [_made("Order")], "gravity", {}, imp), "no law named 'gravity'"),
]


@pytest.mark.parametrize("make, reason", REFUSED, ids=[reason for _, reason in REFUSED])
def test_each_value_llmproof_will_not_write_into_a_test_is_refused_with_its_reason(make, reason):
    assert _refusal(lambda: make(render.Imports())) == reason


def test_each_kind_of_value_is_written_as_the_code_that_makes_it():
    imp = render.Imports()
    written = {
        "type(None)": {"ref": ["builtins", "NoneType"]},  # a class with no name to import
        'float("-inf")': {"f": "-inf"},
        "iter([1, 2])": {"it": [{"v": 1}, {"v": 2}]},
        "frozenset({1, 2})": {"fs": [{"v": 1}, {"v": 2}]},
        "StringIO('kept')": {"io": ["io", "StringIO", {"v": "kept"}]},  # the module io names, as well as _io
        "BytesIO(b'\\x01\\x02')": {"io": ["_io", "BytesIO", {"b": "0102"}]},
        "numpy.array([[1, 2]], dtype='int64')": {"nd": ["int64", [1, 2], {"l": [{"l": [{"v": 1}, {"v": 2}]}]}]},
        "_restored(Cart, {})": {"obj": ["shop", "Cart", {"d": []}]},
        "_given_state(Float((0, '1', 0, 1)), {'_prec': 53})": {"obj": [
            "sympy", "Float", {"d": [[{"v": "_prec"}, {"v": 53}]]},
            [{"t": [{"v": 0}, {"v": "1"}, {"v": 0}, {"v": 1}]}], "call"]},
        # made with two values or more: each one in its place, a comma between them
        "_restored(Gauge, {}, 1, 'x')": {"obj": ["shop", "Gauge", {"d": []}, [{"v": 1}, {"v": "x"}]]},
        "_given_state(Reading('1.5', 2), {'precision': 53})": {"obj": [
            "shop", "Reading", {"d": [[{"v": "precision"}, {"v": 53}]]}, [{"v": "1.5"}, {"v": 2}], "call"]},
    }
    assert {code: render.value(recipe, imp) for code, recipe in written.items()} == {code: code for code in written}
    assert imp.lines() == ["import numpy", "from io import BytesIO, StringIO", "from shop import Cart, Gauge, Reading",
                           "from sympy import Float"]
    assert imp.helpers == {"_restored": render.RESTORED, "_given_state": render.GIVEN_STATE}  # each written once


def test_a_long_value_is_cut_to_the_limit_and_ends_in_dots():
    assert render.text({"v": "x" * 78}) == "'" + "x" * 78 + "'"  # 80 characters: shown whole
    assert render.text({"v": "x" * 79}) == "'" + "x" * 76 + "..."  # 81: cut to 80, the dots among them
    assert render.text({"v": "abcdef"}, limit=5) == "'a..."


def test_two_values_alike_for_long_are_shown_from_near_where_they_part():
    def shown(a: str, b: str) -> tuple[str, str]:
        return render.contrast({"v": a}, {"v": b})

    x26 = "x" * 26
    # 80 characters each: shown whole, though alike for 78 of them
    assert shown("x" * 77 + "a", "x" * 77 + "b") == ("'" + "x" * 77 + "a'", "'" + "x" * 77 + "b'")
    # one is longer than 80, and they are alike for 71: each is shown from 26 before they part, to its end
    assert shown("x" * 70 + "a", "x" * 70 + "b" + "y" * 30) == ("..." + x26 + "a'", "..." + x26 + "b" + "y" * 30 + "'")
    # alike for 60, 20 short of the limit: cut, and the 74 characters shown reach each one's end exactly
    assert shown("x" * 59 + "a" + "y" * 46, "x" * 59 + "b" + "y" * 46) == (
        "..." + x26 + "a" + "y" * 46 + "'", "..." + x26 + "b" + "y" * 46 + "'")
    # or stop short of it, which the dots say
    assert shown("x" * 59 + "a" + "y" * 100, "x" * 59 + "b" + "y" * 100) == (
        "..." + x26 + "a" + "y" * 47 + "...", "..." + x26 + "b" + "y" * 47 + "...")
    # alike for 59, or for 5: they part soon enough to be shown from the start, cut at the limit
    assert shown("x" * 58 + "a" + "y" * 40, "x" * 58 + "b" + "y" * 40) == (
        "'" + "x" * 58 + "a" + "y" * 17 + "...", "'" + "x" * 58 + "b" + "y" * 17 + "...")
    assert shown("abcd" + "1" * 100, "abcd" + "2" * 100) == ("'abcd" + "1" * 72 + "...", "'abcd" + "2" * 72 + "...")


def test_an_argument_left_at_its_default_is_seen_so_whatever_order_its_fields_were_recorded_in():
    def config(*order: str) -> dict:
        fields = {"mode": {"v": "fast"}, "retries": {"v": 3}}
        return {"new": ["shop", "Config", {name: fields[name] for name in order}]}

    for passed, default in ((config("retries", "mode"), config("mode", "retries")),
                            (config("mode", "retries"), config("retries", "mode"))):
        meta = _fn(("job", "POSITIONAL_OR_KEYWORD", None), ("config", "POSITIONAL_OR_KEYWORD", default))
        assert render.call(meta, [{"v": 1}, passed], render.Imports())[1] == "f(1)"


def test_arguments_go_by_place_until_one_is_left_at_its_default_and_by_name_after_it():
    one, two, five = {"v": 1}, {"v": 2}, {"v": 5}
    after = _fn(("a", "POSITIONAL_OR_KEYWORD", None), ("b", "POSITIONAL_OR_KEYWORD", two),
                ("c", "POSITIONAL_OR_KEYWORD", {"v": 3}))
    assert render.call(after, [one, two, five], render.Imports())[1] == "f(1, c=5)"
    only = _fn(("a", "POSITIONAL_ONLY", None), ("b", "POSITIONAL_ONLY", two), ("c", "POSITIONAL_OR_KEYWORD", {"v": 3}))
    assert render.call(only, [one, two, five], render.Imports())[1] == "f(1, 2, 5)"  # b can't be passed by name
    keyword = _fn(("a", "POSITIONAL_OR_KEYWORD", None), ("b", "KEYWORD_ONLY", None))
    assert render.call(keyword, [one, five], render.Imports())[1] == "f(1, b=5)"


def test_a_taken_name_gets_the_next_free_number():
    taken = {"x", "x2"}
    assert render._var("x", taken) == "x3" and taken == {"x", "x2", "x3"}


def test_argument_variables_never_take_a_name_a_proof_uses_for_something_else():
    # obj is a method's object; pytest, math and contextlib, modules a proof imports; once and decoded, what a law's check
    # works out; programs, what conftest.py hands it
    names = ("obj", "pytest", "math", "once", "decoded", "programs", "contextlib")
    meta = _fn(*[(name, "POSITIONAL_OR_KEYWORD", None) for name in names])
    _, expr = render.body(meta, [{"l": []}] * 7, {"k": "ok", "r": {"v": None}}, render.Imports(),
                          {str(i): {"l": []} for i in range(7)})
    assert expr == "f(obj2, pytest2, math2, once2, decoded2, programs2, contextlib2)"


def test_a_method_that_changes_its_object_and_an_argument_is_checked_through_obj_and_a_variable():
    meta = {"module": "shop.cart", "qualname": "Cart.add", "kind": "method",
            "params": [{"name": "self", "kind": "SELF", "default": None},
                       {"name": "items", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    lines, expr = render.body(meta, [_made("Cart"), {"l": [{"v": 2}]}], {"k": "ok", "r": {"v": None}},
                              render.Imports(), {"0": _made("Cart", n=1), "1": {"l": []}})
    assert lines == ["obj = Cart()", "items = [2]", "result = obj.add(items)", "assert result is None",
                     "assert obj == Cart(n=1)", "assert items == []"]
    assert expr == "obj.add(items)"


def test_a_law_that_swaps_two_arguments_keeps_the_rest_in_place():
    lines, _ = render.law_lines(_law_meta("gap", "function", "a", "b", "scale"), [{"v": 1}, {"v": 3}, {"v": 2}],
                                "comm", {}, render.Imports())
    assert lines == ["assert gap(1, 3, 2) == gap(3, 1, 2)"]


def test_a_crash_is_noted_by_its_error_and_the_start_of_its_message():
    meta = {"module": "shop.cart", "qualname": "Cart.__init__", "kind": "init",
            "params": [{"name": "owner", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    crash = {"k": "raise", "x": ["builtins", "ValueError"]}
    assert render.crash_lines(meta, [{"v": "ann"}], crash, render.Imports())[0] == ["Cart('ann')  # raises ValueError"]
    assert render.crash_lines(meta, [{"v": "ann"}], dict(crash, msg="x" * 75), render.Imports())[0] == [
        "Cart('ann')  # raises ValueError: " + "x" * 70]


def test_a_test_is_named_for_the_function_it_checks():
    assert render.name_for_test("Xml.parse", "changed") == "test_xml_parse_changed"


def test_the_findings_conftest_is_written_word_for_word():
    # Its first line is how llmproof knows a file of its own (replay), the files earlier versions wrote included.
    # Only plain dotted names are imported first: not a keyword, not text that is no name.
    text = render.conftest("..\\..", ["src", "."], preload=["shop.models", "os", "class.x", "a-b", "shop..x"])
    assert text == "\n".join([
        '"""Written by llmproof. Lets these tests import your project when you run them on their own, puts back the files of yours',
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
        "ROOT = Path(__file__).resolve().parent / '../..'",
        'os.environ.setdefault("MPLBACKEND", "Agg")  # a plot your code draws opens no window',
        "",
        "for folder in reversed(['.', 'src']):",
        "    path = str((ROOT / folder).resolve())",
        "    if path in sys.path:",
        "        sys.path.remove(path)",
        "    sys.path.insert(0, path)",
        "",
        "try:",
        "    import os  # noqa: F401",
        "except Exception:  # the check that imports it says why",
        "    pass",
        "",
        "try:",
        "    import shop.models  # noqa: F401",
        "except Exception:  # the check that imports it says why",
        "    pass",
        "", "",
    ]) + render._PUTS_BACK + "\n" + render._PROGRAMS  # what they do is tried in test_files.py and test_commands.py


ASKS = {"told": ["git push"], "upto": None, "sorted": False, "looked": ""}
ONE = {"k": "ok", "r": {"v": 1}}
SILENT = "with contextlib.suppress(Exception, SystemExit):  # "


@pytest.mark.parametrize("asks, line", [
    (ASKS, "assert programs == ['git push']"),
    (dict(ASKS, upto=1), "assert programs[:1] == ['git push']"),
    (dict(ASKS, sorted=True), "assert sorted(programs) == ['git push']"),
    (dict(ASKS, told=[], upto=1), "assert programs[:1] == []"),
    (dict(ASKS, told=[], looked="git log -1"), "assert programs == []  # besides those that only look: `git log -1`"),
    (dict(ASKS, told=[], looked="git log 'a\n'"), "assert programs == []"),
    ({"count": 2}, "assert len(programs) == 2"),
])
def test_a_proof_asserts_the_programs_a_call_asks_for(asks, line):
    meta = _fn(("n", "POSITIONAL_OR_KEYWORD", None))
    assert render.body(meta, [{"v": 3}], ONE, render.Imports(), {"ran": asks}) == (["assert f(3) == 1", line], "f(3)")
    method = dict(_fn(("self", "SELF", None), ("n", "POSITIONAL_OR_KEYWORD", None)), qualname="Cart.add")
    assert render.sequence(_made("Cart"), [(method, [{"v": 3}])] * 2, ONE, render.Imports(), asks)[0] == [
        "obj = Cart()", "obj.add(3)", "assert obj.add(3) == 1", line]


def test_a_proof_asserts_nothing_else_where_the_rest_came_of_an_answer_nobody_gave_or_cant_be_written():
    meta, told = _fn(("n", "POSITIONAL_OR_KEYWORD", None)), "assert programs == ['git push']"

    def body(expect: dict, **more) -> list:
        lines, _ = render.body(meta, [{"l": []}], expect, render.Imports(), {"ran": ASKS, **more})
        return lines

    silent = [SILENT + "what it does next depends on a program's answer, and none starts", "    f([])", told]
    assert body(dict(ONE, lacks=[["answer", "git"]])) == silent
    assert body({"k": "raise", "x": ["builtins", "IndexError"], "lacks": [["answer", "git"]]}) == silent
    assert body({"k": "ok", "r": {"o": ["shop", "Cart", None]}}) == ["f([])", told]
    assert body({"k": "raise", "x": ["__main__", "Late"]}) == [SILENT + "it raises", "    f([])", told]
    assert body({"k": "raise", "x": ["builtins", "IndexError"]}) == ["with pytest.raises(IndexError):", "    f([])", told]
    # and what it left in its arguments, which are variables then
    assert body(ONE, **{"0": {"l": [{"v": 2}]}}) == ["n = []", "result = f(n)", "assert result == 1", told, "assert n == [2]"]
    assert body({"k": "raise", "x": ["builtins", "IndexError"]}, **{"0": {"l": [{"v": 2}]}}) == [
        "n = []", "with pytest.raises(IndexError):", "    f(n)", told, "assert n == [2]"]
    # the laws a proof asserts say nothing of programs
    law, _ = render.law_lines(_law_meta("add", "function", "a"), [{"l": []}], "pure", {}, render.Imports(), {"ran": ASKS, "0": {"l": []}})
    assert law == ["a = []", "add(a)", "assert a == []"]


@pytest.mark.parametrize("ends, said", [
    (0, ""),
    (1, "PROGRAMS = 1  # each program its call asks for fails: conftest.py starts none\n\n\n"),
    (None, "PROGRAMS = None  # each program its call asks for is missing: conftest.py starts none\n\n\n"),
])
def test_a_test_that_asks_for_programs_takes_what_stands_in_for_them(ends, said):
    source = render.module_text(["doc"], "test_it", ["f()"], render.Imports(), programs=True, ends=ends)
    assert source == f'r"""doc\n"""\n\n{said}def test_it(programs):\n    f()\n' and render.asks(source)
    assert not render.asks(render.module_text(["doc"], "test_it", ["f()"], render.Imports()))
    imp = render.Imports()
    imp.name("app", "programs")
    with pytest.raises(render.NotRenderable, match=r"^something of yours is called programs, "):
        render.module_text(["doc"], "test_it", ["programs()"], imp, programs=True, ends=ends)


def test_what_stands_in_for_programs_goes_beside_the_tests_as_a_file_of_llmproofs():
    text = render.programs()
    assert text.startswith("# Written by llmproof. ") and text.partition("\n")[2] == \
        (Path(render.__file__).parent / "_programs.py").read_text(encoding="utf-8")


def test_a_test_file_is_its_doc_then_its_imports_then_its_helpers_then_the_test():
    imp = render.Imports()
    made = render.value({"obj": ["shop", "Cart", {"d": []}]}, imp)
    # a doc's own triple quotes would end it, and a last backslash would escape the quotes that do
    source = render.module_text(['Shows """this""",', "up to X\\"], "test_it", [f"assert {made}", "", "done = 1"],
                                imp, ["@pytest.mark.slow"])
    assert source == "\n".join([
        'r"""Shows ' + "'" * 3 + "this" + "'" * 3 + ",", "up to X", '"""', "",
        "from shop import Cart", "", "",
        render.RESTORED, "", "",
        "@pytest.mark.slow", "def test_it():", "    assert _restored(Cart, {})", "", "    done = 1"]) + "\n"
    with pytest.raises(render.NotRenderable, match=r"^the generated test would not parse: "):
        render.module_text(["doc"], "test_broken", ["assert f(1 2)"], render.Imports())


# ----------------------------------------------- special methods, as code calls them

def _special(name, *args, kind="POSITIONAL_OR_KEYWORD"):
    params = [{"name": "self", "kind": "SELF", "default": None}, *({"name": f"arg{i}", "kind": kind, "default": None} for i in range(len(args)))]
    return {"module": "shop", "qualname": f"Cart.{name}", "kind": "method", "params": params}, [_made("Cart", size=2), *args]


CART = "Cart(size=2)"


@pytest.mark.parametrize("name, args, line, text", [
    ("__len__", [], "assert len(obj) == 2", f"len({CART})"),
    ("__str__", [], "assert str(obj) == 2", f"str({CART})"),
    ("__neg__", [], "assert (-obj) == 2", f"-{CART}"),
    ("__getitem__", [{"v": "a"}], "assert obj['a'] == 2", f"{CART}['a']"),
    ("__contains__", [{"v": 3}], "assert (3 in obj) == 2", f"3 in {CART}"),
    ("__eq__", [_made("Cart")], "assert (obj == Cart()) == 2", f"{CART} == Cart()"),
    ("__lt__", [{"v": -1}], "assert (obj < -1) == 2", f"{CART} < -1"),
    ("__add__", [{"lam": ["ret", {"v": 1}]}], "assert (obj + (lambda *args, **kwargs: 1)) == 2", f"{CART} + (lambda *args, **kwargs: 1)"),
    ("__call__", [{"v": 3}], "assert obj(3) == 2", f"{CART}(3)"),
    ("__enter__", [], "assert obj.__enter__() == 2", f"{CART}.__enter__()"),  # `with` does more than that
    ("__len__", [{"v": 3}], "assert obj.__len__(3) == 2", f"{CART}.__len__(3)")])  # no len() takes it
def test_a_special_method_is_written_as_code_calls_it(name, args, line, text):
    meta, row = _special(name, *args)
    lines, _ = render.body(meta, row, {"k": "ok", "r": {"v": 2}}, render.Imports())
    assert (lines, render.spoken(meta, row)) == ([f"obj = {CART}", line], text)


def test_what_a_special_method_gives_is_told_as_code_uses_it():
    meta, row = _special("__iter__")
    lines, _ = render.body(meta, row, {"k": "ok", "r": {"it": [{"v": 1}, {"v": 2}]}}, render.Imports())
    assert lines == ["obj = Cart(size=2)", "assert list(obj) == [1, 2]"]
    meta, row = _special("__contains__", {"v": 3})
    lines, _ = render.body(meta, row, {"k": "ok", "r": {"v": True}}, render.Imports())
    assert lines == ["obj = Cart(size=2)", "assert (3 in obj) is True"]
    assert render.sequence(row[0], [(meta, [{"v": 3}]), (_special("__len__")[0], [])], {"k": "ok", "r": {"v": 1}}, render.Imports()) == (
        ["obj = Cart(size=2)", "(3 in obj)", "assert len(obj) == 1"], "obj = Cart(size=2); 3 in obj; len(obj)")
    meta, row = _special("__getitem__", {"v": 3}, kind="KEYWORD_ONLY")
    assert render.spoken(meta, row) == f"{CART}.__getitem__(arg0=3)"  # brackets can't name it
