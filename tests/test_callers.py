"""Callers the change forgot: code it never touched that uses a name it took away, or calls a function in a way its new
version no longer takes.

Found on 23 December 2026 by trying 14 such changes on small projects with no test of their own: llmproof held every
one, a dropped import the code still needs and a new required parameter among them, as only the functions a change
edits were called.
"""

from __future__ import annotations

import ast
import sys

import pytest

from llmproof import callers, report, uses
from llmproof.engine import Options, check


def _check(repo, **options):
    given = {"mutants": False, "examples": 20, "jobs": 1, **options}
    return check(Options(path=str(repo), python=sys.executable, **given))


def _found(result) -> list:
    return [(f.kind, f.function, f.file) for f in result.findings]


SLUG = "def slug(s: str) -> str:\n    return s.lower().replace(' ', '-')\n"
KEEP = "def keep(x: int) -> int:\n    return x\n"
HELPERS = SLUG + "\n\n" + KEEP
URL = "def url(title: str) -> str:\n    from helpers import slug\n    return '/p/' + slug(title)\n"
TOP = "from helpers import slug\n\n\ndef url(title: str) -> str:\n    return '/p/' + slug(title)\n"
CART = ("class Cart:\n    def __init__(self, prices: list[int]):\n        self.prices = list(prices)\n\n"
        "    def total(self) -> int:\n        return sum(self.prices)\n")
BILLING = "from cart import Cart\n\n\ndef invoice(cart: Cart) -> str:\n    return f'{cart.total()} due'\n"
ITEM = "from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str\n    price: int = 1\n"
SHOP = "from item import Item\n\n\ndef make(name: str) -> str:\n    item = Item(name)\n    return f'{item.name}: {item.price}'\n"
PRICE = "def price(n: int, vat: int = 0) -> int:\n    return n * 100 + vat\n"
TEXT = ("import os\nimport re\n\n\ndef clean(s: str) -> str:\n    return re.sub(r'\\s+', ' ', s)\n\n\n"
        "def twice(s: str) -> str:\n    return s + s\n")
FORGOTTEN = {
    # a name the change took away: used in a function, through its module, in the file it was in, or with its module
    "in-a-function": ({"helpers.py": HELPERS, "posts.py": URL}, {"helpers.py": KEEP},
                      "posts.url", "posts.py", "helpers.slug, which the change removed"),
    "through-its-module": ({"helpers.py": HELPERS, "posts.py": "import helpers\n\n\ndef url(title: str) -> str:\n"
                                                              "    return '/p/' + helpers.slug(title)\n"},
                           {"helpers.py": KEEP}, "posts.url", "posts.py", "helpers.slug, which the change removed"),
    "import": ({"text.py": TEXT}, {"text.py": TEXT.replace("import re\n", "").replace("s + s", "s * 2")},
               "text.clean", "text.py", "text.re, which the change removed"),
    "same-file": ({"text.py": "def _trim(s: str) -> str:\n    return s.strip()\n\n\n"
                              "def clean(s: str) -> str:\n    return _trim(s).lower()\n"},
                  {"text.py": "def clean(s: str) -> str:\n    return _trim(s).lower()\n"},
                  "text.clean", "text.py", "text._trim, which the change removed"),
    "module": ({"helpers.py": SLUG, "posts.py": URL}, {"helpers.py": None},
               "posts.url", "posts.py", "helpers, which the change removed"),
    "method": ({"cart.py": CART, "billing.py": BILLING}, {"cart.py": CART.replace("def total", "def amount")},
               "billing.invoice", "billing.py", "cart.Cart.total, which the change removed"),
    # a call the new version no longer takes
    "required-parameter": ({"prices.py": PRICE, "orders.py": "from prices import price\n\n\ndef total(n: int) -> int:\n"
                                                             "    return price(n) + 5\n"},
                           {"prices.py": PRICE.replace("vat: int = 0", "vat: int")},
                           "orders.total", "orders.py", "prices.price, whose parameters the change altered"),
    "keyword": ({"prices.py": PRICE, "orders.py": "import prices\n\n\ndef total(n: int) -> int:\n"
                                                  "    return prices.price(n, vat=20)\n"},
                {"prices.py": PRICE.replace("vat", "tax")},
                "orders.total", "orders.py", "prices.price, whose parameters the change altered"),
    "place": ({"prices.py": PRICE, "orders.py": "import prices\n\n\ndef total(n: int) -> int:\n"
                                                "    return prices.price(n, 20)\n"},
              {"prices.py": PRICE.replace("vat: int = 0", "note: str = '', vat: int = 0")},
              "orders.total", "orders.py", "prices.price, whose parameters the change altered"),
    "method-parameter": ({"cart.py": CART, "billing.py": BILLING},
                         {"cart.py": CART.replace("total(self)", "total(self, rate: int)")},
                         "billing.invoice", "billing.py", "cart.Cart.total, whose parameters the change altered"),
    "constructor": ({"cart.py": CART, "shop.py": "from cart import Cart\n\n\ndef total(a: int) -> int:\n"
                                                 "    return Cart([a]).total()\n"},
                    {"cart.py": CART.replace("prices: list[int])", "prices: list[int], owner: str)")},
                    "shop.total", "shop.py", "cart.Cart, whose parameters the change altered"),
    "field": ({"item.py": ITEM, "shop.py": SHOP}, {"item.py": ITEM.replace("price: int = 1", "price: int")},
              "shop.make", "shop.py", "item.Item, whose parameters the change altered"),
    "async": ({"load.py": "def fetch(n: int) -> int:\n    return n + 1\n",
               "use.py": "from load import fetch\n\n\ndef double(n: int) -> int:\n    return fetch(n) * 2\n"},
              {"load.py": "async def fetch(n: int) -> int:\n    return n + 1\n"},
              "use.double", "use.py", "load.fetch, which the change made async"),
    "property": ({"cart.py": CART, "billing.py": BILLING},
                 {"cart.py": CART.replace("    def total", "    @property\n    def total")},
                 "billing.invoice", "billing.py", "cart.Cart.total, which the change made a property"),
}


@pytest.mark.parametrize("case", FORGOTTEN)
def test_a_caller_the_change_forgot_is_proven(make_repo, case):
    files, changes, function, rel, why = FORGOTTEN[case]
    result = _check(make_repo(files, changes))
    assert ("caller", function, rel) in _found(result), (result.stopped, result.notes)
    found = next(f for f in result.findings if f.function == function)
    assert dict(found.facts)["because"].startswith(f"it uses {why}"), found.facts
    assert found.title == "Breaks a caller it didn't update" and result.callers == [function]
    assert function not in result.changed  # nobody changed it


def test_a_method_moved_along_is_proven_where_the_source_says_what_the_object_is(make_repo):
    # 5 is now the note, not the price: nothing raises, and only the annotation says that cart is a Cart
    cart = ("class Cart:\n    def __init__(self):\n        self.price = 0\n\n"
            "    def add(self, price: int) -> None:\n        self.price += price\n")
    order = ("from cart import Cart\n\n\ndef order(n: int) -> int:\n    cart = Cart()\n    cart.add(n)\n    return cart.price\n\n\n"
             "def again(cart: 'Cart | None', n: int) -> int:\n    if cart is None:\n        return 0\n    cart.add(n)\n    return cart.price\n")
    after = cart.replace("self, price: int)", "self, note: int = 0, price: int = 0)")
    result = _check(make_repo({"cart.py": cart, "orders.py": order}, {"cart.py": after}))
    assert _found(result) == [("caller", "orders.order", "orders.py")], (result.stopped, result.notes)
    facts = dict(result.findings[0].facts)
    assert facts["because"] == "it uses cart.Cart.add, whose parameters the change altered (orders.py, line 6)"
    assert facts["used too"] == "orders.py:13"


def test_another_class_that_changed_is_not_blamed_on_the_method_that_is_gone(make_repo):
    # show(x) calls x.total(), and Cart.total is gone. The objects llmproof tries are Orders, whose total gives
    # something else now: that is a finding about Order.total, not about show.
    other = "class Order:\n    def __init__(self, n: int):\n        self.n = n\n\n    def total(self) -> int:\n        return self.n\n"
    show = ("from cart import Cart\nfrom order import Order\n\n\ndef show(x: Order) -> str:\n    return f'{x.total()} due'\n\n\n"
            "def one(price: int) -> Cart:\n    return Cart([price])\n")
    result = _check(make_repo({"cart.py": CART, "order.py": other, "show.py": show},
                              {"cart.py": CART.replace("def total", "def amount"), "order.py": other.replace("return self.n", "return self.n + 1")}))
    assert _found(result) == [("changed", "order.Order.total", "order.py")], (result.stopped, result.notes)


def test_a_module_that_uses_what_the_change_removed_as_it_loads_no_longer_imports(make_repo):
    # and one cause is one finding, however many of your files it stops: the rest are named in it
    files = {"helpers.py": HELPERS, "posts.py": TOP, "feeds.py": TOP.replace("url", "feed"),
             "pages.py": TOP.replace("url", "page"), "menus.py": TOP.replace("url", "menu")}
    result = _check(make_repo(files, {"helpers.py": KEEP}))
    assert _found(result) == [("caller", "feeds", "feeds.py")], (result.stopped, result.notes)
    facts = dict(result.findings[0].facts)
    assert facts["now"].startswith("raises ImportError: cannot import name 'slug' from 'helpers'")
    assert facts["deleted"] == "this change removed slug from helpers.py, but the import still needs it"
    assert facts["used too"] == "menus.py:1, pages.py:1, posts.py:1"
    assert "callers" in report.text(result) and report.from_json(report.to_json(result)).callers == result.callers


HELD = {
    "every-caller-updated": ({"helpers.py": HELPERS, "posts.py": TOP},
                             {"helpers.py": HELPERS.replace("slug", "slugify"), "posts.py": TOP.replace("slug", "slugify")}),
    "does-without-it": ({"helpers.py": HELPERS, "posts.py": "try:\n    from helpers import slug\nexcept ImportError:\n"
                                                            "    slug = str\n\n\n" + KEEP}, {"helpers.py": KEEP}),
    "for-types-only": ({"cart.py": CART + "\n\nclass Old:\n    pass\n",
                        "billing.py": "from __future__ import annotations\n\nfrom typing import TYPE_CHECKING\n\n"
                                      "if TYPE_CHECKING:\n    from cart import Old\n\n\n"
                                      "def name(x: Old) -> str:\n    return 'x'\n"}, {"cart.py": CART}),
    "moved-and-imported-back": ({"helpers.py": HELPERS, "posts.py": TOP},
                                {"slugs.py": SLUG, "helpers.py": "from slugs import slug\n\n\n" + KEEP}),
    "module-became-a-package": ({"helpers.py": HELPERS, "posts.py": TOP},
                                {"helpers.py": None, "helpers/__init__.py": "from .slugs import slug\n", "helpers/slugs.py": SLUG}),
    "optional-parameter": ({"prices.py": PRICE, "orders.py": "from prices import price\n\n\ndef total(n: int) -> int:\n"
                                                            "    return price(n, 5) + price(n, vat=5)\n"},
                           {"prices.py": PRICE.replace("vat: int = 0", "vat: int = 0, *, note: str = ''")}),
    "another-class-has-its-own": ({"cart.py": CART, "report.py": "from cart import Cart\n\n\nclass Report:\n"
                                                                 "    def total(self) -> int:\n        return 3\n\n"
                                                                 "    def show(self) -> int:\n        return self.total()\n"},
                                  {"cart.py": CART.replace("def total", "def amount")}),
}


@pytest.mark.parametrize("case", HELD)
def test_code_the_change_leaves_working_is_no_forgotten_caller(make_repo, case):
    result = _check(make_repo(*HELD[case]))
    assert result.verdict == "held" and not result.findings, result.findings
    assert not any("still uses" in n for n in result.notes), result.notes


def test_a_caller_llmproof_cannot_prove_broken_is_named(make_repo):
    # A script no file imports is never run: importing it would. One whose line no input reaches says so too.
    script = "import pathlib\n\nfrom helpers import slug\n\npathlib.Path('ran.txt').write_text(slug('A B'))\n"
    rare = ("def url(title: str) -> str:\n    if title.count('q') == 977:\n        from helpers import slug as s\n"
            "        return s(title)\n    return title\n")
    repo = make_repo({"helpers.py": HELPERS, "deploy.py": script, "posts.py": rare}, {"helpers.py": KEEP})
    result = _check(repo, search=0)
    assert result.verdict == "held" and not (repo / "ran.txt").exists()
    assert ("deploy.py, line 3, still uses helpers.slug, which the change removed. llmproof didn't run it: no file of "
            "yours imports it, so importing it would run it") in result.notes, result.notes
    assert ("posts.url, line 3, still uses helpers.slug, which the change removed, and no input llmproof tried ran that "
            "line") in result.notes, result.notes


def test_whether_a_call_fits_what_a_function_takes():
    def takes(text: str) -> callers.Takes:
        fn = ast.parse(f"def f({text}): pass").body[0]
        assert isinstance(fn, ast.FunctionDef)
        return callers.takes(fn.args)

    def fits(params: str, given: str):
        call = ast.parse(f"f({given})", mode="eval").body
        assert isinstance(call, ast.Call)
        return callers.fits(takes(params), call)

    assert fits("a, b=1", "1") and fits("a, b=1", "1, 2") and fits("a, b=1", "a=1") and fits("*a, **k", "1, 2, x=3")
    assert fits("a, b=1", "") is False and fits("a, b=1", "1, 2, 3") is False and fits("a, b=1", "1, a=2") is False
    assert fits("a, *, b", "1") is False and fits("a, *, b", "1, b=2") and fits("a, *, b", "1, 2") is False
    assert fits("a, /", "a=1") is False and fits("a", "1, c=2") is False
    assert fits("a, b", "*x") is None and fits("a, b", "1, **x") is None  # how many, the source doesn't say


def test_what_a_file_uses_says_how_it_calls_it_and_whether_it_can_do_without(tmp_path):
    (tmp_path / "a.py").write_text(
        "import shop\nfrom shop import total as t\n\nif TYPE_CHECKING:\n    from shop import rate\n\n\n"
        "def f(cart, x):\n    try:\n        return t(1, k=2)\n    except TypeError:\n        return cart.pay(x)\n\n\n"
        "async def g(cart):\n    await shop.total(3)\n    return [cart.pay for _ in 'ab']\n", encoding="utf-8")
    found = uses.users(tmp_path, ["shop.total", "shop.rate"], ["a.py"], {"pay": ["shop.Cart.pay"]})
    said = [(use.line, use.name, use.function, use.sure, use.guarded, use.call is not None, use.awaited) for use in found]
    assert said == [
        (2, "shop.total", "", True, False, False, False),
        (10, "shop.total", "f", True, True, True, False),
        (12, "shop.Cart.pay", "f", False, False, True, False),
        (16, "shop.total", "g", True, False, True, True),
        (17, "shop.Cart.pay", "g", False, False, False, False)]
