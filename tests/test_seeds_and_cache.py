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
