"""What a change does around a function's body changes the function: its decorators, its class, what it is made of.

Found on 25 December 2026: of a removed decorator, another base class, an enum's new values and a field's new default, llmproof said "the
change is outside functions, so llmproof couldn't call it", though functions beside them do something else since. Of the inner function of
a decorator it said that no input ran it.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import gitdiff, report
from llmproof.engine import Options, check
from llmproof.targets import find_targets

SHOP = '''import enum
import functools
from dataclasses import dataclass
from typing import List, NamedTuple


def times(n: int):
    def outer(function):
        @functools.wraps(function)
        def inner(*args, **kwargs):
            return function(*args, **kwargs) * n
        return inner
    return outer


class Size(enum.Enum):
    S = 1
    M = 2
    L = 3


class Guest:
    def limit(self) -> int:
        return 1


class Member:
    def limit(self) -> int:
        return 5


class Friend(Member):
    def __init__(self, extra: int):
        self.extra = extra

    def seats(self) -> int:
        return self.limit() + self.extra


@dataclass
class Settings:
    retries: int = 3
    title: str = "shop"


@dataclass
class Order:
    count: int
    settings: Settings


class Point(NamedTuple):
    x: int
    y: int = 0


@times(2)
def price(seats: int) -> int:
    return seats + 1


def weight(size: Size) -> int:
    return size.value * 10


def tries(settings: Settings) -> int:
    return settings.retries * 2


def waits(order: Order) -> int:
    return order.count * order.settings.retries


def scaled(value: int, by: int) -> int:
    return value * by


double = functools.partial(scaled, by=2)
initial = lambda name: name[:1].upper()  # noqa: E731


def plain(names: List[str]) -> int:
    return len(names)
'''

CHANGES = [  # what the change does, the functions it touches, and a call that shows it
    ("@times(2)\n", "", {"price"}, "price("),
    ("* n\n", "* n + 1\n", {"times", "price"}, "price("),
    ("    M = 2\n    L = 3\n", "    M = 3\n    L = 4\n", {"weight"}, "weight(Size."),
    ("class Friend(Member)", "class Friend(Guest)", {"Friend.__init__", "Friend.seats", "Friend.limit"}, "Friend(extra=3).seats()"),
    ("retries: int = 3", "retries: int = 4", {"tries", "waits"}, "tries(Settings())"),
    ("    y: int = 0", "    y: int = 1", {"Point.__new__"}, "Point(3)"),
    ("by=2", "by=3", {"double"}, "double(3)"),
    ("name[:1].upper()", "name[:2].upper()", {"initial"}, "initial('hello')"),
]


def _change(make_repo, was: str, becomes: str):
    assert SHOP.count(was) == 1
    return make_repo({"shop.py": SHOP}, {"shop.py": SHOP.replace(was, becomes)})


@pytest.mark.parametrize("was, becomes, touched, _call", CHANGES)
def test_a_change_around_a_functions_body_is_a_change_of_it(make_repo, was, becomes, touched, _call):
    repo = _change(make_repo, was, becomes)
    base = gitdiff.resolve_base(repo, "HEAD")
    found, notes = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert {t.qualname for t in found} == touched and notes == []
    assert all(t.in_base for t in found)


def test_a_class_that_nothing_beside_it_uses_is_checked_by_the_call_that_makes_it(make_repo):
    code = ("from dataclasses import dataclass\n\n\n@dataclass\nclass Rate:\n    by: int = 1\n\n\n"
            "@dataclass\nclass RateLimit:\n    most: int = 1\n\n\ndef allowed(limit: RateLimit) -> int:\n    return limit.most\n")
    repo = make_repo({"shop.py": code}, {"shop.py": code.replace("= 1", "= 2")})
    base = gitdiff.resolve_base(repo, "HEAD")
    found, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert {t.qualname: t.reason for t in found} == {"allowed": "uses RateLimit, which changed", "Rate.__init__": "makes a Rate, which changed"}


@pytest.mark.parametrize("was, becomes, _touched, call", CHANGES)
def test_what_it_changes_is_proven(make_repo, was, becomes, _touched, call):
    result = check(Options(path=str(_change(make_repo, was, becomes)), python=sys.executable, jobs=2, mutants=False))
    assert result.verdict == "proven", report.text(result)
    assert any(finding.call.startswith(call) for finding in result.findings), [finding.call for finding in result.findings]


@pytest.mark.parametrize("was, becomes", [
    ("    L = 3\n", "    L = 3\n    XL = 4\n"),  # a member more
    ('    title: str = "shop"\n', '    title: str = "shop"\n    quiet: bool = False\n'),  # a field more
    ("    retries: int = 3\n", "    retries: int = 1 + 2\n"),
    ("@times(2)\n", "@times(n=2)\n"),
    ("class Friend(Member)", "class Friend(Member, object)"),
    ("functools.partial(scaled, by=2)", "functools.partial(scaled, **{'by': 2})"),
])
def test_what_comes_to_the_same_is_held(make_repo, was, becomes):
    result = check(Options(path=str(_change(make_repo, was, becomes)), python=sys.executable, jobs=2, mutants=False))
    assert result.verdict == "held" and result.stats.functions, report.text(result)


# ------------------------------------------------ a parameter by another name

REPEATED = "def repeated(s: str, n: int) -> str:\n    return s * n\n"
CUT = "def cut(text: str, start: int = 0, n: int = 3) -> str:\n    return text[start:start + n]\n"
JOINED = "def joined(lst, sep):\n    return sep.join(str(x) for x in lst)\n"
DUE = "def due(order):\n    return order['price'] * order['count']\n"
CART = '''class Cart:
    def __init__(self, size: int = 3):
        self.size = size

    def add(self, n: int) -> int:
        self.size += n
        return self.size
'''


def _checked(make_repo, was: str, becomes: str):
    return check(Options(path=str(make_repo({"shop.py": was}, {"shop.py": becomes})), python=sys.executable, jobs=2, mutants=False))


@pytest.mark.parametrize("was, becomes, renamed, guessed", [
    (REPEATED, "def repeated(text: str, count: int) -> str:\n    return text * (count + 1)\n", {"text": "s", "count": "n"}, False),
    (JOINED, "def joined(items, sep):\n    return sep.join(str(item) for item in items if item)\n", {"items": "lst"}, True),
    (JOINED, "def joined(sep, lst):\n    return sep.join(str(x) for x in lst)\n", {}, False),  # two that changed places
    (JOINED, "def joined(lst, sep, end=''):\n    return sep.join(str(x) for x in lst) + end\n", {}, False),
    (CUT, "def cut(text: str, start: int = 0, *, length: int = 3) -> str:\n    return text[start:start + length]\n", {}, False),
    (CUT, "def cut(text: str, start: int = 0, whole: bool = False) -> str:\n    return text[start:] if whole else text[start:start + 3]\n", {}, False),
    (CUT, "def cut(text: str, start: int, length: int) -> str:\n    return text[start:start + length]\n", {}, False),  # it had a default
    ("def area(width: int) -> int:\n    return width * 2\n", "def area(name: str) -> int:\n    return len(name)\n", {}, False),
    ("def area(width):\n    return width * 2\n", "def area(rows):\n    found = [row.size for row in rows if row]\n    return sum(found)\n", {}, False),
])
def test_a_parameter_that_got_another_name_is_known_by_its_place_and_its_use(make_repo, was, becomes, renamed, guessed):
    repo = make_repo({"shop.py": was}, {"shop.py": becomes})
    base = gitdiff.resolve_base(repo, "HEAD")
    (target,), _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert (target.renamed, target.guessed) == (renamed, guessed)


@pytest.mark.parametrize("was, becomes, call, named", [
    (REPEATED, "def repeated(text: str, count: int) -> str:\n    return text * (count + 1)\n", "repeated('hello', 3)", "`s`, which is `text` now"),
    (CUT, "def cut(text: str, start: int = 0, length: int = 3) -> str:\n    return text[start:start + length + 1]\n", "cut('hello')", "`n`, which is `length` now"),
    (CUT, "def cut(text: str, start: int = 0, length: int = 4) -> str:\n    return text[start:start + length]\n", "cut('hello')", "`n`, which is `length` now"),
    (CUT, "def cut(text: str, first: int = 0, n: int = 3) -> str:\n    return text[first:first + n] if first < 2 else text[first:n]\n", "cut(", "`start`, which is `first` now"),
    (JOINED, "def joined(items, sep):\n    return sep.join(str(item) for item in items if item)\n", "joined([", "`lst`, which is `items` now"),
    (CART, CART.replace("n: int) -> int:\n        self.size += n\n", "count: int) -> int:\n        self.size += count + 1\n"), "Cart().add(", "`n`, which is `count` now"),
    (DUE, "def due(line):\n    return line['price'] * (line['count'] - 1)\n", "due({", "`order`, which is `line` now"),
])
def test_a_change_beside_a_parameters_new_name_is_proven(make_repo, was, becomes, call, named):
    result = _checked(make_repo, was, becomes)
    assert result.verdict == "proven", report.text(result)
    assert any(finding.call.startswith(call) for finding in result.findings), [finding.call for finding in result.findings]
    assert any(f"names {named}" in note for note in result.notes), result.notes


@pytest.mark.parametrize("was, becomes", [
    (REPEATED, "def repeated(text: str, count: int) -> str:\n    return text * count\n"),
    (CUT, "def cut(text: str, start: int = 0, length: int = 3) -> str:\n    end = start + length\n    return text[start:end]\n"),
    (JOINED, "def joined(items, sep):\n    return sep.join([str(item) for item in items])\n"),
    (CART, CART.replace("n: int) -> int:\n        self.size += n\n", "count: int) -> int:\n        self.size = self.size + count\n")),
    (DUE, "def due(line):\n    return line['count'] * line['price']\n"),
])
def test_a_parameters_new_name_alone_is_no_change(make_repo, was, becomes):
    result = _checked(make_repo, was, becomes)
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)
    assert not any("not compared" in note for note in result.notes), result.notes


def test_a_parameter_that_took_anothers_place_is_not_taken_for_it(make_repo):
    """Where no type hint says that the two are the same, and nothing the function gives is as it was, the new one is another thing."""
    result = _checked(make_repo, "def found(user_id):\n    return 'id:' + str(user_id)\n", "def found(email):\n    return 'mail:' + str(email).lower()\n")
    assert result.verdict == "held", report.text(result)
    assert any("not compared" in note and "`user_id`" in note for note in result.notes), result.notes


# ------------------------------------------------ calls that worked and no longer do

CALLS = '''def split(text: str, width: int, start: int = 0) -> str:
    return text[start:start + width]


def middle(text: str, width: int, start: int) -> str:
    return text[start:start + width]


class Tax:
    def __init__(self, rate: int = 5):
        self.rate = rate

    @staticmethod
    def of(price: int) -> int:
        return price // 5

    @property
    def percent(self) -> int:
        return self.rate * 100

    def net(self, price: int) -> int:
        return price - price // self.rate


def _cut(text: str, width: int = 10) -> str:
    return text[:width]


def shown(text: str) -> str:
    return _cut(text, 4)
'''


@pytest.mark.parametrize("was, becomes, note", [
    ("width: int, start: int = 0)", "width: int, start: int)",
     "shop.split: a call that leaves out `start` worked with the old code and raises TypeError now. llmproof found none in your project"),
    ("width: int, start: int = 0)", "width: int, *, start: int = 0)",
     "shop.split: a call that passes `start` by place worked with the old code and raises TypeError now. llmproof found none in your project"),
    ("width: int, start: int = 0)", "width: int, start: int = 0, *, end: str)",
     "shop.split: a call that doesn't pass `end` worked with the old code and raises TypeError now. llmproof found none in your project"),
    ("width: int, start: int = 0) -> str:\n    return text[start:start + width]", "width: int) -> str:\n    return text[0:width]",
     "shop.split: a call that passes `start` worked with the old code and raises TypeError now. llmproof found none in your project"),
    ("width: int, start: int)", "start: int, width: int)",
     "shop.middle: a call that passes its arguments by place now gives `start` what `width` got. llmproof compared the versions on calls that name "
     "them, and found none in your project that it breaks"),
    ("    @staticmethod\n    def of(price", "    def of(self, price",
     "shop.Tax.of: a call on the class itself, `Tax.of(...)`, worked with the old code and needs an object of Tax now. llmproof found none in your project"),
    ("    @property\n", "", "shop.Tax.percent: code that reads `.percent` got its value from the old code, and gets a method now. llmproof found none in your project"),
    ("def _cut(text: str, width: int = 10)", "def _cut(text: str, width: int)", ""),  # nobody else calls a private one
    ("price: int) -> int:\n        return price - price", "price: int, off: int = 0) -> int:\n        return price - off - price", ""),
])
def test_the_calls_that_a_new_signature_refuses_are_named(make_repo, was, becomes, note):
    assert CALLS.count(was) == 1
    result = _checked(make_repo, CALLS, CALLS.replace(was, becomes))
    assert result.verdict == "held", report.text(result)
    said = [one for one in result.notes if "old code" in one or "by place" in one]
    assert said == ([note] if note else [])
