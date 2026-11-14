"""Writing findings as readable pytest code, and comparing recorded behaviour."""

from __future__ import annotations

import ast

import pytest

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


def test_methods_build_their_object_first():
    meta = {"module": "shop.cart", "qualname": "Cart.add", "kind": "method",
            "params": [{"name": "self", "kind": "SELF", "default": None},
                       {"name": "qty", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    imp = render.Imports()
    setup, expr, _ = render.call(meta, [{"new": ["shop.cart", "Cart", {"owner": {"v": "ann"}}]}, {"v": 2}], imp)
    assert setup == ["obj = Cart(owner='ann')"] and expr == "obj.add(2)"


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
