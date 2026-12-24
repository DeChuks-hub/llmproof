"""Errors a function is meant to raise: a new function that raises one somebody wrote that it raises hasn't crashed.

Found on 24 December 2026 by trying 33 correct new functions whose tests, docstring or callers say what they raise: 31 were
reported as proven broken, `price_of({}, "x")` with `Raises: KeyError: if it isn't sold` in its docstring among them.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import meant, report
from llmproof.engine import Options, check

KEY = frozenset({"KeyError", "LookupError"})


@pytest.mark.parametrize("text", [
    "The price.\n\nRaises:\n    KeyError: If it isn't sold.",  # Google's style
    "The price.\n\nRaises:\n    ValueError: If the name is empty.\n    KeyError: If it isn't sold.",
    "The price.\n\nRaises: KeyError: if it isn't sold",
    "The price.\n\nRaises\n------\nKeyError\n    If it isn't sold.",  # NumPy's
    "The price.\n\n:raises KeyError: if it isn't sold",  # Sphinx's
    "The price.\n\n:raise KeyError: if it isn't sold",
    "The price.\n\n:raises ValueError: if it's empty\n:raises :exc:`KeyError`: if it isn't sold",
    "The price.\n\n@raise KeyError: if it isn't sold",  # Epytext's
    "The price.\n\n>>> price_of({}, 'x')\nTraceback (most recent call last):\n    ...\nKeyError: 'x'",  # a doctest
    "The price.\n\nExceptions:\n  - `KeyError`: not sold",
    "The price; raises KeyError if it isn't sold.",
    "The price. Raises a KeyError for a name that isn't sold.",
    "The price. If the name isn't known, a KeyError is raised.",
    "The price. An unknown name raises ValueError or KeyError.",
    "The price. Raises TypeError, ValueError, or KeyError.",
    "The price. For a name that isn't sold, this raises\nKeyError, as a dict does.",
    "The price. Unlike get(), throws a builtins.KeyError.",
    "Raises LookupError for a name that isn't sold.",  # one of the kinds a KeyError is
    "Lets the KeyError of an unknown name propagate.",
    "A KeyError propagates to the caller.",
    "The price. Fails with KeyError if it isn't sold.",
    "A KeyError is raised where there is no such name.",  # what is not there, and not that nothing is raised
    "If the name is not sold it raises a KeyError.",
    "Where there is no price this raises KeyError.",
    "An unknown name doesn't give 0 but raises KeyError.",
    "@throws {KeyError} if there isn't one",
])
def test_what_says_that_an_error_is_raised(text):
    assert meant.tells(text, KEY), text


@pytest.mark.parametrize("text", [
    "The price.",
    "The price; never raises KeyError.",
    "The price, or 0 instead of raising KeyError.",
    "The price, without a KeyError where it isn't sold.",
    "Doesn't raise KeyError: 0 for a name that isn't sold.",
    "It can't raise a KeyError.",
    "A KeyError is never raised.",
    "A KeyError is handled: 0 for a name that isn't sold.",
    "Catches KeyError and gives 0.",
    "The price. KeyErrors are a sign of an old catalogue.",
    "Raises:\n    MyKeyError: If it isn't sold.",
    "Raises:\n    ValueError: If the name is empty.",
    "Raises an error if it isn't sold.",
    "A KeyError isn't raised if there is a default.",
    "A KeyError will no longer be raised.",
    "No KeyError is raised for a name that isn't sold.",
    "Raises no KeyError.",
    "Raises neither KeyError nor ValueError.",
    "Raises neither ValueError nor KeyError.",
    "It won't ever raise a KeyError.",
    "It doesn't even fail with a KeyError.",
    "Keeps the lookup from raising KeyError.",
    "Prevents a KeyError from being raised.",
    "Gives 0 rather than raise a KeyError.",
    "Raises Exception if it isn't sold.",
    "",
])
def test_what_doesnt_say_that_an_error_is_raised(text):
    assert not meant.tells(text, KEY), text


def test_the_names_an_error_goes_by():
    assert meant.kinds("KeyError") >= {"KeyError", "LookupError", "Exception"} and "object" not in meant.kinds("KeyError")
    assert "ZeroDivisionError" in meant.kinds("DivisionByZero")  # decimal's
    assert meant.kinds("NotSoldError") == {"NotSoldError"}  # one of your own: only its name is known


SHOP = '''from dataclasses import dataclass
from typing import Literal, Optional


def label(name: str) -> str:
    return name.strip()


def half(numbers: list[int]) -> float:
    return numbers[0] / 2 if numbers else 0.0


def mode(kind: Literal["a", "b"]) -> int:
    return {"a": 1, "b": 2}[kind]


def flat(rows: list[list[int]]) -> int:
    return sum(row[0] for row in rows if row)


@dataclass
class Square:
    side: int


def area(shape: Square) -> int:
    return shape.side * shape.side


def same(n: int) -> int:
    return n


def size(name: Optional[str]) -> int:
    return len(name)


def ratio(a: int, b: int) -> float:
    return a / b


def first(items: list[int]) -> int:
    return items[0]


def last(items: list[int]) -> int:
    return items[-1]


def second(items: list[int]) -> int:
    return items[1]


def third(items: list[int]) -> int:
    return items[2]


def price_of(prices: dict[str, int], name: str) -> int:
    """The price of a thing.

    Raises:
        KeyError: If it isn't sold.
    """
    return prices[name]


def total(prices: dict[str, int], names: list[str]) -> int:
    return sum(price_of(prices, name) for name in names)


def count_of(counts: dict[str, int], name: str) -> int:
    # raises KeyError for a name nobody counted: the caller decides
    return counts[name]


def lookup(table: dict[str, int], name: str) -> int:
    return table[name]


def lookup_or_zero(table: dict[str, int], name: str) -> int:
    try:
        return lookup(table, name)
    except KeyError:
        return 0


class Shelf:
    def __init__(self, items: dict[str, int]):
        self._items = dict(items)

    def __getitem__(self, name: str) -> int:
        return self._items[name]

    def pop(self, name: str) -> int:
        return self._items.pop(name)
'''
TESTS = '''import unittest

import pytest

import shop
from shop import Square, area, first, flat, half, label, mode, ratio, same, size, third

NONE: list = []


def test_calls_that_are_wrong_on_purpose():
    assert label(" a ") == "a" and half([4]) == 2 and mode("a") == 1 and flat([[1], [2]]) == 3 and area(Square(2)) == 4
    with pytest.raises(AttributeError):
        label(None)
    with pytest.raises(TypeError):
        half(["x"])
    with pytest.raises(KeyError):
        mode("c")
    with pytest.raises(TypeError):
        flat([["x"]])
    with pytest.raises(TypeError):
        area(Square("x"))
    assert same(None) is None


def test_errors_on_values_the_types_allow():
    with pytest.raises(TypeError):
        size(None)
    with pytest.raises(ZeroDivisionError):
        ratio(1, 0)
    with pytest.raises((IndexError, TypeError)):
        first(NONE)


@pytest.mark.parametrize("items, error", [([], IndexError), ([1, 2], IndexError)])
def test_third(items, error):
    with pytest.raises(error):
        third(items)


class TestItems(unittest.TestCase):
    def test_last(self):
        with self.assertRaises(LookupError):
            shop.last([])

    def test_second(self):
        self.assertRaises(IndexError, shop.second, [1])
'''


def _check(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, **{"mutants": False, "examples": 40, "jobs": 1, **options}))


def _found(result) -> list:
    return sorted((f.kind, f.function.rsplit(".", 1)[-1], f.actual.partition(":")[0]) for f in result.findings)


@pytest.fixture
def shop(make_repo):
    def make(code: str, tests: str = "", name: str = "repo"):
        """A project to which the change adds these functions, and their tests."""
        new = {"shop.py": code, **({"test_shop.py": tests} if tests else {})}
        return make_repo({"shop.py": "VERSION = 1\n", "conftest.py": ""}, new, name=name)

    return make


def test_a_new_function_that_raises_what_its_docs_tests_or_callers_say_hasnt_crashed(shop):
    result = _check(shop(SHOP, TESTS))
    assert not result.stopped and _found(result) == [], report.text(result)
    said = next(n for n in result.notes if n.startswith("not counted as crashes, as your project says they are meant: "))
    assert "shop.size raises TypeError, as test_shop.py:27 expects; shop.ratio raises ZeroDivisionError, as test_shop.py:29" in said
    assert said.endswith("; and 6 more"), said


def test_who_says_that_a_function_raises_an_error(shop):
    repo = shop(SHOP, TESTS)
    said = meant.Meant(repo)

    def why(name: str, error: str = "KeyError", **more) -> str:
        return said.why("shop.py", name, error, **more)

    assert why("price_of") == "as its docstring says" and why("count_of") == "as a comment in it says"
    assert why("price_of", of="price_of") == "as price_of's docstring says"  # total calls it, and is where llmproof started
    assert why("lookup") == "which shop.py:83 catches" and why("lookup", "IndexError") == "" and why("lookup_or_zero") == ""
    assert why("Shelf.__getitem__") == why("Shelf.pop") == "as Python's own objects do there"
    assert why("Shelf.__getitem__", "TypeError") == "" and why("Shelf.__init__") == ""
    # What your tests expect: where the calls they make show which line raises it, only that one, on values the types allow
    here, there = ["shop.py", 39], ["shop.py", 40]
    calls = [("ZeroDivisionError", here, True)]
    assert why("ratio", "ZeroDivisionError", at=here, calls=calls) == "as test_shop.py:29 expects"
    assert why("ratio", "ZeroDivisionError", at=there, calls=calls) == ""
    assert why("size", "TypeError", at=here, calls=[("TypeError", here, True)]) == "as test_shop.py:27 expects"
    assert why("half", "TypeError", at=here, calls=[("TypeError", here, False)]) == ""  # half(["x"]) says nothing of half([1])
    # and where nothing shows it, any of the kind, if it is about a value
    said = meant.Meant(repo)
    assert why("ratio", "ZeroDivisionError") == "as test_shop.py:29 expects" and why("half", "TypeError") == ""
    assert why("last", "IndexError") == "as test_shop.py:43 expects" and why("second", "IndexError") == "as test_shop.py:47 expects"
    assert why("third", "IndexError") == "as test_shop.py:37 expects" and why("no_such_function") == ""
    assert said.why("no_such_file.py", "lookup", "ZeroDivisionError") == ""
    assert said.at([str(repo / "shop.py"), 62]) == ("shop.py", "price_of")
    assert said.at([str(repo / "shop.py"), 1]) is None and said.at(["<string>", 1]) is None and said.at(None) is None


BUGS = '''def share(prices: list[int], at: int) -> int:
    """The price at a place, shared by its number. Raises IndexError where there is none."""
    return prices[at] // at


def spread(items: list[int], others: list[int]) -> int:
    top = items[0]
    return top - others[0]


def average(numbers: list[int]) -> float:
    """The mean; never raises ZeroDivisionError."""
    return sum(numbers) / len(numbers)


def total(prices: list[int]) -> int:
    """The sum. Raises TypeError if a price isn't a number."""
    return sum(prices) + "0" if len(prices) > 2 else sum(prices)


def lookup(prices: dict[str, int], name: str) -> int:
    return prices[name]


def count(names: dict[str, int]) -> int:
    try:
        return names["a"]
    except KeyError:
        return 0


def first(items: list[int]) -> int:
    try:
        return items[0]
    finally:
        pass
'''
BUG_TESTS = '''import pytest

from shop import first, spread, total


def test_shop():
    assert spread([2], [1]) == 1 and total([1]) == 1
    with pytest.raises(IndexError):
        spread([], [1])
    with pytest.raises(TypeError):
        total(["x"])
    try:
        first([1])
    except IndexError:
        pytest.fail("it crashed")
'''


@pytest.mark.parametrize("more", [{}, {"test_calls": 0}], ids=["", "calls-not-recorded"])
def test_a_crash_nobody_wrote_of_is_still_proven(shop, more):
    # another error than the one its docstring names; another line than the one the tests expect it from; words that
    # deny it; a TypeError the docs promise for a wrong type, on a right one; a KeyError caught where nothing calls it
    result = _check(shop(BUGS, BUG_TESTS), **more)
    spread = [] if more else [("crash", "spread", "raised IndexError")]  # which line the tests meant isn't known then
    assert _found(result) == sorted([
        ("crash", "share", "raised ZeroDivisionError"), ("crash", "average", "raised ZeroDivisionError"),
        ("crash", "total", "raised TypeError"), ("crash", "lookup", "raised KeyError"),
        ("crash", "first", "raised IndexError"), *spread]), report.text(result)
    if spread:
        assert next(f.call for f in result.findings if f.function == "shop.spread").endswith("[])")


ASKS = '''def area(side: int) -> int:
    assert side >= 0, "a side is never negative"
    return side * side


def top(items: list[int]) -> int:
    count = len(items)
    assert count, "no items"
    return max(items)


def check_side(side: int) -> None:
    assert (
        side >= 0
    ), "a side is never negative"


def volume(side: int) -> int:
    check_side(side)
    return side ** 3


def positive(numbers: list[int]) -> int:
    total = 0
    for n in numbers:
        assert n >= 0 and all(m >= n for m in numbers[:1]), "sorted, none negative"
        total += n
    return total


def one(names: dict[str, int], name: str) -> int:
    if name not in names: raise KeyError(name)
    return names[name]
'''


RATE = '''def rate(total: int, parts: int, strict: bool, exact: bool) -> int:
    each = total // parts
    if strict and not exact:
        return each // (parts - 7)
    return each
'''


def test_a_crash_made_simpler_is_still_the_same_crash_and_not_the_one_the_tests_expect(shop):
    # rate(1, 0, True, False) is simpler than rate(1, 7, True, False), and divides by zero where the test says that it does
    tests = ("import pytest\n\nfrom shop import rate\n\n\ndef test_rate():\n    with pytest.raises(ZeroDivisionError):\n"
             "        rate(10, 0, True, True)\n")
    result = _check(shop(RATE, tests), examples=200)
    assert _found(result) == [("crash", "rate", "raised ZeroDivisionError")], report.text(result)
    assert result.findings[0].suspect["line"] == 4 and ", 7, " in result.findings[0].call, report.text(result)


def test_an_assertion_about_what_the_caller_gave_is_deliberate_and_one_about_the_functions_own_work_isnt(shop):
    result = _check(shop(ASKS))
    assert _found(result) == [], report.text(result)
    halves = ("def halves(n: int) -> tuple[int, int]:\n    low = n // 2\n    high = n // 2\n    assert low + high == n\n"
              "    return low, high\n\n\ndef named(names: dict[str, int], n: int) -> int:\n    found = names.get(str(n))\n"
              "    n = n * 2\n    assert n != 2\n    return 0 if found is None else found\n")
    result = _check(shop(halves, name="own"))
    assert _found(result) == [("crash", "halves", "raised AssertionError"), ("crash", "named", "raised AssertionError")], \
        report.text(result)


def test_an_error_the_docs_still_promise_and_the_change_swallows_is_no_crash_it_fixes(make_repo):
    old = 'def price_of(prices: dict[str, int], name: str):\n    """The price. Raises KeyError if it isn\'t sold."""\n    return prices[name]\n'
    repo = make_repo({"shop.py": old}, {"shop.py": old.replace("prices[name]", "prices.get(name)")})
    result = _check(repo)
    assert _found(result) == [("changed", "price_of", "returned None")] and not result.intended, report.text(result)


def test_a_documented_error_where_it_returned_is_a_change_the_task_may_ask_for_and_no_crash(make_repo):
    old = 'def price_of(prices: dict[str, int], name: str):\n    """The price."""\n    return prices.get(name)\n'
    new = 'def price_of(prices: dict[str, int], name: str):\n    """The price. Raises KeyError if it isn\'t sold."""\n    return prices[name]\n'
    result = _check(make_repo({"shop.py": old}, {"shop.py": new}), intent="price_of raises KeyError for a name that isn't sold")
    assert _found(result) == [] and result.intended, report.text(result)
    undocumented = new.replace(" Raises KeyError if it isn't sold.", "")
    repo = make_repo({"shop.py": old}, {"shop.py": undocumented}, name="undocumented")
    result = _check(repo, intent="speed up price_of")
    assert _found(result) == [("changed", "price_of", "raised KeyError")], report.text(result)
