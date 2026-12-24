"""Functions your code awaits, and async generators: a proof waits for what they give, as your code does.

Found on 24 December 2026: llmproof awaited each call it made, but the test it wrote as proof didn't, so ``assert total([1], 1) == 0``
compared a coroutine, failed on both versions, and was dropped. No change to an ``async def`` was ever proven. Of an async generator
nothing was run at all, and it counted as checked.
"""

from __future__ import annotations

import ast
import asyncio
import functools
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Awaitable, Coroutine, List, Optional

import pytest

from llmproof import _harness as h
from llmproof import render, report
from llmproof.engine import Options, check

# --------------------------------------------------------- what a call comes to, and how it was waited for


async def total(prices: List[int], off: int = 0) -> int:
    await asyncio.sleep(0)
    if off < 0:
        raise ValueError("off must be 0 or more")
    return sum(prices) - off


async def evens(numbers: List[int]) -> AsyncIterator[int]:
    for number in numbers:
        if number < 0:
            raise ValueError("negative")
        if number % 2 == 0:
            yield number


async def endless(start: int) -> AsyncIterator[int]:
    while True:
        yield start


async def opened(numbers: List[int]) -> AsyncIterator[int]:
    return evens(numbers)


class Later:
    """Something to await that is no coroutine, as a future is."""

    def __init__(self, value):
        self.value = value

    def __await__(self):
        yield from asyncio.sleep(0).__await__()
        return self.value


def later(value: int) -> Later:
    return Later(value + 1)


def promised(value: int) -> Awaitable[int]:
    return total([value])


def coming(value: int) -> Coroutine[Any, Any, int]:
    return total([value])


def bare(value: int) -> Awaitable:
    return total([value])


def perhaps(value: int) -> Optional[Awaitable[int]]:
    return total([value]) if value else None


def marked(value: int) -> "Annotated[Awaitable[int], 'soon']":
    return total([value])


async def wrong(value: int) -> int:
    return f"{value}"  # type: ignore[return-value]


def broken_promise(value: int) -> Awaitable[int]:
    return wrong(value)


def strict(func):
    """A decorator that checks before anything is awaited."""
    @functools.wraps(func)
    def checked(value):
        if value < 0:
            raise ValueError("negative")
        return func(value)
    return checked


@strict
async def double(value: int) -> int:
    return value * 2


def plain(value: int) -> int:
    return value + 1


class Cart:
    def __init__(self, prices: List[int]):
        self.prices = prices

    async def total(self) -> int:
        return sum(self.prices)

    @property
    async def count(self) -> int:
        return len(self.prices)

    async def each(self) -> AsyncIterator[int]:
        for price in self.prices:
            yield price


def _call(name: str, *row) -> dict:
    module = sys.modules[__name__]
    watchdog = h.Watchdog(lambda: None)
    try:
        return h.call_once(h.resolve_target(module, name), list(row), watchdog, 5.0)
    finally:
        watchdog.rest()


CART = {"new": [__name__, "Cart", {"prices": {"l": [{"v": 1}, {"v": 2}]}}]}


@pytest.mark.parametrize("name, row, gives, way", [
    ("total", [{"l": [{"v": 1}, {"v": 2}]}, {"v": 1}], {"v": 2}, "run"),
    ("evens", [{"l": [{"v": 1}, {"v": 2}, {"v": 4}]}], {"l": [{"v": 2}, {"v": 4}]}, "items"),
    ("evens", [{"l": []}], {"l": []}, "items"),
    ("endless", [{"v": 1}], {"trunc": "iterator"}, "items"),
    ("opened", [{"l": [{"v": 2}]}], {"l": [{"v": 2}]}, "items"),
    ("later", [{"v": 1}], {"v": 2}, "wait"),
    ("promised", [{"v": 3}], {"v": 3}, "run"),
    ("coming", [{"v": 3}], {"v": 3}, "run"),
    ("bare", [{"v": 3}], {"v": 3}, "run"),
    ("perhaps", [{"v": 3}], {"v": 3}, "run"),
    ("perhaps", [{"v": 0}], {"v": None}, None),
    ("marked", [{"v": 3}], {"v": 3}, "run"),
    ("double", [{"v": 3}], {"v": 6}, "run"),
    ("plain", [{"v": 3}], {"v": 4}, None),
    ("Cart.total", [CART], {"v": 3}, "run"),
    ("Cart.count", [CART], {"v": 2}, "run"),
    ("Cart.each", [CART], {"l": [{"v": 1}, {"v": 2}]}, "items"),
])
def test_what_a_call_comes_to_is_recorded_with_how_it_was_waited_for(name, row, gives, way):
    outcome = _call(name, *row)
    assert (outcome["k"], outcome.get("r"), outcome.get("awaits")) == ("ok", gives, way), outcome
    assert "c" not in outcome, "Awaitable[int] says what the awaited value is, and AsyncIterator[int] what the items are"


@pytest.mark.parametrize("name, row, way", [
    ("total", [{"l": []}, {"v": -1}], "run"), ("evens", [{"l": [{"v": 2}, {"v": -1}]}], "items"), ("double", [{"v": -1}], None)])
def test_an_error_is_recorded_with_whether_it_came_once_the_call_was_waited_for(name, row, way):
    outcome = _call(name, *row)
    assert (outcome["k"], outcome["x"], outcome.get("awaits")) == ("raise", ["builtins", "ValueError"], way), outcome


def test_an_awaited_value_of_another_type_than_declared_still_breaks_what_the_function_says():
    for name in ("wrong", "broken_promise"):
        assert _call(name, {"v": 1})["c"] == {"where": "result", "expected": [["builtins", "int"]], "got": "str"}, name


# --------------------------------------------------------- the test that proves it

META = {"module": "shop", "qualname": "total", "kind": "function",
        "params": [{"name": "prices", "kind": "POSITIONAL_OR_KEYWORD", "default": None},
                   {"name": "off", "kind": "POSITIONAL_OR_KEYWORD", "default": {"v": 0}}]}
ROW = [{"l": [{"v": 5}, {"v": 2}]}, {"v": 1}]


def _written(meta: dict, expect: dict, row: list = ROW, check_args: dict | None = None) -> tuple[str, str]:
    imp = render.Imports()
    lines, text = render.body(meta, row, expect, imp, check_args)
    return render.module_text(["doc"], "test_it", lines, imp), text


def test_a_coroutine_is_run_and_said_as_you_would_await_it():
    source, text = _written(dict(META, awaits="run"), {"k": "ok", "r": {"v": 6}})
    assert "import asyncio\nfrom shop import total\n" in source and "    assert asyncio.run(total([5, 2], 1)) == 6\n" in source, source
    assert text == "await total([5, 2], 1)"
    source, _ = _written(dict(META, awaits="run"), {"k": "raise", "x": ["builtins", "ValueError"], "msg": "no"})
    assert "    with pytest.raises(ValueError):\n        asyncio.run(total([5, 2], 1))\n" in source, source
    assert "_waited" not in source and "import inspect" not in source, "nothing a plain coroutine has no need of"


@pytest.mark.parametrize("way, said", [("items", "[item async for item in total([5, 2], 1)]"), ("wait", "await total([5, 2], 1)"),
                                       ("either", "total([5, 2], 1)")])
def test_anything_else_is_waited_for_by_a_helper_that_reads_a_stream_to_its_end(way, said):
    source, text = _written(dict(META, awaits=way), {"k": "ok", "r": {"l": [{"v": 6}]}})
    assert "    assert asyncio.run(_waited(total([5, 2], 1))) == [6]\n" in source and "async def _waited(given):" in source, source
    assert "import inspect\n" in source and text == said


GIVES = {
    "a coroutine": ("async def total(prices, off=0):\n    return sum(prices) - off\n", "run", {"v": 6}),
    "an async generator": ("async def total(prices, off=0):\n    for price in prices:\n        yield price - off\n", "items", {"l": [{"v": 4}, {"v": 1}]}),
    "a coroutine that gives an async generator": (
        "async def each(prices):\n    for price in prices:\n        yield price\n\n\nasync def total(prices, off=0):\n    return each(prices)\n",
        "items", {"l": [{"v": 5}, {"v": 2}]}),
    "a value": ("def total(prices, off=0):\n    return sum(prices) - off\n", "either", {"v": 6}),
    "a coroutine, where it was none": ("async def total(prices, off=0):\n    return sum(prices) - off\n", "either", {"v": 6}),
    "something else to await": ("class Later:\n    def __await__(self):\n        yield\n        return 6\n\n\ndef total(prices, off=0):\n    return Later()\n",
                                "wait", {"v": 6}),
}


@pytest.mark.parametrize("name", GIVES)
def test_the_written_test_passes_on_code_that_does_that_and_fails_on_code_that_doesnt(tmp_path, name):
    code, way, gives = GIVES[name]
    source, _ = _written(dict(META, awaits=way), {"k": "ok", "r": gives})
    for folder, body, passes in (("same", code, True), ("other", code.replace("- off", "+ off").replace("yield price\n", "yield -price\n").replace(
            "return 6", "return 7"), False)):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "shop.py").write_text(body, encoding="utf-8")
        (tmp_path / folder / "test_it.py").write_text(source, encoding="utf-8")
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "error", "test_it.py"], cwd=tmp_path / folder,
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert (run.returncode == 0) == passes, run.stdout[-1500:] + source


def test_a_method_a_property_and_what_a_call_leaves_in_its_arguments_are_waited_for_too():
    self_param = {"name": "self", "kind": "SELF", "default": None}
    row = [{"new": ["shop", "Cart", {"prices": {"l": [{"v": 1}]}}]}]
    source, text = _written({"module": "shop", "qualname": "Cart.total", "kind": "method", "params": [self_param], "awaits": "run"},
                            {"k": "ok", "r": {"v": 1}}, row)
    assert "    obj = Cart(prices=[1])\n    assert asyncio.run(obj.total()) == 1\n" in source and text == "await obj.total()", source
    source, text = _written({"module": "shop", "qualname": "Cart.count", "kind": "property", "params": [self_param], "awaits": "run"},
                            {"k": "ok", "r": {"v": 1}}, row)
    assert "    assert asyncio.run(obj.count) == 1\n" in source and text == "await obj.count", source
    source, text = _written(dict(META, awaits="run"), {"k": "ok", "r": {"v": None}}, check_args={"0": {"l": [{"v": 2}]}})
    assert ("    prices = [5, 2]\n    result = asyncio.run(total(prices, 1))\n    assert result is None\n    assert prices == [2]\n" in source
            and text == "await total(prices, 1)"), source


def test_calls_in_turn_laws_crashes_and_types_wait_as_well():
    imp, obj = render.Imports(), {"new": ["shop", "Store", {}]}
    self_param = {"name": "self", "kind": "SELF", "default": None}
    key = {"name": "key", "kind": "POSITIONAL_OR_KEYWORD", "default": None}
    put = {"module": "shop", "qualname": "Store.put", "kind": "method", "params": [self_param, key], "awaits": "run"}
    get = {"module": "shop", "qualname": "Store.get", "kind": "method", "params": [self_param, key]}
    lines, text = render.sequence(obj, [(put, [{"v": 1}]), (get, [{"v": 1}])], {"k": "ok", "r": {"v": 2}}, imp)
    assert lines == ["obj = Store()", "asyncio.run(obj.put(1))", "assert obj.get(1) == 2"] and text == "obj = Store(); await obj.put(1); obj.get(1)"
    clean = {"module": "shop", "qualname": "clean", "kind": "function", "params": [key], "awaits": "run"}
    lines, text = render.law_lines(clean, [{"v": " a"}], "idem", {}, imp)
    assert lines == ["once = asyncio.run(clean(' a'))", "assert asyncio.run(clean(once)) == once"] and text == "await clean(' a')"
    pair = dict(clean, qualname="encode")
    lines, _ = render.law_lines(pair, [{"v": "a"}], "undo", {"at": 0, "does": True, "partner": "decode", "on": "module", "awaits": "run"}, imp)
    assert lines == ["assert asyncio.run(decode(asyncio.run(encode('a')))) == 'a'"], lines
    lines, _ = render.law_lines(pair, [{"v": "a"}], "undo", {"at": 0, "does": True, "partner": "decode", "on": "module"}, imp)
    assert lines == ["assert decode(asyncio.run(encode('a'))) == 'a'"], lines
    crash = {"k": "raise", "x": ["builtins", "IndexError"], "msg": "list index out of range"}
    assert render.crash_lines(clean, [{"v": ""}], crash, imp) == (["asyncio.run(clean(''))  # raises IndexError: list index out of range"], "await clean('')")
    lines, text = render.contract_lines(clean, [{"v": ""}], {"where": "result", "expected": [["builtins", "str"]]}, "str", imp)
    assert lines[0] == "result = asyncio.run(clean(''))" and text == "await clean('')"


def test_a_name_of_yours_that_a_helper_has_is_never_hidden_by_it():
    with pytest.raises(render.NotRenderable, match="_waited"):
        _written(dict(META, qualname="_waited", awaits="items"), {"k": "ok", "r": {"l": []}})
    source, _ = _written(dict(META, qualname="_waited", awaits="run"), {"k": "ok", "r": {"v": 6}})
    assert "assert asyncio.run(_waited([5, 2], 1)) == 6" in source


def test_an_argument_called_asyncio_gets_a_variable_of_another_name():
    params = [{"name": "asyncio", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]
    source, _ = _written(dict(META, params=params, awaits="run"), {"k": "ok", "r": {"v": None}}, [{"l": []}], {"0": {"l": [{"v": 1}]}})
    assert "    asyncio2 = []\n    result = asyncio.run(total(asyncio2))\n" in source, source


# --------------------------------------------------------- whole checks

TOTAL = "async def total(prices: list[int], off: int = 0) -> int:\n    return sum(prices) - off\n".replace("list[int]", "List[int]")
HEAD = "from typing import AsyncIterator, Dict, List\n\n\n"
STREAM = ("async def evens(numbers: List[int]) -> AsyncIterator[int]:\n    for number in numbers:\n        if number % 2 == 0:\n"
          "            yield number\n")
STORE = '''class Store:
    def __init__(self):
        self.held: Dict[str, int] = {}

    async def put(self, key: str, value: int) -> None:
        self.held[key] = value

    async def get(self, key: str) -> int:
        return self.held.get(key, 0)
'''
FIRST = 'async def first(names: List[str]) -> str:\n    return names[0] if names else ""\n'
LOAD = '''import json
from typing import Dict


async def settings(path: str = "settings.json") -> Dict[str, int]:
    try:
        with open(path) as file:
            return json.load(file)
    except FileNotFoundError:
        return {}
'''


def _check(repo: Path, **options):
    options.setdefault("mutants", False)
    return check(Options(path=str(repo), python=sys.executable, jobs=2, **options))


BREAKS = {
    "a function": (HEAD + TOTAL, "- off", "+ off", "changed", "await total(", "assert asyncio.run(total("),
    "an async generator": (HEAD + STREAM, "== 0", "== 1", "changed", "[item async for item in evens(", "assert asyncio.run(_waited(evens("),
    "a method seen by the one after it": (HEAD + STORE, "self.held[key] = value", "self.held.setdefault(key, value)", "changed", "await obj.put(",
                                          "    asyncio.run(obj.put("),
    "a crash": (HEAD + FIRST, ' if names else ""', "", "changed", "await first([])", "asyncio.run(first([]))"),
    "a dropped safety net": (LOAD, "    except FileNotFoundError:\n", "    except PermissionError:\n", "changed", "await settings(", "asyncio.run(settings("),
    "made async, with another answer": (HEAD + TOTAL.replace("async ", ""), "def total(prices: List[int], off: int = 0) -> int:\n    return sum(prices) - off",
                                        "async def total(prices: List[int], off: int = 0) -> int:\n    return sum(prices) + off", "changed", "total(",
                                        "asyncio.run(_waited(total("),
}


@pytest.mark.parametrize("name", BREAKS)
def test_a_break_in_code_that_is_awaited_is_proven(make_repo, name):
    code, was, becomes, kind, call, proof = BREAKS[name]
    assert code.count(was) == 1
    result = _check(make_repo({"shop.py": code}, {"shop.py": code.replace(was, becomes)}))
    found = [f for f in result.findings if f.kind == kind]
    assert found and call in found[0].call and proof in found[0].test_source, report.text(result)
    ast.parse(found[0].test_source)


def test_a_new_async_function_that_crashes_on_a_valid_input_is_proven(make_repo):
    new = HEAD + FIRST.replace(' if names else ""', "")
    result = _check(make_repo({"shop.py": "X = 1\n"}, {"shop.py": new}))
    assert [(f.kind, f.call) for f in result.findings] == [("crash", "await first([])")], report.text(result)
    assert "    asyncio.run(first([]))  # raises IndexError" in result.findings[0].test_source


def test_async_code_written_otherwise_is_held_and_counted(make_repo):
    old = HEAD + TOTAL + "\n\n" + STREAM + "\n\n" + STORE
    new = old.replace("    return sum(prices) - off\n", "    whole = sum(prices)\n    return whole - off\n").replace(
        "        if number % 2 == 0:\n            yield number\n", "        if number % 2:\n            continue\n        yield number\n").replace(
        "return self.held.get(key, 0)", "return self.held[key] if key in self.held else 0")
    result = _check(make_repo({"shop.py": old}, {"shop.py": new}))
    assert not result.findings and result.stats.functions == 3, report.text(result)
    assert not any("left out" in note for note in result.notes), report.text(result)


def test_a_bug_your_tests_would_miss_in_async_code_is_shown_by_a_test_that_waits(make_repo):
    test = "import asyncio\n\nfrom shop import total\n\n\ndef test_a_total():\n    assert asyncio.run(total([1, 2])) == 3\n"
    old, new = HEAD + TOTAL, HEAD + TOTAL.replace("    return sum(prices) - off\n", "    whole = sum(prices)\n    return whole - off\n")
    result = _check(make_repo({"shop.py": old, "test_shop.py": test}, {"shop.py": new}), mutants=True)
    weak = [f for f in result.findings if f.kind == "weak-tests"]
    assert weak and "assert asyncio.run(total(" in weak[0].test_source and weak[0].call.startswith("await total("), report.text(result)
