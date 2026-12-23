"""C4: outcomes, the module that says whether two runs of your code did the same thing, and what each did in words.
Each test here stands for planted bugs that survived every other test (mutmut, run 50800189864)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from llmproof import outcomes

ACCIDENTAL = [("builtins", name) for name in ("IndexError", "KeyError", "ZeroDivisionError", "AttributeError",
                                              "TypeError", "UnboundLocalError", "NameError", "AssertionError",
                                              "StopIteration")] + [("decimal", "DivisionByZero")]
OK = {"k": "ok", "r": {"v": 1}}
A, B = {"f": 0.1 + 0.2}, {"f": 0.3}  # not equal as floats, and the same result


def _raised(error: tuple, where: Path, **more) -> dict:
    return {"k": "raise", "x": list(error), "msg": "", "at": [str(where / "shop.py"), 3], **more}


@pytest.mark.parametrize("error", ACCIDENTAL)
def test_each_accidental_error_from_the_projects_own_code_is_a_crash(error, tmp_path):
    assert outcomes.is_crash(_raised(error, tmp_path), tmp_path)
    assert outcomes.crashes_where_it_returned(OK, _raised(error, tmp_path), tmp_path)


def test_an_error_raised_on_purpose_of_another_kind_or_from_installed_code_is_no_crash(tmp_path):
    index = ("builtins", "IndexError")
    assert not outcomes.is_crash(_raised(index, tmp_path, deliberate=True), tmp_path)
    assert not outcomes.is_crash(_raised(("builtins", "ValueError"), tmp_path), tmp_path)
    assert not outcomes.is_crash(dict(_raised(index, tmp_path), at=None), tmp_path)
    assert not outcomes.is_crash(_raised(index, tmp_path / ".venv"), tmp_path)
    assert not outcomes.is_crash(OK, tmp_path) and not outcomes.is_crash(None, tmp_path)


def test_a_new_version_raising_on_purpose_where_the_old_one_raised_too_or_by_another_error_is_no_new_crash(tmp_path):
    # mutmut (run 50817364487): each of these could read as a crash where the old version returned
    index = ("builtins", "IndexError")
    assert not outcomes.crashes_where_it_returned(OK, _raised(index, tmp_path, deliberate=True), tmp_path)
    assert not outcomes.crashes_where_it_returned(_raised(index, tmp_path), _raised(index, tmp_path), tmp_path)
    assert not outcomes.crashes_where_it_returned(None, _raised(index, tmp_path), tmp_path)
    assert not outcomes.crashes_where_it_returned(OK, _raised(("builtins", "LookupError"), tmp_path), tmp_path)
    assert not outcomes.crashes_where_it_returned(OK, dict(_raised(index, tmp_path), at=None), tmp_path)
    assert not outcomes.crashes_where_it_returned(OK, OK, tmp_path)
    assert not outcomes.crashes_where_it_returned(OK, None, tmp_path)


def test_what_is_frozen_into_python_is_in_no_project_not_even_the_one_a_check_starts_in(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("<frozen os>", str(tmp_path / "<frozen os>")):
        assert not outcomes.in_project(name, tmp_path)
    assert outcomes.in_project("app.py", tmp_path)


@pytest.mark.parametrize("folder", [".venv", "venv", "env", "lib/site-packages", "node_modules/left-pad"])
def test_an_error_from_installed_code_inside_the_project_folder_is_not_the_projects(folder, tmp_path):
    raised = _raised(("builtins", "IndexError"), tmp_path / folder)
    assert not outcomes.is_crash(raised, tmp_path)
    assert not outcomes.crashes_where_it_returned(OK, raised, tmp_path)


@pytest.mark.parametrize("name", ["ValueError", "OverflowError", "RecursionError"])
def test_a_new_version_raising_where_the_old_one_returned_counts_errors_that_may_be_on_purpose_elsewhere(name, tmp_path):
    error = ("builtins", name)
    assert outcomes.crashes_where_it_returned(OK, _raised(error, tmp_path), tmp_path)
    assert not outcomes.is_crash(_raised(error, tmp_path), tmp_path)  # on its own, a ValueError can be the answer


def test_floats_are_the_same_within_a_billionth_or_a_trillionth_near_zero_and_nan_only_beside_nan():
    def f(x: float) -> dict:
        return {"f": x}

    assert outcomes.same_value(f(1.0), f(1.0 + 0.5e-9)) and not outcomes.same_value(f(1.0), f(1.0 + 1.5e-9))
    assert outcomes.same_value(f(0.0), f(0.5e-12)) and not outcomes.same_value(f(0.0), f(1.5e-12))
    assert outcomes.same_value(f(math.nan), f(math.nan))
    assert not outcomes.same_value(f(math.nan), f(1.0)) and not outcomes.same_value(f(1.0), f(math.nan))
    assert outcomes.same_value(f(math.inf), f(math.inf)) and not outcomes.same_value(f(math.inf), f(-math.inf))
    assert not outcomes.same_value(f(math.inf), f(1e308)) and not outcomes.same_value(f(math.nan), f(math.inf))


def test_an_int_and_a_float_are_the_same_value_only_where_python_finds_them_equal():
    assert outcomes.same_value({"v": 2}, {"f": 2.0}) and outcomes.same_value({"f": 2.0}, {"v": 2})
    assert not outcomes.same_value({"v": 2}, {"f": 3.0}) and not outcomes.same_value({"f": 3.0}, {"v": 2})
    assert not outcomes.same_value({"v": "2"}, {"f": 2.0})  # a string is no number


@pytest.mark.parametrize("kind", ["l", "t", "s", "fs", "it"])
def test_sequences_and_sets_compare_each_item_floats_with_a_tolerance_and_their_length_exactly(kind):
    assert outcomes.same_value({kind: [A]}, {kind: [B]})
    assert not outcomes.same_value({kind: [A]}, {kind: [A, A]})  # one more item, after the same first one


def test_a_dict_compares_each_key_and_value_and_its_length_exactly():
    key = {"v": "price"}
    assert outcomes.same_value({"d": [[key, A]]}, {"d": [[key, B]]})
    assert not outcomes.same_value({"d": [[key, {"v": 1}]]}, {"d": [[key, {"v": 2}]]})
    assert not outcomes.same_value({"d": [[key, A]]}, {"d": [[key, A], [{"v": "tax"}, A]]})


@pytest.mark.parametrize("make", [
    lambda value: {"dc": ["shop", "Price", {"amount": value}]},  # a dataclass
    lambda value: {"new": ["shop", "Price", {"amount": value}]},  # an object built from its fields
    lambda value: {"o": ["shop", "Price", {"d": [[{"v": "amount"}, value]]}]},  # an object and its attributes
    lambda value: {"nt": ["shop", "Price", [value]]},  # a named tuple
    lambda value: {"ng": ["float64", value]},  # a NumPy number
    lambda value: {"nd": ["float64", [1], {"l": [value]}]},  # a NumPy array
], ids=["dataclass", "new", "object", "namedtuple", "numpy-number", "numpy-array"])
def test_an_object_compares_what_it_holds_floats_with_a_tolerance(make):
    assert outcomes.same_value(make(A), make(B))
    assert not outcomes.same_value(make({"v": 1}), make({"v": 2}))


def test_a_mocks_calls_are_the_same_only_with_the_same_count_arguments_and_keywords():
    def calls(count: int, rate: dict) -> dict:
        return {"calls": [count, [[{"t": [{"v": 1}]}, {"d": [[{"v": "rate"}, rate]]}]]]}

    assert outcomes.same_value(calls(1, A), calls(1, B))
    assert not outcomes.same_value(calls(1, {"v": 1}), calls(1, {"v": 2}))
    assert not outcomes.same_value(calls(1, A), calls(2, A))


@pytest.mark.parametrize("other", [{"k": "skip", "why": "a GPU"}, {"k": "timeout"}, None], ids=["skip", "timeout", "none"])
def test_a_run_that_was_skipped_ran_out_of_time_or_never_ran_is_compared_with_nothing(other):
    assert outcomes.same_outcome(OK, other) is None and outcomes.same_outcome(other, OK) is None


def test_what_each_run_did_is_said_in_words_and_a_long_message_is_cut_at_ninety_characters():
    def text(value: dict) -> str:
        return repr(value["v"])

    assert outcomes.describe({"k": "ok", "r": {"v": 22.5}}, text) == "returned 22.5"
    assert outcomes.describe({"k": "raise", "x": ["builtins", "ValueError"], "msg": "rate must be positive"},
                             text) == "raised ValueError: rate must be positive"
    long = {"k": "raise", "x": ["decimal", "InvalidOperation"], "msg": "x" * 100}
    assert outcomes.describe(long, text) == "raised decimal.InvalidOperation: " + "x" * 87 + "..."
    assert outcomes.describe(dict(long, msg="y" * 90), text) == "raised decimal.InvalidOperation: " + "y" * 90
    assert outcomes.describe({"k": "raise", "x": ["builtins", "ValueError"]}, text) == "raised ValueError"
    assert outcomes.describe({"k": "raise", "x": ["builtins", "ValueError"], "msg": ""}, text) == "raised ValueError"
    assert outcomes.describe({"k": "timeout"}, text) == "did not finish within the time limit"
    assert outcomes.describe({"k": "skip", "why": "needs a GPU"}, text) == "needs a GPU"
    assert outcomes.describe(None, text) == "was not run"
