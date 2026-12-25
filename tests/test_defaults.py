"""A default is what a call gets that leaves the argument out. Changing it changes those calls, and moving it into the code doesn't.

Found on 24 December 2026: llmproof handed the old version the new version's default, as if each call passed it. Of 8 changes of one
default (``off=0`` into ``off=1``, ``reverse=False`` into ``True``) it proved none, and ``items=[]`` turned into ``items=None``, with
``items = [] if items is None else items`` in the code, was compared on no plain call at all.
"""

from __future__ import annotations

import dataclasses
import datetime
import enum
import re
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import List, NamedTuple

import pytest

from llmproof import _harness as h
from llmproof import engine, report
from llmproof.engine import Options, check


def params(function) -> list:
    return h._params_of(function, skip_first=False)[0]


def total(prices: list, off: int = 0, *, vat: float = 0.0, label=None) -> int:
    return sum(prices) - off


ONE = {"l": [{"v": 1}]}


@pytest.mark.parametrize("theirs, row, laid", [
    ({"off": {"v": 1}}, [ONE, {"v": 1}, {"f": "0.0"}, {"v": None}], [ONE, {"v": 0}, {"f": "0.0"}, {"v": None}]),  # left out
    ({"off": {"v": 1}}, [ONE, {"v": 5}, {"f": "0.0"}, {"v": None}], None),  # passed
    ({"off": {"v": 1}}, [ONE, {"v": True}, {"f": "0.0"}, {"v": None}], None),  # True is no 1
    ({"off": {"v": 0}, "vat": {"f": "0.2"}, "label": {"v": ""}}, [ONE, {"v": 0}, {"f": "0.2"}, {"v": ""}],
     [ONE, {"v": 0}, {"f": "0.0"}, {"v": None}]),
    ({"prices": {"l": []}}, [{"l": []}, {"v": 0}, {"f": "0.0"}, {"v": None}], None),  # it had none: the call has to pass one
    ({}, [ONE, {"v": 1}, {"f": "0.0"}, {"v": None}], None),
])
def test_an_argument_left_out_is_at_each_versions_own_default(theirs, row, laid):
    given = [row, "not a row"]
    assert h.at_defaults(given, theirs, params(total)) == [laid or row, "not a row"]
    assert given[0] is row  # the rows planned stay as they are


class Kind(enum.Enum):
    PLAIN = 1
    GIFT = 2


@dataclasses.dataclass
class Offer:
    price: int
    seats: int = 2
    kind: Kind = Kind.PLAIN
    names: List[str] = dataclasses.field(default_factory=list)
    since: datetime.date = dataclasses.field(default_factory=datetime.date.today)


class Point(NamedTuple):
    x: int
    y: int = 0


class Room:
    def __init__(self, size: int = 3, *, floor: int = 1):
        self.size, self.floor = size, floor


def made(cls, **given) -> dict:
    return {"new": [cls.__module__, cls.__qualname__, given]}


ZERO, ONE_, TWO, NO_NAMES = {"v": 0}, {"v": 1}, {"v": 2}, {"l": []}


@pytest.mark.parametrize("recipe, plain", [
    (made(Offer, price=ONE_, seats=TWO, kind={"e": [__name__, "Kind", "PLAIN"]}, names=NO_NAMES), made(Offer, price=ONE_)),
    (made(Offer, price=ONE_, seats=ONE_, names={"l": [{"v": "a"}]}), made(Offer, price=ONE_, seats=ONE_, names={"l": [{"v": "a"}]})),
    (made(Offer, price=ONE_, seats={"f": "2.0"}), made(Offer, price=ONE_, seats={"f": "2.0"})),  # not the same to every function
    (made(Offer, price=ONE_, since={"date": [2026, 12, 24]}), made(Offer, price=ONE_, since={"date": [2026, 12, 24]})),
    (made(Point, x=ZERO, y=ZERO), made(Point, x=ZERO)),
    (made(Room, size={"v": 3}, floor=ONE_), made(Room)),
    (made(Room, size={"v": 3}, floor=ZERO), made(Room, floor=ZERO)),
    ({"l": [made(Point, x=ZERO, y=ZERO), {"d": [[{"v": "new"}, made(Room, size={"v": 3})]]}]}, {"l": [made(Point, x=ZERO), {"d": [[{"v": "new"}, made(Room)]]}]}),
    (made(SimpleNamespace, a=ZERO), made(SimpleNamespace, a=ZERO)),  # any argument goes: none has a default
    ({"newp": ["shop", "make", [], {"new": ZERO}]}, {"newp": ["shop", "make", [], {"new": ZERO}]}),
    ({"new": ["nowhere", "Lost", {"a": ZERO}]}, {"new": ["nowhere", "Lost", {"a": ZERO}]}),
    (None, None),
])
def test_an_object_is_made_without_what_is_at_its_default(recipe, plain):
    assert h.left_out(recipe) == plain


def test_a_day_that_a_class_gives_is_named_in_the_input():
    """It is today's: a test that leaves it out would say something else tomorrow."""
    today = h.to_recipe(datetime.date.today())
    assert h.left_out(made(Offer, price=ONE_, since=today)) == made(Offer, price=ONE_, since=today)


NOW = datetime.datetime.now()


@pytest.mark.parametrize("default, of_the_moment", [
    (time.time(), True), (int(time.time()), True), (int(time.time() * 1000), True), (time.time_ns(), True),
    (NOW, True), (NOW.astimezone(datetime.timezone.utc), True), (NOW.date(), True), (NOW - datetime.timedelta(hours=20), True),
    (f"{NOW:%Y-%m-%d}", True), (f"backup-{NOW:%Y%m%d}.zip", True), (f"{NOW:%d/%m/%Y %H:%M}", True), (f"{NOW:%b %d, %Y}", True),
    (str(uuid.uuid4()), True), (uuid.uuid4().hex, True), ([{"at": time.time()}], True),
    (None, False), (True, False), (0, False), (30, False), (0.25, False), (float("nan"), False), (float("inf"), False), (10**400, False),
    ("", False), ("utf-8", False), ("2020-01-01", False), (f"{NOW:%Y}", False), (NOW.year, False), ("0123456789", False),
    (datetime.date(2020, 1, 1), False), (datetime.datetime(1970, 1, 1), False), (datetime.date.max, False), (datetime.datetime.min, False),
    (["a", {"b": 1.5}], False), (Kind.GIFT, False), (Path("rates.json"), False), (Path(f"logs/{NOW:%Y-%m-%d}"), True),
    ("C:\\work\\0123456789abcdef0123\\rates.json", False), ("/tmp/0123456789abcdef0123/rates.json", False),  # where the project lies
])
def test_a_default_of_the_moment_it_was_made_at_is_told_from_one_that_stays(default, of_the_moment):
    assert h.of_the_moment(h.to_recipe(default)) is of_the_moment


def test_a_default_of_the_moment_is_passed_to_both_versions():
    """Each version runs in a process of its own, so ``at=time.time()`` is another number in each: no change made that."""
    def stamped(text: str, at: float = time.time() - 5) -> str:
        return f"{text} {at}"

    theirs = {"f": repr(time.time())}
    assert h.at_defaults([[{"v": "a"}, theirs]], {"at": theirs}, params(stamped)) == [[{"v": "a"}, theirs]]
    assert [param.meta()["moment"] for param in params(stamped)] == [False, True]


def test_a_step_from_an_input_can_change_what_it_leaves_out():
    param = SimpleNamespace(spec=h.describe(Room)[0], seed_only=False, declared=True, kind="POSITIONAL_OR_KEYWORD", hint=Room)
    steps = [h.nudge(made(Room), param.spec, h.Gen(seed)) for seed in range(20)]
    assert {name for step in steps if step for name in step["new"][2]} == {"size", "floor"}


def test_an_object_made_with_nothing_because_all_is_at_its_default_is_no_empty_one():
    cart = {"new": ["shop", "Cart", {}]}
    assert engine._empty_objects([cart], {}) == {"Cart"}
    assert engine._empty_objects([cart], {"shop:Cart": {"size": "3"}}) == set()


def test_a_step_of_a_sequence_that_leaves_it_out_too(monkeypatch):
    class Cart:
        def __init__(self):
            self.count = 0

        def add(self, times: int = 1):
            self.count += times

        def size(self, over: int = 0) -> int:
            return self.count - over

    module = SimpleNamespace(Cart=Cart, __name__="shop")
    monkeypatch.setattr(h, "resolve_target", lambda found, name: h.Target("method", None, [
        h.Param("self", "SELF", ("any",), True, None, ""), *h._params_of(getattr(Cart, name.split(".")[1]), skip_first=True)[0]], int,
        attr=name.split(".")[1]))
    monkeypatch.setattr(h, "build", lambda recipe, real=h.build: Cart() if recipe == "cart" else real(recipe))
    watchdog = SimpleNamespace(ready=lambda timeout: None, deadline=None)
    sequence = {"self": "cart", "steps": [["add", [{"v": 2}]], ["add", [{"v": 5}]], ["size", [{"v": 0}]]]}
    monkeypatch.setattr(h, "_METHODS", {})
    ran = h.run_sequence(module, "Cart", sequence, watchdog, 5.0, {"add": {"times": {"v": 2}}})
    assert ran["steps"][-1]["r"] == {"v": 6}  # 1 for the plain call, as this version has it, and 5
    monkeypatch.setattr(h, "_METHODS", {})
    assert h.run_sequence(module, "Cart", sequence, watchdog, 5.0)["steps"][-1]["r"] == {"v": 7}


# --------------------------------------------------------- whole checks

SHOP = '''from typing import List, Optional


def total(prices: List[int], off: int = 0) -> int:
    return sum(prices) - off


def ordered(names: List[str], reverse: bool = False) -> List[str]:
    return sorted(names, reverse=reverse)


def first(names: List[str], default: Optional[str] = None) -> Optional[str]:
    return names[0] if names else default


def label(text: str, *, width: int = 10) -> str:
    return text[:width]


def fee(orders, each=2):
    return len(orders) * each


class Cart:
    def __init__(self, size: int = 3):
        self.size = size
        self.held: List[int] = []

    def room(self, spare: int = 0) -> int:
        return self.size + spare

    def add(self, item: int, times: int = 1) -> None:
        self.held.extend([item] * times)

    @classmethod
    def of(cls, size: int = 4) -> int:
        return size * 2
'''

CHANGES = [  # what changes, the call the finding shows, and what it says of it
    ("off: int = 0", "off: int = 1", "total(", "off, whose default was 0 and is 1 now"),
    ("reverse: bool = False", "reverse: bool = True", "ordered(", "reverse, whose default was False and is True now"),
    ("Optional[str] = None", "Optional[str] = ''", "first([])", "default, whose default was None and is '' now"),
    ("width: int = 10", "width: int = 3", "label(", "width, whose default was 10 and is 3 now"),
    ("each=2", "each=3", "fee(", "each, whose default was 2 and is 3 now"),
    ("size: int = 3", "size: int = 5", "Cart()", "size, whose default was 3 and is 5 now"),
    ("spare: int = 0", "spare: int = 1", "Cart().room()", "spare, whose default was 0 and is 1 now"),
    ("times: int = 1", "times: int = 2", "Cart().add(", "times, whose default was 1 and is 2 now"),
    ("size: int = 4", "size: int = 6", "Cart.of()", "size, whose default was 4 and is 6 now"),
]


OFFER = '''from dataclasses import dataclass, field
from typing import List, NamedTuple


class Point(NamedTuple):
    x: int
    y: int = 0

    def far(self) -> int:
        return abs(self.x) + abs(self.y)


@dataclass
class Settings:
    retries: int = 3
    seats: int = 2

    def tries(self) -> int:
        return self.retries * 10


@dataclass
class Offer:
    price: int
    settings: Settings = field(default_factory=Settings)

    def whole(self) -> int:
        return self.price * self.settings.seats


def page(settings: Settings, names: List[str]) -> List[str]:
    return names[:settings.seats]
'''

WITHIN = [  # what changes, how the test makes the object, and what the finding says is left out
    ("    y: int = 0", "    y: int = 1", "Point(x=3)", "y of Point, whose default was 0 and is 1 now"),
    ("retries: int = 3", "retries: int = 5", "Settings()", "retries of Settings, whose default was 3 and is 5 now"),
]


def _check(repo: Path):
    return check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))


@pytest.mark.parametrize("was, becomes, call, said", CHANGES)
def test_a_changed_default_is_proven_on_a_call_that_leaves_it_out(make_repo, was, becomes, call, said):
    assert SHOP.count(was) == 1
    result = _check(make_repo({"shop.py": SHOP}, {"shop.py": SHOP.replace(was, becomes)}))
    assert result.verdict == "proven", report.text(result)
    finding = result.findings[0]
    assert call in finding.call and "=" not in finding.call, finding.call
    assert ["left out", said] in [list(fact) for fact in finding.facts], finding.facts


@pytest.mark.parametrize("was, becomes, made, said", WITHIN)
def test_a_changed_default_of_a_class_is_proven_on_an_object_that_leaves_it_out(make_repo, was, becomes, made, said):
    assert OFFER.count(was) == 1
    result = _check(make_repo({"shop.py": OFFER}, {"shop.py": OFFER.replace(was, becomes)}))
    assert result.verdict == "proven", report.text(result)
    facts = [list(fact) for fact in result.findings[0].facts]
    assert made in result.findings[0].test_source and ["left out", said] in facts, report.text(result)
    assert "arguments" not in [name for name, _ in facts]  # the object was another one from the start: the call did nothing to it


def test_a_field_that_the_change_adds_keeps_no_call_from_the_old_code(make_repo):
    """It can't make an Offer with a note. Each input held one, so not one call was compared, and the break beside it went unseen."""
    now = OFFER.replace("    price: int\n", "    price: int\n    note: str = ''\n").replace("return self.price *", "return 1 + self.price *")
    now = now.replace("    settings: Settings = field(default_factory=Settings)\n    note: str = ''\n", "    settings: Settings = field(default_factory=Settings)\n")
    result = _check(make_repo({"shop.py": OFFER}, {"shop.py": now}))
    assert result.verdict == "proven", report.text(result)
    assert "Offer(price=3, settings=Settings())" in result.findings[0].test_source, result.findings[0].test_source


STAMPED = '''import time
import uuid
from dataclasses import dataclass, field


@dataclass
class Order:
    price: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    made: float = field(default_factory=lambda: float(round(time.time())))


def doubled(order: Order) -> Order:
    return Order(order.price * 2, order.id, order.made)


def stamped(text: str, at: float = time.time()) -> str:
    return f"{text.strip()} {at:.0f}"
'''


@pytest.mark.parametrize("was, becomes, call", [
    ("order.price * 2", "order.price * 3", r"doubled\(Order\(price=.+, id='\w{32}', made=\d{10}\.0\)\)"),
    ("text.strip()", "text", r"stamped\('.+', \d{10}\.\d+\)"),
])
def test_a_default_that_the_clock_gives_hides_no_change_beside_it(make_repo, was, becomes, call):
    """The test names the moment it saw. It left the default out, and another run's clock gives another one: it failed on both versions, and
    the change was left out."""
    result = _check(make_repo({"shop.py": STAMPED}, {"shop.py": STAMPED.replace(was, becomes)}))
    assert result.verdict == "proven", report.text(result)
    finding = result.findings[0]
    assert re.search(call, finding.test_source), finding.test_source
    assert "left out" not in [fact[0] for fact in finding.facts], finding.facts


def test_an_attribute_that_no_object_has_is_a_crash_on_one_made_with_nothing(make_repo):
    now = OFFER + "\n\ndef more(settings: Settings) -> int:\n    return settings.seat + 1\n"
    result = _check(make_repo({"shop.py": OFFER}, {"shop.py": now}))
    assert [finding.call for finding in result.findings] == ["more(Settings())"], report.text(result)


def test_a_default_moved_into_the_code_is_no_change(make_repo):
    was = "def added(item: int, items: list = []) -> list:\n    return items + [item]\n\n\ndef page(items: list, size: int = 2) -> list:\n    return items[:size]\n"
    now = ("from typing import Optional\n\nSIZE = 2\n\n\ndef added(item: int, items: Optional[list] = None) -> list:\n    items = [] if items is None else items\n    return items + [item]\n\n\n"
           "def page(items: list, size: Optional[int] = None) -> list:\n    return items[:SIZE if size is None else size]\n")
    result = _check(make_repo({"shop.py": was}, {"shop.py": now}))
    assert result.verdict == "held" and result.stats.functions == 2, report.text(result)
    assert not result.intended, result.intended  # nor a crash it fixes: no call of the old version passed None


def test_a_call_passes_the_argument_that_the_old_version_had_no_default_for(make_repo):
    # Left out of the call, it would fail on the old version, whatever the change broke
    was = "from typing import List\n\n\ndef total(prices: List[int], off: int) -> int:\n    return sum(prices) - off\n"
    now = was.replace("off: int)", "off: int = 0)").replace("- off", "- off - 1")
    result = _check(make_repo({"shop.py": was}, {"shop.py": now}))
    assert result.verdict == "proven", report.text(result)
    assert result.findings[0].call == "total([1, 2, 3], 0)", result.findings[0].call
