"""What one call leaves for the next.

Found on 25 December 2026: a list as a default, a cache that knows half its key, a set moved out of the function that empties it. Each call
alone does what it did, so llmproof said "held", or left the function out as one that "gives different results for the same input". Both
versions make the same calls in the same order now, each time in a process of their own, and the proof makes the call before, too.
"""

from __future__ import annotations

import importlib
import random
import sys

import pytest

from llmproof import _harness as h
from llmproof import engine, render, report
from llmproof.engine import Options, check


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load a module of this code."""
    def loaded(code: str):
        (tmp_path / "between_shop.py").write_text(code, encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        return importlib.import_module("between_shop")
    yield loaded
    sys.modules.pop("between_shop", None)


# --------------------------------------------------------- what the harness records

SHARED = """def added(item, items=[], more=None, prefix="x"):
    items.append(item)
    return list(items)
"""


def _calls(shop, qualname: str, *rows) -> list[dict]:
    target = h.resolve_target(shop, qualname)
    return [h.call_once(target, list(row), h.Watchdog(lambda: None), 5.0) for row in rows]


def test_a_default_that_a_call_changes_is_the_one_the_next_call_finds(load):
    """As when a caller leaves it out. It was handed a new list each time, on which nothing showed."""
    one, empty, none, text = {"v": 1}, {"l": []}, {"v": None}, {"v": "x"}
    first, second = _calls(load(SHARED), "added", [one, empty, none, text], [one, empty, none, text])
    assert (first["r"], second["r"]) == ({"l": [one]}, {"l": [one, one]})
    assert "m" not in first and "m" not in second  # no argument of the caller's


def test_a_list_that_the_caller_hands_over_is_the_callers(load):
    one, other = {"v": 1}, {"l": [{"v": 7}]}
    for outcome in _calls(load(SHARED), "added", [one, other, {"v": None}, {"v": "x"}], [one, other, {"v": None}, {"v": "x"}]):
        assert outcome["r"] == {"l": [{"v": 7}, one]} and outcome["m"] == {"1": {"l": [{"v": 7}, one]}}


KEEPS = '''import random

known, limit, dice = {}, 3, random.Random(3)


def cached(code):
    known.setdefault(code, len(code))
    return known[code] + limit


def counting():
    total = [0]

    def count():
        total[0] += 1
        return total[0]
    return count


counted = counting()


def drawn():
    return random.random()


def rolled():
    return dice.random()


class Cart:
    items = []
    names = ("a", "b")

    def add(self, item):
        self.items.append(item)
        return len(self.items) + len(self.names)
'''


@pytest.mark.parametrize("qualname, row, keeps", [
    ("cached", [{"v": "eur"}], ["known"]), ("counted", [], ["total"]), ("drawn", [], [h.DICE]), ("rolled", [], [h.DICE]),
    ("Cart.add", [{"new": ["between_shop", "Cart", {}]}, {"v": 1}], ["Cart.items"]),
])
def test_what_a_call_changes_for_the_next_is_named(load, qualname, row, keeps):
    shop = load(KEEPS)
    target = h.resolve_target(shop, qualname)
    before = h._keeps(shop, qualname, target)
    assert h.call_once(target, row, h.Watchdog(lambda: None), 5.0)["k"] == "ok"
    after = h._keeps(shop, qualname, target)
    assert [name for name in after if after[name] != before[name]] == keeps


def test_a_default_is_named_as_one(load):
    shop = load(SHARED)
    target = h.resolve_target(shop, "added")
    assert [*h._keeps(shop, "added", target)] == [h.DICE, "the default of items"]


def test_reading_what_a_call_keeps_draws_nothing(load):
    shop, state = load(KEEPS), random.getstate()
    h._keeps(shop, "drawn", h.resolve_target(shop, "drawn"))
    assert random.getstate() == state


# --------------------------------------------------------- two runs of the same calls

def run_of(*results, **more) -> dict:
    return {"outcomes": [{"k": "ok", "r": {"v": one}, **more} for one in results]}


def test_only_calls_that_did_the_same_twice_are_compared():
    calls = [[{"v": n}] for n in range(3)]
    assert engine._steady(calls, run_of(1, 2, 3), run_of(1, 2, 3)) == calls
    assert engine._steady(calls, run_of(1, 2, 3), run_of(1, 2, 4)) == []  # chance, or the clock
    assert engine._steady(calls, run_of(1, 2, 3, keeps=[h.DICE]), run_of(1, 2, 3)) == []  # as seeded as it may be
    assert engine._steady(calls, {}, run_of(1, 2, 3)) == []


def test_calls_are_compared_up_to_the_first_that_took_too_long():
    """The run starts again after it, with nothing left of the calls before."""
    calls, late = [[{"v": n}] for n in range(3)], run_of(1, 2, 3)
    late["outcomes"][1] = {"k": "timeout"}
    assert engine._steady(calls, late, run_of(1, 2, 3)) == calls[:1]


@pytest.mark.parametrize("kept, said", [
    ([], "the call before it leaves something for it"),
    (["_known"], "the call before it changes `_known`, which every call shares"),
    (["the default of items"], "the call before it changes the default of `items`, which every call shares"),
    (["a", "b", "c"], "the call before it changes `a` and `b`, which every call shares"),
])
def test_what_the_call_before_left_is_said(kept, said):
    assert engine._kept(kept) == said


def test_a_test_makes_the_calls_before_and_reads_a_generator_through():
    meta = {"module": "shop", "qualname": "price", "kind": "function", "params": [{"name": "code", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}
    assert render.earlier(meta, [[{"v": "eur"}], [{"v": "usd"}]], render.Imports()) == ["price('eur')", "price('usd')"]
    assert render.earlier(dict(meta, streams=True), [[{"v": "eur"}]], render.Imports()) == ["list(price('eur'))"]


# --------------------------------------------------------- whole checks

ADDED = '''from typing import List, Optional


def added(item: int, items: Optional[List[int]] = None) -> List[int]:
    items = [] if items is None else items
    items.append(item)
    return items
'''
PRICE = '''def price(code: str, day: int) -> int:
    return len(code) * day
'''
CACHED = '''_known = {}


def price(code: str, day: int) -> int:
    if %s not in _known:
        _known[%s] = len(code) * day
    return _known[%s]
'''
UNIQUE = '''from typing import List


def unique(names: List[str]) -> List[str]:
    seen = set()
    out = []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out
'''
STORE = '''_users = {}


def register(name: str, age: int) -> int:
    if name in _users:
        raise ValueError(f"{name} is taken")
    _users[name] = age
    return len(_users)
'''
CART = '''from typing import List


class Cart:
    %s

    def add(self, name: str) -> List[str]:
        self.items.append(name)
        return list(self.items)
'''
WAITED = "async " + PRICE


def _check(make_repo, before: str, after: str, **options):
    repo = make_repo({"shop.py": before}, {"shop.py": after})
    return check(Options(path=str(repo), python=sys.executable, jobs=2, **{"mutants": False, **options}))


def half(code: str = CACHED) -> str:
    return code % (("code",) * 3)


@pytest.mark.parametrize("before, after, call, was, now, alone, lines", [
    (ADDED, ADDED.replace("Optional[List[int]] = None", "List[int] = []").replace("    items = [] if items is None else items\n", ""),
     "added(3) a second time", "returned [3]", "returned [3, 3]", "changes the default of `items`, which every call shares", ["    added(3)", "    assert added(3) == [3]"]),
    (PRICE, half(), " right after price(", "returned", "returned", "changes `_known`, which every call shares", ["    price(", "    assert price("]),
    (CACHED % (("(code, day)",) * 3), half(), " right after price(", "returned", "returned", "changes `_known`", ["    price(", "    assert price("]),
    (UNIQUE, UNIQUE.replace("    seen = set()\n", "").replace("def unique", "seen = set()\n\n\ndef unique"),
     " a second time", "returned ['", "returned []", "changes `seen`", ["    unique([", "    assert unique(["]),
    (STORE, STORE.replace('    if name in _users:\n        raise ValueError(f"{name} is taken")\n', ""),
     " a second time", "raised ValueError", "returned 1", "", ["    register(", "    with pytest.raises(ValueError):"]),
    (CART % "def __init__(self):\n        self.items = []", CART % "items: List[str] = []",
     " a second time", "returned ['hello']", "returned ['hello', 'hello']", "changes `Cart.items`", ["    obj.add('hello')", "    assert result == ['hello']"]),
    (WAITED, half().replace("def price", "async def price"),
     " right after await price(", "returned", "returned", "changes `_known`", ["    asyncio.run(price(", "    assert asyncio.run(price("]),
], ids=["a list as a default", "a cache with half its key", "a cache that lost half its key", "a set moved out", "a store that takes a name twice",
        "a list of the class", "an async function"])
def test_what_a_call_does_after_another_is_proven(make_repo, before, after, call, was, now, alone, lines):
    result = _check(make_repo, before, after)
    assert result.verdict == "proven", report.text(result)
    finding, = result.findings
    facts = dict(tuple(fact) for fact in finding.facts)
    assert call in finding.call and facts["before"].startswith(was) and facts["now"].startswith(now), report.text(result)
    assert facts["before"] != facts["now"] and alone in facts["alone"], report.text(result)
    written = finding.test_source.splitlines()
    first = next(i for i, line in enumerate(written) if line.startswith(lines[0]))
    assert any(line.startswith(lines[1]) for line in written[first + 1:]), finding.test_source


@pytest.mark.parametrize("before, after", [
    (PRICE, CACHED % (("(code, day)",) * 3)),
    (PRICE, "import functools\n\n\n@functools.lru_cache(maxsize=None)\n" + PRICE),
    (PRICE, PRICE.replace("day: int)", "day: int, known: dict = {})").replace("    return len(code) * day\n", "    return known.setdefault((code, day), len(code) * day)\n")),
], ids=["a cache", "lru_cache", "a cache as a default"])
def test_a_cache_that_knows_its_whole_key_is_no_change(make_repo, before, after):
    result = _check(make_repo, before, after)
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)


def test_a_function_that_keeps_what_it_was_given_is_compared_call_by_call(make_repo):
    """It was left out whole: it "gives different results for the same input"."""
    result = _check(make_repo, STORE, STORE.replace("_users[name] = age", "_users.update({name: age})"))
    assert result.verdict == "held" and result.stats.functions == 1 and result.stats.inputs > 20, report.text(result)
    assert any(note.startswith("shop.register: its results depend on the calls before") and "which did the same" in note for note in result.notes), result.notes


@pytest.mark.parametrize("before, after", [
    ("import random\n\n\ndef pick(low: int, high: int) -> float:\n    return low + random.random() * high\n", ("random.random() * high", "high * random.random()")),
    ("import time\n\n\ndef stamp(name: str) -> str:\n    return name + str(time.perf_counter())\n", ("name + str(time.perf_counter())", 'f"{name}{time.perf_counter()}"')),
], ids=["chance", "the clock"])
def test_what_chance_or_the_clock_gives_is_left_out_as_before(make_repo, before, after):
    assert before.count(after[0]) == 1
    result = _check(make_repo, before, before.replace(*after))
    assert result.verdict == "held" and result.stats.functions == 0, report.text(result)
    assert any("it gives different results for the same input (randomness, the clock, or shared state)" in note for note in result.notes), result.notes


def test_what_a_seed_draws_is_chance_too_and_only_its_shape_is_compared(make_repo):
    """Two draws in another order give each the other's number. What stays is that there are two, and a note says that no more was compared."""
    before = "import random\n\nrandom.seed(3)\n\n\ndef pick(low: int, high: int) -> list:\n    a = random.random() * low\n    b = random.random() * high\n    return [a, b]\n"
    lines = ["    a = random.random() * low\n", "    b = random.random() * high\n"]
    result = _check(make_repo, before, before.replace("".join(lines), "".join(lines[::-1])))
    assert result.verdict == "held" and result.findings == [], report.text(result)
    assert any("`result[...]` differs from one call to the next" in note and "only what stays the same of it was compared" in note for note in result.notes), result.notes


def test_a_change_that_the_task_asked_for_is_none_of_these(make_repo):
    result = _check(make_repo, PRICE, half(), intent="price: cache the price of each code")
    assert result.verdict == "held" and not result.findings, report.text(result)
    asked, = result.intended
    assert asked["function"] == "shop.price" and " right after price(" in asked["call"], result.intended
