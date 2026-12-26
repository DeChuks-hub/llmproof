"""What an object keeps to itself (a private attribute, a cache) counts by what its class then does: a balance kept in cents is no change,
and a wrong one is proven by the call that gives it away. Which differences are of that kind, which objects are asked about them and how,
and what llmproof makes of it: the finding, its test, or a note."""

from __future__ import annotations

import dataclasses
import email.message
import importlib
import random
import subprocess
import sys
from unittest import mock

import pytest

from llmproof import _harness as h
from llmproof import apart, inuse, render
from llmproof import outcomes as oc
from llmproof.engine import Options, check

HERE = __name__


class Price:
    def __init__(self, amount: int = 3, rate: float = 0.5, name: str = "tea") -> None:
        self._amount, self._rate, self.name = amount, rate, name

    def tax(self) -> float:
        return self._amount * self._rate

    def total(self, times: int = 1) -> float:
        return (self._amount + self.tax()) * times

    def cut(self, amount: int) -> None:
        self._amount -= amount


class Order:
    def __init__(self, price: Price, extra: "Price | None" = None) -> None:
        self.price, self._extra, self.price_cache = price, extra, {}

    def total(self) -> float:
        return self.price.total() + (self._extra.total() if self._extra else 0)


@dataclasses.dataclass(frozen=True)
class Stamp:
    day: str
    _key: int = 0


def mine(module: str) -> bool:
    return module in (HERE, "shop", "parts")


def letter(subject: str) -> email.message.Message:
    made = email.message.Message()
    made["Subject"] = subject
    return made


def cached(value: int) -> Order:
    order = Order(Price())
    order.price_cache["tea"] = value
    return order


def ended(result, *arguments) -> dict:
    return {"k": "ok", "r": h.canon(result), **({"m": {str(i): h.canon(one) for i, one in enumerate(arguments)}} if arguments else {})}


def told(price: Price) -> mock.Mock:
    shop = h._spy({"ret": {"v": None}})
    shop(price)
    return shop


# ------------------------------------------------ what only the object itself can see

@pytest.mark.parametrize("was, now, only", [
    ((Price(3),), (Price(300),), True),
    (([Price(1), Price(3)],), ([Price(1), Price(300)],), True),
    (({"tea": Price(3)},), ({"tea": Price(300)},), True),
    (((Price(3), "tea"),), ((Price(300), "tea"),), True),
    (({Price(3)},), ({Price(300)},), True),
    ((Order(Price(3)),), (Order(Price(300)),), True),
    ((Order(Price(), Price(3)),), (Order(Price(), Price(300)),), True),
    ((Stamp("Monday", 1),), (Stamp("Monday", 2),), True),
    (({Stamp("Monday", 1): 5},), ({Stamp("Monday", 2): 5},), True),
    ((cached(1),), (cached(2),), True),  # public by its name, but a cache
    ((None, Price(3)), (None, Price(300)), True),  # what a call leaves in what it is handed
    ((None, told(Price(3))), (None, told(Price(300))), True),  # what it tells an object it is handed
    ((Price(3, name="tea"),), (Price(300, name="milk"),), False),
    ((Stamp("Monday", 1),), (Stamp("Friday", 1),), False),
    (([Price(3)],), ([Price(300), Price(300)],), False),
    ((3,), (300,), False),
    ((None, Price(3), 1), (None, Price(300), 2), False),
    ((letter("tea"),), (letter("milk"),), False),  # no class of yours: its code is as it was, so it was handed something else
], ids=str)
def test_a_difference_that_only_the_object_itself_can_see_is_told_from_others(was, now, only):
    before, after = ended(was[0], *was[1:]), ended(now[0], *now[1:])
    assert oc.same_outcome(before, after) is False
    assert oc.only_inside(before, after, True, mine) is only
    assert before == ended(was[0], *was[1:])  # and the recordings stay as they are


def test_what_an_object_keeps_to_itself_is_left_out_of_a_recording_and_nothing_else():
    assert oc.outside(h.canon(Price(3)), mine) == {"o": [HERE, "Price", {"d": [[{"v": "name"}, {"v": "tea"}]]}]}
    assert oc.outside(h.canon(Stamp("Monday", 3)), mine) == {"dc": [HERE, "Stamp", {"day": {"v": "Monday"}}]}
    assert oc.outside(h.canon(Price(3)), lambda module: False) == h.canon(Price(3))
    plain = h.canon({"_o": ["dc", {"_dc": 3}], "o": {1, 2}, "s": None})
    assert oc.outside(plain, mine) == plain and oc.outside(None, mine) is None
    assert inuse.its_own("_held") and inuse.its_own("memoized") and not inuse.its_own("held")


@pytest.mark.parametrize("was, now, found", [
    (Price(3), Price(300), [([], "Price")]),
    ([Price(1), Price(3)], [Price(1), Price(300)], [([["item", {"v": 1}]], "Price")]),
    ({"tea": (Price(3),)}, {"tea": (Price(300),)}, [([["item", {"v": "tea"}], ["item", {"v": 0}]], "Price")]),
    (iter([Price(3)]), iter([Price(300)]), [([["list"], ["item", {"v": 0}]], "Price")]),
    (Order(Price(3)), Order(Price(300)), [([], "Order"), ([["attr", "price"]], "Price")]),
    (Order(Price(), Price(3)), Order(Price(), Price(300)), [([], "Order")]),  # nothing reaches the one it keeps to itself
    (cached(1), cached(2), [([], "Order")]),
    ([Price(3), Price(4)], [Price(300), Price(400)], [([["item", {"v": 0}]], "Price"), ([["item", {"v": 1}]], "Price")]),
    (letter("tea"), letter("milk"), []),
    (Price(3), Price(3), []),
    (Price(3, name="tea"), Price(300, name="milk"), []),  # what others see says it already
], ids=str)
def test_the_objects_to_ask_are_the_one_in_hand_and_the_one_that_keeps_it(was, now, found):
    assert apart.keepers(h.canon(was), h.canon(now), mine) == [(way, HERE, name) for way, name in found]


def test_a_test_asserts_what_others_see_and_what_an_object_keeps_to_itself_only_where_nothing_else_differs():
    both, only = (h.canon(Price(300, name="milk")), h.canon(Price(300))), h.canon(Price(3))
    assert [place.way for place in apart.places(only, both[0])] == [(["attr", "name"],)]
    assert [place.way for place in apart.places(only, both[1])] == [(["attr", "_amount"],)]
    assert [place.way for place in apart.places(h.canon(cached(1)), h.canon(cached(2)))] == [(["attr", "price_cache"],)]


# ------------------------------------------------ which calls ask them

def _method(rows, params=(), fills=False, gives=True):
    return inuse.Method([list(row) for row in rows], [{"name": name, "annotation": "int"} for name in params], False, fills, gives)


def test_each_object_that_the_changed_code_made_is_asked_everything_first_and_then_filled():
    methods = {"tax": _method([[]]), "total": _method([[{"v": 1}], [{"v": 2}]], ["times"]), "cut": _method([[{"v": 3}]], ["amount"], True, False)}
    made = [{"made": n} for n in range(6)]
    runs = inuse.asked(methods, made, random.Random(1))
    assert [(run["self"]["made"], [name for name, _ in run["steps"]]) for run in runs[:12]] == [
        (n, [name]) for n in range(6) for name in ("tax", "total")]  # cut gives nothing to ask for
    assert {"made": 0} in [run["self"] for run in runs if [name for name, _ in run["steps"]] == ["cut", "tax"]]
    assert len({inuse._key(run) for run in runs}) == len(runs) <= 1000
    assert runs == inuse.asked(methods, made, random.Random(1))
    assert inuse.asked({}, made, random.Random(1)) == inuse.asked(methods, [], random.Random(1)) == []


# ------------------------------------------------ how they are made, and written as a test

SHOP = """class Price:
    def __init__(self, amount: int, rate: float = 0.5) -> None:
        self._amount, self._rate = amount, rate

    def tax(self) -> float:
        return self._amount * self._rate

    def total(self, times: int = 1) -> float:
        return (self._amount + self.tax()) * times


class Shop:
    def __init__(self, rate: float = 0.5) -> None:
        self.rate = rate

    def price(self, amount: int) -> Price:
        return Price(amount, self.rate)

    @property
    def first(self) -> Price:
        return Price(1, self.rate)


class Cart:
    def __init__(self) -> None:
        self._held: list = []

    def total(self) -> float:
        return sum(price.total() for price in self._held)


def price(amount: int, rate: float = 0.5) -> Price:
    return Price(amount, rate)


def prices(amounts: list, *, rate: float = 0.5) -> list:
    return [Price(amount, rate) for amount in amounts]


def table(names: list) -> dict:
    return {name: Price(len(name)) for name in names}


def each(amounts: list):
    for amount in amounts:
        yield Price(amount)


async def fetch(amount: int) -> Price:
    return Price(amount)


def add(cart: Cart, amount: int) -> None:
    cart._held.append(Price(amount))


def refuses(amount: int) -> Price:
    raise ValueError(amount)
"""
AMOUNT = {"name": "amount", "kind": "POSITIONAL_OR_KEYWORD", "default": None}
RATE = {"name": "rate", "kind": "POSITIONAL_OR_KEYWORD", "default": {"f": "0.5"}}
SELF = {"name": "self", "kind": "SELF", "default": None}


def _call(qualname, kind, params, awaits=""):
    return {"module": "shop", "qualname": qualname, "kind": kind, "params": params, "awaits": awaits}


def _made(call, row, way=(), at=None):
    return {"made": {"call": call, "row": row, "at": at, "way": [*way]}}


FIRST = ["item", {"v": 0}]
SHELF = {"new": ["shop", "Shop", {"rate": {"f": "0.25"}}]}
MADE = {  # how the object is made, the class, and how the call that asks it reads
    "function": (_made(_call("price", "function", [AMOUNT, RATE]), [{"v": 4}, {"f": "0.5"}]), "Price", "price(4).tax()"),
    "constructor": (_made(_call("Price.__init__", "init", [AMOUNT, RATE]), [{"v": 4}, {"f": "0.25"}]), "Price", "Price(4, 0.25).tax()"),
    "list": (_made(_call("prices", "function", [{**AMOUNT, "name": "amounts"}, {**RATE, "kind": "KEYWORD_ONLY"}]),
                   [{"l": [{"v": 4}]}, {"f": "0.25"}], [FIRST]), "Price", "prices([4], rate=0.25)[0].tax()"),
    "dict": (_made(_call("table", "function", [{**AMOUNT, "name": "names"}]), [{"l": [{"v": "tea"}]}], [["item", {"v": "tea"}]]), "Price",
             "table(['tea'])['tea'].tax()"),
    "iterator": (_made(_call("each", "function", [{**AMOUNT, "name": "amounts"}]), [{"l": [{"v": 4}]}], [["list"], FIRST]), "Price",
                 "list(each([4]))[0].tax()"),
    "coroutine": (_made(_call("fetch", "function", [AMOUNT], "run"), [{"v": 4}]), "Price", "(await fetch(4)).tax()"),
    "method": (_made(_call("Shop.price", "method", [SELF, AMOUNT]), [SHELF, {"v": 4}]), "Price", "Shop(rate=0.25).price(4).tax()"),
    "property": (_made(_call("Shop.first", "property", [SELF]), [SHELF]), "Price", "Shop(rate=0.25).first.tax()"),
    "argument": (_made(_call("add", "function", [{**AMOUNT, "name": "cart"}, AMOUNT]), [{"new": ["shop", "Cart", {}]}, {"v": 4}], at=0), "Cart",
                 "cart = Cart(); add(cart, 4); cart.total()"),
}


def _shop(tmp_path, monkeypatch):
    """The module ``shop``, for as long as a test takes."""
    (tmp_path / "shop.py").write_text(SHOP, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setitem(sys.modules, "shop", None)
    del sys.modules["shop"]
    monkeypatch.setattr(h, "_METHODS", {})
    return importlib.import_module("shop")


@pytest.mark.parametrize("way", MADE)
def test_a_run_starts_from_an_object_that_a_call_gives_or_changes(tmp_path, monkeypatch, way):
    shop, (how, cls, _) = _shop(tmp_path, monkeypatch), MADE[way]
    ask = "total" if cls == "Cart" else "tax"
    run = h.run_sequence(shop, cls, {"self": how, "steps": [[ask, []]]}, h.Watchdog(lambda: None), 5.0)
    assert run["steps"][0]["r"] == {"f": GIVES.get(way, "2.0")}


def test_a_run_whose_object_cant_be_made_is_none_and_a_default_is_the_one_it_has_here(tmp_path, monkeypatch):
    shop, watchdog = _shop(tmp_path, monkeypatch), h.Watchdog(lambda: None)
    refused = _made(_call("refuses", "function", [AMOUNT]), [{"v": 4}])
    assert h.run_sequence(shop, "Price", {"self": refused, "steps": [["tax", []]]}, watchdog, 5.0)["k"] == "skip"
    planned = _made(_call("price", "function", [AMOUNT, {**RATE, "default": {"f": "0.75"}}]), [{"v": 4}, {"f": "0.75"}])  # the new default
    assert h.run_sequence(shop, "Price", {"self": planned, "steps": [["tax", []]]}, watchdog, 5.0)["steps"][0]["r"] == {"f": "2.0"}
    lost = _made(_call("prices", "function", [{**AMOUNT, "name": "amounts"}]), [{"l": []}], [FIRST])
    assert h.run_sequence(shop, "Price", {"self": lost, "steps": [["tax", []]]}, watchdog, 5.0)["k"] == "skip"


def test_the_class_of_a_run_can_be_in_another_module_than_the_code_that_makes_its_object(tmp_path, monkeypatch):
    shop, other = _shop(tmp_path, monkeypatch), type(sys)("till")
    other.price = shop.price
    monkeypatch.setitem(sys.modules, "till", other)
    made = _made({**_call("price", "function", [AMOUNT, RATE]), "module": "till"}, [{"v": 4}, {"f": "0.5"}])
    run = h.run_sequence(other, "Price", {"self": made, "steps": [["tax", []], ["total", [{"v": 2}]]]}, h.Watchdog(lambda: None), 5.0, owner="shop")
    assert [step["r"] for step in run["steps"]] == [{"f": "2.0"}, {"f": "12.0"}]


TAX = _call("Price.tax", "method", [SELF])
TOTAL = _call("Price.total", "method", [SELF, {**AMOUNT, "name": "times", "default": {"v": 1}}])


GIVES = {"argument": "6.0", "constructor": "1.0", "list": "1.0", "method": "1.0", "property": "0.25", "dict": "1.5"}


def _written(way: str) -> tuple[str, str]:
    """The test of a run that asks the object made this way, and how a report says it."""
    how, cls, _ = MADE[way]
    imp = render.Imports()
    ask = _call("Cart.total", "method", [SELF]) if cls == "Cart" else TAX
    lines, text = render.sequence(how, [(ask, [])], {"k": "ok", "r": {"f": GIVES.get(way, "2.0")}}, imp)
    return render.module_text(["doc"], f"test_{way}", lines, imp), text


@pytest.fixture(scope="module")
def ran(tmp_path_factory) -> dict:
    """Which of the written tests pass on the code they are of, and on code whose objects hold another rate: one pytest for each."""
    passed = {}
    for folder, code in (("same", SHOP), ("other", SHOP.replace("self._amount, self._rate = amount, rate", "self._amount, self._rate = amount, rate + 1"))):
        place = tmp_path_factory.mktemp(folder)
        (place / "shop.py").write_text(code, encoding="utf-8")
        for way in MADE:
            (place / f"test_{way}.py").write_text(_written(way)[0], encoding="utf-8")
        out = subprocess.run([sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", "-W", "error", "."], cwd=place, capture_output=True, text=True).stdout
        passed[folder] = {way for way in MADE if f"test_{way}.py::test_{way} PASSED" in out}
        assert "error" not in out.lower().replace("assertionerror", ""), out
    return passed


@pytest.mark.parametrize("way", MADE)
def test_the_test_of_such_a_run_asks_the_object_where_it_is_made(ran, way):
    source, text = _written(way)
    assert text == MADE[way][2] and "obj = " not in source
    assert way in ran["same"] and way not in ran["other"], source


def test_a_longer_run_gives_the_object_a_name():
    how = MADE["list"][0]
    lines, text = render.sequence(how, [(TAX, []), (TOTAL, [{"v": 2}])], {"k": "ok", "r": {"f": "9.0"}}, render.Imports())
    assert lines == ["obj = prices([4], rate=0.25)[0]", "obj.tax()", "assert obj.total(2) == 9.0"]
    assert text == "obj = prices([4], rate=0.25)[0]; obj.tax(); obj.total(2)"
    lines, text = render.sequence({"new": ["shop", "Price", {"amount": {"v": 4}}]}, [(TAX, [])], {"k": "ok", "r": {"f": "2.0"}}, render.Imports())
    assert lines == ["obj = Price(amount=4)", "assert obj.tax() == 2.0"] and text == "obj = Price(amount=4); obj.tax()"


# ------------------------------------------------ whole checks

TILL = '''from dataclasses import dataclass, field
from typing import Dict, List


class Account:
    def __init__(self) -> None:
        self._balance = 0

    def deposit(self, amount: int) -> None:
        if amount > 0:
            self._balance += amount

    def withdraw(self, amount: int) -> bool:
        if amount > self._balance:
            return False
        self._balance -= amount
        return True

    @property
    def balance(self) -> int:
        return self._balance


class Price:
    def __init__(self, amount: int, rate: int = 20) -> None:
        self._amount = amount
        self._rate = rate / 100

    def tax(self) -> float:
        return self._amount * self._rate


def price(amount: int) -> Price:
    return Price(amount, 10)


class Lengths:
    def __init__(self) -> None:
        self.cache: Dict[str, int] = {}

    def of(self, word: str) -> int:
        if word not in self.cache:
            self.cache[word] = len(word)
        return self.cache[word]


class Marker:
    def __init__(self) -> None:
        self._seen: List[int] = []


def mark(seen: int) -> Marker:
    marker = Marker()
    marker._seen.append(seen)
    return marker
'''


def test_what_only_the_class_itself_sees_is_no_change_where_no_call_shows_it(make_repo):
    """In cents where it was in euros, in percent where it was a share, a cache by another key: what the methods answer is as it was."""
    new = TILL.replace("self._balance += amount", "self._balance += amount * 100").replace("if amount > self._balance", "if amount * 100 > self._balance")
    new = new.replace("self._balance -= amount", "self._balance -= amount * 100").replace("return self._balance\n", "return self._balance // 100\n")
    new = new.replace("self._rate = rate / 100", "self._rate = rate").replace("self._amount * self._rate", "self._amount * (self._rate / 100)")
    new = new.replace("if word not in self.cache", "key = word + '!'\n        if key not in self.cache").replace("self.cache[word]", "self.cache[key]")
    new = new.replace("marker._seen.append(seen)", "marker._seen.append(-seen)")
    repo = make_repo({"shop.py": TILL}, {"shop.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    assert result.findings == [], [(f.function, f.call, f.expected, f.actual) for f in result.findings]
    said = {note.partition(": ")[0]: note for note in result.notes if " itself to know" in note}
    assert {*said} == {"shop.Account.deposit", "shop.Price.__init__", "shop.Lengths.of", "shop.mark"}
    assert "it leaves self._balance as 300 now, where it left self._balance as 3 (and so with shop.Account.withdraw). That is for Account itself to know, and none of " \
        in said["shop.Account.deposit"]
    assert "it gives an object with _rate as 20 now, where that had _rate as 0.2 (and so with shop.Price.tax). That is for Price" in said["shop.Price.__init__"]
    assert said["shop.mark"].endswith("llmproof found no call that would show it, so it is not counted")


PARTS = '''from typing import List, Tuple


class Price:
    def __init__(self, amount: int, rate: float = 0.5) -> None:
        self._amount = amount
        self._rate = rate

    def tax(self) -> float:
        return self._amount * self._rate


class Query:
    def __init__(self, table: str = "users", parts: Tuple[str, ...] = ()) -> None:
        self._table = table
        self._parts = parts

    def where(self, name: str) -> "Query":
        return Query(self._table, self._parts + (f"{name} = ?",))

    def sql(self) -> str:
        return " ".join(["SELECT * FROM", self._table, *self._parts])


class Cart:
    def __init__(self, limit: int = 2) -> None:
        self._held: List[int] = []
        self._limit = limit

    def full(self) -> bool:
        return len(self._held) >= self._limit

    def count(self) -> int:
        return len(self._held)


def fill(cart: Cart, amount: int) -> None:
    cart._held.append(amount)
'''
SHOP_NOW = '''from typing import List

from parts import Price


def price(amount: int) -> Price:
    return Price(amount, 0.25)


def prices(amounts: List[int]) -> List[Price]:
    return [Price(amount, 0.25) for amount in amounts]


async def fetch(amount: int) -> Price:
    return Price(amount, 0.25)
'''


def test_a_wrong_value_that_only_the_class_itself_sees_is_proven_by_the_call_that_gives_it_away(make_repo):
    parts = PARTS.replace("self._rate = rate", "self._rate = rate + 1").replace('{name} = ?', '{name} == ?')
    parts = parts.replace("    cart._held.append(amount)\n", "    cart._held.extend([amount, amount])\n")
    repo = make_repo({"parts.py": PARTS, "shop.py": SHOP_NOW}, {"parts.py": parts, "shop.py": SHOP_NOW.replace("0.25", "0.75")})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    found = {finding.function: finding for finding in result.findings}
    assert {name: finding.call for name, finding in found.items()} == {
        "parts.Price.__init__": "Price(3).tax()",
        "parts.Query.where": "Query().where('hello').sql()",
        "parts.fill": "cart = Cart(); fill(cart, 3); cart.full()",
        "shop.price": "price(3).tax()",
        "shop.prices": "prices([1, 2, 3])[0].tax()",
        "shop.fetch": "(await fetch(3)).tax()"}, result.notes
    assert dict(found["shop.price"].facts)["because"] == "it gives an object with _rate as 1.75 now, where that had _rate as 0.25"
    assert all(finding.checked.startswith("fails on your code (2 fresh runs), passes on") for finding in found.values())
    assert "    assert price(3).tax() == 0.75\n" in found["shop.price"].test_source
