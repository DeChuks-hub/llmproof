"""Inputs whose values know one another, as a caller's do: the name looked up is a key of the table beside it, the prefix begins the text.

Found on 24 December 2026: of 14 breaks that show only on such an input, llmproof proved 9. Made up one by one, `name` was a key of
`prices` in 7 of 200 inputs, and all that a change did behind the lookup went unseen on the others.
"""

from __future__ import annotations

import random
import sys
from typing import Callable, Dict, List, Literal

import pytest

from llmproof import _harness as h
from llmproof import report
from llmproof.engine import Options, check


class User:
    def __init__(self, id: int, name: str):
        self.id, self.name = id, name


class Shop:
    def __init__(self, prices: Dict[str, int]):
        self.prices = prices

    def price_of(self, name: str) -> int:
        return self.prices[name]


def price_of(prices: Dict[str, int], name: str):
    return name in prices


def total(prices: Dict[str, int], names: List[str]):
    return sum(name in prices for name in names) > 1


def index(items: List[str], item: str):
    return item in items


def twice(items: List[str], item: str):
    return items.count(item) > 1


def inside(text: str, part: str):
    return bool(part) and part in text and part != text


def begins(text: str, prefix: str):
    return bool(prefix) and text.startswith(prefix) and text != prefix


def last(items: List[int], at: int):
    return len(items) > 0 and at == len(items) - 1


def score(users: Dict[str, Dict[str, int]], user: str, game: str):
    return game in users.get(user, {})


def cell(rows: List[List[int]], y: int, x: int):
    return 0 <= y < len(rows) and 0 <= x < len(rows[y])


def by_id(users: List[User], id: int):
    return any(user.id == id for user in users)


def in_both(a: Dict[str, int], b: Dict[str, int]):
    return len(set(a) & set(b)) > 0


def planned(function, count: int = 200) -> list:
    params, _ = h._params_of(function, skip_first=False)
    return h.plan(params, count, h.Gen(0, {}))


@pytest.mark.parametrize("related, before, least", [
    (price_of, 7, 25), (total, 7, 15), (index, 12, 30), (twice, 3, 10), (inside, 0, 12), (begins, 0, 5), (last, 5, 10), (score, 2, 10),
    (cell, 3, 12), (by_id, 16, 25), (in_both, 14, 25)], ids=lambda one: getattr(one, "__name__", ""))
def test_planned_inputs_hold_values_that_know_one_another(related, before, least):  # before: in 200 planned one value at a time
    rows = planned(related)
    assert len(rows) == 200 and planned(related) == rows  # the same ones each time
    assert sum(1 for row in rows if related(*map(h.build, row))) >= least > before + 4
    assert sum(1 for row in rows[:160] if related(*map(h.build, row))) < least


def test_a_value_of_the_object_is_given_to_its_method():
    target = h.resolve_target(sys.modules[__name__], "Shop.price_of")
    rows = h.plan(target.params, 200, h.Gen(0, {}))
    assert sum(1 for shop, name in (map(h.build, row) for row in rows) if name in shop.prices) >= 15


def test_values_of_no_like_sort_are_left_as_they_are():
    def paint(color: str, wide: bool, done: Callable, weight: float):
        """Nothing here can come from another argument."""

    params, _ = h._params_of(paint, skip_first=False)
    row = h.plan(params, 10, h.Gen(0, {}))[0]
    assert all(h.relate(row, params, random.Random(n)) is None for n in range(50))
    assert len(planned(paint)) == 200  # as many inputs as ever: random ones take their place


def test_a_value_taken_from_another_argument_is_one_its_type_allows():
    def rate(kind: Literal["basic", "premium"], names: List[str], other: str, *more: int):
        """kind is never one of the names, nor *more a text."""

    params, _ = h._params_of(rate, skip_first=False)
    rows = planned(rate)
    assert len(rows) == 200 and all(h._fits(recipe, param) for row in rows for recipe, param in zip(row, params))
    assert any(h.build(other) in h.build(names) for _, names, other, _ in rows)


def test_a_way_into_a_table_leads_to_what_it_holds():
    grid = {"d": [[{"v": "ada"}, {"l": [{"v": 3}, {"d": [[{"v": "chess"}, {"v": 7}]]}]}]]}
    ways = {tuple(str(h.build(step)) for step in h._way(grid, random.Random(n))) for n in range(20)}
    assert ways == {("ada", "0"), ("ada", "1", "chess")} and h._way({"v": 3}, random.Random(0)) == h._way({"d": []}, random.Random(0)) == []


OLD = '''from dataclasses import dataclass


@dataclass
class User:
    id: int
    name: str


def clean(text: str, prefix: str) -> str:
    return text[len(prefix):] if text.startswith(prefix) else text


def after(text: str, mark: str) -> str:
    return text.split(mark, 1)[1] if mark and mark in text else ""


def score(users: dict[str, dict[str, int]], user: str, game: str) -> int:
    games = users.get(user, {})
    if game not in games:
        return 0
    return min(games[game], 50)


def rename(users: list[User], id: int, name: str) -> list[str]:
    for user in users:
        if user.id == id:
            user.name = name
    return [user.name for user in users]


def due(prices: dict[str, int], names: list[str]) -> int:
    known = [name for name in names if name in prices]
    owed = sum(prices[name] for name in known)
    return owed - 5 if len(known) >= 3 else owed
'''
SWAPS = [("text[len(prefix):] if text.startswith(prefix) else text", "text.replace(prefix, '')"), ("text.split(mark, 1)", "text.rsplit(mark, 1)"),
         ("min(games[game], 50)", "min(games[game], 49)"), ("            user.name = name\n", "            user.name = name\n            break\n"),
         ("len(known) >= 3", "len(known) > 3")]


def test_a_break_behind_a_lookup_is_proven(make_repo):
    new = OLD
    for old, now in SWAPS:
        assert new.count(old) == 1
        new = new.replace(old, now)
    result = check(Options(path=str(make_repo({"shop.py": OLD}, {"shop.py": new})), python=sys.executable, mutants=False, jobs=1))
    shown = {f.function.partition(".")[2]: f.call for f in result.findings if f.kind == "changed"}
    assert sorted(shown) == ["after", "clean", "due", "rename", "score"], report.text(result)
    assert shown["clean"] == "clean('hello', 'lo')" and shown["score"] == "score({'hello': {'hello': 50}}, 'hello', 'hello')", report.text(result)
