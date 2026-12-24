"""Inputs taken from the project's tests, and the planted-bug result cache."""

from __future__ import annotations

import collections
import dataclasses
import enum
import pathlib
import sys
import typing

import pytest

from llmproof import _harness as h
from llmproof import gitdiff, seeds
from llmproof.engine import MutantCache, Options, check
from llmproof.mutate import Mutant
from llmproof.targets import find_targets

PRICES = "def total(prices: list[float], tax: float = 0.2) -> float:\n    return round(sum(prices) * (1 + tax), 2)\n"
TESTS = ("from prices import total\n\n\ndef test_total():\n    assert total([10.0, 5.0]) == 18.0\n"
         "    assert total([1.0], tax=0.0) == 1.0\n    assert total(make_list()) > 0\n")


def test_literal_calls_in_your_tests_become_inputs(make_repo):
    repo = make_repo({"prices.py": PRICES, "test_prices.py": TESTS},
                     {"prices.py": PRICES.replace("round(", "round(0.0 + ")})
    base = gitdiff.resolve_base(repo)
    targets, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    found = seeds.from_tests(repo, targets)["prices.py::total"]
    assert {"args": [{"l": [{"f": "10.0"}, {"f": "5.0"}]}], "kwargs": {}} in found
    assert {"args": [{"l": [{"f": "1.0"}]}], "kwargs": {"tax": {"f": "0.0"}}} in found
    assert len(found) == 2  # total(make_list()) is not a literal, so it is left out


def test_each_literal_value_becomes_its_recipe_and_anything_else_none():
    # G4: the literals no test's call had. A recipe is how the harness writes a value down.
    assert seeds.recipe(b"\x00\xff") == {"b": "00ff"}
    assert seeds.recipe({2, 1}) == {"s": [{"v": 1}, {"v": 2}]}  # a set, in a fixed order
    assert seeds.recipe((1, "a")) == {"t": [{"v": 1}, {"v": "a"}]}
    assert seeds.recipe({"k": [1.5]}) == {"d": [[{"v": "k"}, {"l": [{"f": "1.5"}]}]]}
    assert seeds.recipe("x" * 2001) is None  # too long to be worth writing down
    assert seeds.recipe([1, object()]) is None and seeds.recipe({"k": object()}) is None
    assert seeds.recipe(object()) is None


CART = ("class Cart:\n    def __init__(self, owner: str):\n        self.owner = owner\n        self.items = []\n\n"
        "    def add(self, price: float, qty: int = 1) -> None:\n        self.items.append(price * qty)\n")
CART_TESTS = ("from cart import Cart\n\n\ndef test_cart():\n    cart = Cart('ann')\n    cart.add(2.5, qty=3)\n"
              "    cart.add(*[1.0])\n    cart.add(**{'price': 1.0})\n")


def test_constructor_and_method_calls_become_inputs_and_tests_that_cant_be_read_are_skipped(make_repo):
    # G4: a class's constructor is called by the class's name, a method on an object; a call that spreads its
    # arguments (*, **) has no literal ones, and a test file that isn't Python, or isn't UTF-8, is passed over.
    changed = CART.replace("self.owner = owner", "self.owner = owner.strip()").replace("price * qty", "round(price * qty, 2)")
    repo = make_repo({"cart.py": CART, "test_cart.py": CART_TESTS, "test_broken.py": "def test_x(:\n    Cart('bob')\n"},
                     {"cart.py": changed})
    (repo / "test_latin1.py").write_bytes(b"# caf\xe9\nCart('eve')\n")
    base = gitdiff.resolve_base(repo)
    targets, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert seeds.from_tests(repo, targets) == {"cart.py::Cart.__init__": [{"args": [{"v": "ann"}], "kwargs": {}}],
                                               "cart.py::Cart.add": [{"args": [{"f": "2.5"}], "kwargs": {"qty": {"v": 3}}}]}


def test_a_seed_that_does_not_fit_the_type_hints_is_dropped():
    def area(width: int, label: str = "") -> int:
        return width * width

    params, _ = h._params_of(area, skip_first=False)
    typical = [{"v": 3}, {"v": ""}]
    rows = h._seed_rows(params, [{"args": [{"v": 4}], "kwargs": {}},
                                 {"args": [{"v": "four"}], "kwargs": {}},
                                 {"args": [{"v": 2}], "kwargs": {"label": {"v": 7}}}], typical)
    assert rows == [[{"v": 4}, {"v": ""}]]  # a str width, or an int label, would fake a crash


def test_cached_results_are_reused_only_while_nothing_they_depend_on_changes(tmp_path):
    m = Mutant("m1", "a.py", "a", "f", 2, "boundary", "x > 1", "x >= 1", "def f(x):\n    return x >= 1\n")
    cache = MutantCache(tmp_path / "mutants.json", state="one")
    cache.put(m, ["test_a.py::test_f"], "killed")
    cache.save()
    assert MutantCache(tmp_path / "mutants.json", state="one").get(m, ["test_a.py::test_f"]) == "killed"
    assert MutantCache(tmp_path / "mutants.json", state="two").get(m, ["test_a.py::test_f"]) is None
    assert MutantCache(tmp_path / "mutants.json", state="one").get(m, ["test_a.py::test_other"]) is None


def test_a_second_run_reuses_planted_bug_results(make_repo):
    repo = make_repo({"prices.py": PRICES, "test_prices.py": TESTS.replace("    assert total(make_list()) > 0\n", "")},
                     {"prices.py": PRICES.replace("1 + tax", "1.0 + tax")})
    options = Options(path=str(repo), python=sys.executable, examples=40, jobs=1, fresh=True)  # a real second run
    first = check(options)
    second = check(options)
    assert first.stats.mutants > 0 and first.stats.cached == 0
    assert second.stats.cached == second.stats.mutants  # every planted-bug run was skipped
    assert [(f.kind, f.call) for f in second.findings] == [(f.kind, f.call) for f in first.findings]


def test_arguments_past_the_named_ones_go_to_args_and_kwargs_where_the_function_has_them():
    # From SWE-bench (sympy-22714): Point.__new__(cls, *args, **kwargs) was only ever called as Point(), as llmproof
    # left *args and **kwargs empty and dropped each call in the tests that passed something there.
    def total(first: int, *amounts, **options):
        return first + sum(amounts) * options.get("rate", 1)

    params, _ = h._params_of(total, skip_first=False)
    assert [(p.name, p.kind, p.default, p.seed_only, p.declared) for p in params] == [
        ("first", "POSITIONAL_OR_KEYWORD", None, False, True),
        ("amounts", "VAR_POSITIONAL", {"t": []}, True, True),
        ("options", "VAR_KEYWORD", {"d": []}, True, True)]
    typical = [{"v": 3}, {"t": []}, {"d": []}]
    rows = h._seed_rows(params, [{"args": [{"v": 1}, {"v": 2}, {"v": 3}], "kwargs": {"rate": {"v": 5}}},
                                 {"args": [], "kwargs": {"first": {"v": 4}}},
                                 {"args": [{"v": 1}], "kwargs": {"first": {"v": 2}}}], typical)  # first, given twice
    assert rows == [[{"v": 1}, {"t": [{"v": 2}, {"v": 3}]}, {"d": [[{"v": "rate"}, {"v": 5}]]}],
                    [{"v": 4}, {"t": []}, {"d": []}]]
    call, args, kwargs = h.Target("function", total, params, None).bind([h.build(r) for r in rows[0]])
    assert (args, kwargs, call(*args, **kwargs)) == ([1, 2, 3], {"rate": 5}, 26)
    # what no test passes there stays empty: no guesses go where nothing says what the function takes
    planned = h.plan(params, 30, h.Gen(1))
    assert len(planned) > 10 and all(row[1] == {"t": []} and row[2] == {"d": []} for row in planned)
    # a function without them has no place for more: those calls are passed over, as before
    def area(width: int, label: str = "") -> int:
        return width * width

    more = h._params_of(area, skip_first=False)[0]
    assert h._seed_rows(more, [{"args": [{"v": 1}, {"v": "x"}, {"v": 9}], "kwargs": {}},
                               {"args": [{"v": 1}], "kwargs": {"color": {"v": "red"}}}], [{"v": 3}, {"v": ""}]) == []


def test_a_type_on_args_says_what_each_value_is():
    def scale(*values: int, **names: str) -> int:
        return sum(values)

    params, _ = h._params_of(scale, skip_first=False)
    assert [(p.spec, p.seed_only) for p in params] == [(("tuplevar", ("int",)), False),
                                                       (("dict", ("str",), ("str",)), False)]
    planned = h.plan(params, 40, h.Gen(3))
    filled = [h.build(row[0]) for row in planned if row[0] != {"t": []}]
    assert filled and all(isinstance(v, int) for values in filled for v in values)
    # a seed that breaks the type is dropped; so is a value no call could spread (a replayed row, say)
    assert h._seed_rows(params, [{"args": [{"v": "a"}], "kwargs": {}}], [{"t": []}, {"d": []}]) == []
    assert not h._fits({"v": 5}, params[0]) and not h._fits({"d": [[{"v": 1}, {"v": "x"}]]}, params[1])
    assert not h._fits({"new": ["no.such.module", "X", {}]}, params[0])
    assert h._fits({"t": [{"v": 2}]}, params[0]) and h._fits({"d": [[{"v": "k"}, {"v": "x"}]]}, params[1])
    # and a call with something that can't be spread where *args goes is no call of the function's own
    out = h.call_once(h.Target("function", scale, params, None), [{"v": 5}, {"d": []}], h.Watchdog(lambda: None), 2.0)
    assert out["k"] == "skip" and "doesn't fit" in out["why"]


@dataclasses.dataclass
class Square:
    side: int
    label: str = ""


class Point(typing.NamedTuple):
    x: int
    y: int


class Item(typing.TypedDict):
    price: int


class Color(enum.Enum):
    RED = "red"


Id = typing.NewType("Id", int)
Number = typing.TypeVar("Number", int, float)
Sized = typing.TypeVar("Sized", bound=str)
L, O = typing.List, typing.Optional  # noqa: E741


@pytest.mark.parametrize("hint, allowed, refused", [
    (int, [1, True], ["x", None, 1.5]), (float, [1, 1.5], ["x"]), (O[int], [None, 1], ["x"]),
    (typing.Literal["a", 1], ["a", 1], ["c", True, 2]), (O[typing.Literal["a"]], ["a", None], ["b"]),
    (L[int], [[], [1]], [["x"], [1, None], (1,)]), (L[L[int]], [[[1], []]], [[["x"]], [1]]),
    (typing.Sequence[str], [["a"], "ab", ("a",)], [[1], 5]), (typing.Sequence[int], [[1], b"ab"], ["ab"]),
    (typing.Tuple[int, str], [(1, "a")], [(1,), (1, 2), (1, "a", "b"), [1, "a"]]),
    (typing.Tuple[int, ...], [(), (1, 2)], [(1, "x")]), (typing.Tuple[()], [()], [(1,)]),
    (typing.Dict[str, L[int]], [{}, {"a": [1]}], [{1: [1]}, {"a": ["x"]}, {"a": 1}]),
    (typing.Mapping[str, int], [collections.OrderedDict(a=1)], [{"a": "x"}]), (typing.Set[int], [{1}], [{"x"}, [1]]),
    (Square, [Square(1), Square(1, "a")], [Square("x"), 1]), (L[Square], [[Square(1)]], [[Square(None)]]),
    (Point, [Point(1, 2)], [Point(1, "x"), (1, 2)]), (Item, [{"price": 1}], [{}, {"price": "x"}, 1]),
    (Color, [Color.RED], ["red"]), (Id, [1], ["x"]), (Number, [1, 1.5], ["x"]), (Sized, ["a"], [1]),
    (typing.Type[Exception], [KeyError], [int]), (pathlib.Path, [pathlib.Path("a")], ["a"]),
    # and where llmproof can't tell, it lets it be
    (typing.Any, [None, 1], []), (object, [1], []), (typing.Iterator[int], [iter(["x"])], []), ("Later", [1], []),
])
def test_whether_a_type_allows_a_value_is_told_all_the_way_down(hint, allowed, refused):
    # Found on 24 December 2026: only a value's outermost items were looked at, so flat([["x"]]), which a test calls to see
    # it fail, was a valid input for list[list[int]], and "crashed"
    assert [v for v in allowed if not h._allows(hint, v)] == [] and [v for v in refused if h._allows(hint, v)] == []


def test_a_default_is_allowed_whatever_the_hint_says_and_a_huge_or_unruly_value_ends():
    def label(name: str = None, *rest: int) -> str:  # type: ignore[assignment]
        return name or ""

    params, _ = h._params_of(label, skip_first=False)
    assert h._fits({"v": None}, params[0]) and h._fits({"v": "a"}, params[0]) and not h._fits({"v": 1}, params[0])
    assert h._fits({"t": [{"v": 1}]}, params[1]) and not h._fits({"t": [{"v": "a"}]}, params[1])
    assert h._allows(L[int], [1] * 100_000) and h._allows(L[int], [1] * 100_000 + ["x"])  # it stops looking
    loop: list = []
    loop.append(loop)
    assert h._allows(list, loop)

    class Odd:
        def __eq__(self, other):
            raise RuntimeError("no")

        __hash__ = None  # type: ignore[assignment]

    assert h._allows(typing.Literal["a"], Odd()) is False and h._allows(O[Odd], Odd())


def test_after_a_parameter_left_at_its_default_the_rest_are_passed_by_name():
    # A parameter llmproof can't make values for is left at its default; the ones after it were passed by place,
    # and so into its place: f(1, 5) gave view, not c, the 5. Values in *args would take it too. (Not a default of
    # None: before Python 3.11 that made the hint Optional, and None a value llmproof can make.)
    empty = memoryview(b"")

    def later(a: int, view: memoryview = empty, c: int = 0, *rest):
        return a, view, c, rest

    params, _ = h._params_of(later, skip_first=False)
    assert [(p.name, p.kind) for p in params] == [("a", "POSITIONAL_OR_KEYWORD"), ("c", "KEYWORD_ONLY")]
    call, args, kwargs = h.Target("function", later, params, None).bind([1, 5])
    assert call(*args, **kwargs) == (1, empty, 5, ())

    def placed(a: int, view: memoryview = empty, c: int = 0, /):
        return a, view, c

    assert [p.name for p in h._params_of(placed, skip_first=False)[0]] == ["a"]  # c can't be named: left as it is


def test_inputs_planned_for_the_new_parameters_reach_the_old_ones_by_name():
    # The old version is handed the new version's inputs: a parameter added before **kwargs put its values in the
    # place of **kwargs. Each value now goes to the parameter of its name; one only the old version has takes its
    # default, and what a call left in its arguments is recorded where the new version's would be.
    def old(a: int, verbose: bool = False, **options):
        return a

    params, _ = h._params_of(old, skip_first=False)
    rows = [[{"v": 1}, {"v": 2}, {"d": []}], "not a row"]  # planned for new(a, b=0, **options)
    laid, back = h.fit_rows(rows, ["a", "b", "options"], params)
    assert laid == [[{"v": 1}, {"v": False}, {"d": []}], "not a row"] and back == {0: 0, 2: 2}
    outcome = {"k": "ok", "m": {"0": "x", "1": "y"}}
    h._relabel(outcome, {0: 0, 1: 2})
    assert outcome["m"] == {"0": "x", "2": "y"}
    h._relabel(outcome, {})
    assert "m" not in outcome
    h._relabel(outcome, {})  # nothing recorded: nothing to move
    assert h.fit_rows(rows, ["a", "verbose", "options"], params) == (rows, None)
    assert h.fit_rows(rows, None, params) == (rows, None)

    def needs(a: int, more: int):
        return a + more

    assert h.fit_rows(rows, ["a", "b", "options"], h._params_of(needs, skip_first=False)[0]) == (rows, None)


POINT = ("class Point(tuple):\n    def __new__(cls, *coords, **options):\n"
         "        return super().__new__(cls, coords)\n")


def test_calls_of_a_class_become_inputs_for_its_new_method(make_repo):
    # sympy's Point is made by __new__, called as Point(1, 2): the tests' calls were matched only to __init__
    repo = make_repo({"point.py": POINT, "test_point.py": "from point import Point\n\n\ndef test_point():\n"
                                                         "    assert Point(1, 2) == (1, 2)\n"},
                     {"point.py": POINT.replace("(cls, coords)", "(cls, tuple(c for c in coords if c))")})
    base = gitdiff.resolve_base(repo)
    targets, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert seeds.from_tests(repo, targets) == {"point.py::Point.__new__": [{"args": [{"v": 1}, {"v": 2}], "kwargs": {}}]}
