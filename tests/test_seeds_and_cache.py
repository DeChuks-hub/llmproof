"""Inputs taken from the project's tests, and the planted-bug result cache."""

from __future__ import annotations

import sys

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
