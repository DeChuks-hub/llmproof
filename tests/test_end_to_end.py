"""End to end: llmproof on small git repositories, through the entry points users run."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from conftest import git
from llmproof import cli, demo, engine, report
from llmproof.engine import Options, check


def _snapshot(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes()
            for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}


@pytest.fixture(scope="module")
def demo_run(tmp_path_factory):
    repo = demo.make_project(tmp_path_factory.mktemp("demo"))
    before = _snapshot(repo)
    result = check(Options(path=str(repo), python=sys.executable, examples=120, intent=demo.TASK, jobs=1))
    return repo, before, result


def test_llmproof_leaves_your_files_alone(demo_run):
    repo, before, _ = demo_run
    after = _snapshot(repo)
    assert {k: after[k] for k in before} == before  # nothing it did not write was changed
    new = set(after) - set(before)
    assert new and all(k.startswith(".llmproof/") for k in new)  # its own folder only: not even a .pyc
    assert ".llmproof/cache/mutants.json" in new  # planted-bug results, reused by the next run


def test_the_demo_finds_the_regression_the_crash_and_the_weak_tests(demo_run):
    _, _, result = demo_run
    found = {(f.kind, f.function.rsplit(".", 1)[1]) for f in result.findings}
    assert {("changed", "bulk_price"), ("crash", "average_order"), ("cant-fail", "apply_discount")} <= found
    assert any(kind == "weak-tests" for kind, _ in found)
    assert result.verdict == "proven"
    bulk = next(f for f in result.findings if f.kind == "changed" and f.function.endswith("bulk_price"))
    assert bulk.call == "bulk_price(2.5, 10)"
    assert (bulk.expected, bulk.actual) == ("returned 22.5", "returned 25.0")
    assert bulk.suspect == {"file": "shop/pricing.py", "line": 16, "code": "if quantity > 10:"}


def test_the_change_the_task_asked_for_is_listed_not_counted(demo_run):
    _, _, result = demo_run
    assert [i["function"] for i in result.intended] == ["shop.pricing.apply_discount"]
    assert not any(f.kind == "changed" and f.function.endswith("apply_discount") for f in result.findings)


def test_a_new_test_that_passes_on_the_old_code_is_named_and_replaced(demo_run):
    _, _, result = demo_run
    finding = next(f for f in result.findings if f.kind == "cant-fail")
    assert dict(finding.facts)["your test"] == "tests/test_pricing.py::test_apply_discount_accepts_percentages"
    assert finding.call == "apply_discount(2.5, 20.0)"  # 20 comes from the intent: "like 20 for 20%"
    assert "assert apply_discount(2.5, 20.0) == 2.0" in finding.test_source


def test_every_finding_is_a_test_that_does_what_the_report_says(demo_run):
    repo, _, result = demo_run
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for finding in result.findings:
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", finding.test_file],
                             cwd=str(repo), capture_output=True, text=True, env=env)
        must_fail = finding.kind in ("changed", "crash", "contract")
        assert run.returncode == (1 if must_fail else 0), (finding.test_file, run.stdout[-600:])


def test_a_refactor_that_keeps_behaviour_reports_nothing(make_repo):
    old = 'def greet(name: str, excited: bool = False) -> str:\n    end = "!" if excited else "."\n    return "Hello, " + name + end\n'
    new = 'def greet(name: str, excited: bool = False) -> str:\n    return f"Hello, {name}{\'!\' if excited else \'.\'}"\n'
    repo = make_repo({"greet.py": old}, {"greet.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=80, mutants=False))
    assert result.verdict == "held" and result.stats.inputs > 0
    assert not (repo / ".llmproof" / "findings").exists()  # only the history line behind `llmproof stats`


def test_two_files_with_the_same_module_name_are_checked_separately(make_repo):
    # Found on a real repository: four folders each held a migrate_vendor_traces.py.
    repo = make_repo({"scripts/tool.py": "def f(x: int) -> int:\n    return x + 1\n",
                      "tools/tool.py": "def f(x: int) -> int:\n    return x * 2\n"},
                     {"scripts/tool.py": "def f(x: int) -> int:\n    return x + 2\n",
                      "tools/tool.py": "def f(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert result.stats.functions == 2
    assert [(f.kind, f.file) for f in result.findings] == [("changed", "scripts/tool.py")]


FEE = "def fee(amount: int) -> int:\n    return amount // 10\n"
FEE_CHANGED = "def fee(amount: int) -> int:\n    return amount // 10 + 1\n"


def test_a_new_parameter_with_a_default_is_compared_on_calls_that_leave_it_out(make_repo):
    # Found on a real repository: AI changes often add an optional parameter.
    same = "def fee(amount: int, rush: bool = False) -> int:\n    return amount // 10 + (5 if rush else 0)\n"
    broken = "def fee(amount: int, rush: bool = False) -> int:\n    return amount // 10 + (5 if rush else 1)\n"
    kept = check(Options(path=str(make_repo({"fees.py": FEE}, {"fees.py": same}, name="same")),
                         python=sys.executable, examples=40, mutants=False))
    assert kept.verdict == "held" and kept.stats.functions == 1
    assert any("leave the new parameter(s) rush at their defaults" in n for n in kept.notes)
    changed = check(Options(path=str(make_repo({"fees.py": FEE}, {"fees.py": broken}, name="broken")),
                            python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.call) for f in changed.findings] == [("changed", "fee(3)")]  # rush left at its default


def test_a_difference_whose_test_does_not_fail_as_claimed_is_left_out_and_said_why(make_repo, monkeypatch):
    # A finding is kept only once its test fails on your code and passes on the old code. One that doesn't was
    # dropped without a word, and so a CI run under --isolate said nothing of why it proved nothing.
    from llmproof import engine

    monkeypatch.setattr(engine._Run, "_run_tests", lambda self, rels, extra, old=False: {rel: ("passed", "") for rel in rels})
    result = check(Options(path=str(make_repo({"fees.py": FEE}, {"fees.py": FEE_CHANGED})), python=sys.executable,
                           examples=20, mutants=False))
    assert result.verdict == "held" and result.stats.dropped == 1, result.notes
    assert any("left out a difference llmproof saw, as the test that shows it passed on your code and passed on " in n
               for n in result.notes), result.notes


def test_a_test_file_that_said_nothing_is_missing_with_what_pytest_said():
    # "missing on your code" told no one why a proof was left out (Windows CI, under --isolate)
    from llmproof import engine

    class Run:
        findings_dir, scope, wrote, inner = Path("."), (), {}, {}
        ws = types.SimpleNamespace(file=lambda stem, data: Path(f"{stem}.json"))
        _side = engine._Run._side

        def _home(self, old, *inner):
            return {}

        def _pytest_outcomes(self, rels, extra, folder, said=None):
            assert extra == {"LLMPROOF_HOME": "home.json"}  # where it finds your project's files
            said.append(engine._telling_line("collecting\nE   ModuleNotFoundError: No module named 'shop'\n1 error\n"))
            return {"b.py::test_b": {"outcome": "passed"}}

    assert engine._Run._run_tests(Run(), ["a.py", "b.py"], {}) == {
        "a.py": ("missing", "ModuleNotFoundError: No module named 'shop'"), "b.py": ("passed", "")}
    assert engine._telling_line("C:\\py\\python.exe: No module named pytest\n") == "C:\\py\\python.exe: No module named pytest"
    assert engine._telling_line("Traceback:\nPermissionError: [WinError 5] Access is denied\n  hint\n") == \
        "PermissionError: [WinError 5] Access is denied"
    assert engine._telling_line("") == ""


def test_where_two_outcomes_read_alike_what_differs_in_the_arguments_is_said():
    from llmproof import engine

    params = [{"name": "items"}, {"name": "load"}]
    kept = {"k": "ok", "r": {"v": None}, "m": {"0": {"l": [{"v": 1}]}, "1": {"calls": [1, []]}}}
    lost = {"k": "ok", "r": {"v": None}, "m": {"0": {"l": []}, "1": {"calls": [1, []]}}}
    assert engine._describe_pair(kept, lost, params) == ("returned None and left items as [1]",
                                                         "returned None and left items as []")
    assert engine._describe_pair(kept, dict(lost, m={}), None) == (
        "returned None and left argument 1 as [1] after calling argument 2 once", "returned None")
    assert engine._describe_pair(kept, {"k": "ok", "r": {"v": 2}}, params) == ("returned None", "returned 2")


def _object(**held) -> dict:
    return {"o": ["shop", "Cart", {"d": [[{"v": name}, value] for name, value in held.items()]}]}


NUMBERS = {"l": [{"v": n} for n in range(100, 140)]}


@pytest.mark.parametrize("mine, theirs, before, now", [
    (_object(items={"l": [{"v": 1}]}, owner={"v": "ann"}), _object(items={"l": []}, owner={"v": "ann"}), "self.items as [1]", "self.items as []"),
    (_object(size={"v": 2}, total={"v": 3}), _object(size={"v": 2}), "self.total as 3", "no self.total"),
    (_object(cart=_object(size={"v": 2})), _object(cart=_object(size={"v": 3})), "self.cart.size as 2", "self.cart.size as 3"),
    ({"dc": ["shop", "Cart", {"size": {"v": 2}, "off": {"v": 0}}]}, {"dc": ["shop", "Cart", {"size": {"v": 2}, "off": {"v": 1}}]},
     "self.off as 0", "self.off as 1"),
    (_object(a={"v": 1}, b={"v": 1}, c={"v": 1}, d={"v": 1}), _object(a={"v": 2}, b={"v": 2}, c={"v": 2}, d={"v": 2}),
     "self.a as 1 and self.b as 1 (2 more differ)", "self.a as 2 and self.b as 2 (2 more differ)"),
    (_object(size={"v": 2}), {"o": ["shop", "Basket", {"d": []}]}, "self as <Cart object>", "self as <Basket object>"),
    ({"l": [{"v": 1}]}, {"o": ["shop", "Cart", {"trunc": "dict"}]}, "self as [1]", "self as <Cart object>"),
    (NUMBERS, {"l": [*NUMBERS["l"][:-1], {"v": 0}]}, "self as ...", "self as ..."),
], ids=["an attribute", "one that only one version sets", "one of an object it holds", "a dataclass", "more than two", "another class",
        "one known in part", "far into a list"])
def test_of_an_argument_left_otherwise_what_differs_is_said(mine, theirs, before, now):
    # "left self as <Cart object>" stood there for both versions, and of a long list its first items, which were the same
    from llmproof import engine

    was, became = engine._describe_pair(*({"k": "ok", "r": {"v": None}, "m": {"0": state}} for state in (mine, theirs)), [{"name": "self"}])
    assert was != became and was.startswith(f"returned None and left {before}") and became.startswith(f"returned None and left {now}"), (was, became)
    assert before.endswith("...") or was == f"returned None and left {before}"


def test_a_finding_on_a_method_says_what_the_object_was_and_what_became_of_it(make_repo):
    base = ("class Cart:\n    def __init__(self, items: list[int]) -> None:\n        self.items, self.adds = list(items), 0\n\n"
            "    def add(self, item: int) -> None:\n        self.items.append(item)\n        self.adds += 1\n")
    repo = make_repo({"cart.py": base}, {"cart.py": base.replace("append(item)", "insert(0, item)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1, mutants=False))
    found, = result.findings
    facts = dict(found.facts)
    assert re.fullmatch(r"Cart\(items=\[.*\]\)\.add\(.+\)", found.call) and facts["input"] == found.call, found.call
    assert re.fullmatch(r"returned None and left self\.items as \[.+\]", facts["before"]) and facts["before"] != facts["now"], facts
    assert (found.expected, found.actual) == (facts["before"], facts["now"])


def test_a_new_parameter_before_kwargs_is_compared_too(make_repo):
    # **kwargs is a parameter llmproof fills now (from your tests' calls): one added before it is no longer at the
    # end, yet each value reaches the old version by its name, so the versions are still compared
    base = "def fee(amount: int, **extra) -> int:\n    return amount // 10\n"
    broken = "def fee(amount: int, rush: bool = False, **extra) -> int:\n    return amount // 10 + (5 if rush else 1)\n"
    changed = check(Options(path=str(make_repo({"fees.py": base}, {"fees.py": broken})), python=sys.executable,
                            examples=40, mutants=False))
    assert [(f.kind, f.call) for f in changed.findings] == [("changed", "fee(3)")], changed.notes


def _param(name, kind="POSITIONAL_OR_KEYWORD", default=None):
    return {"name": name, "kind": kind, "default": default}


def test_versions_are_compared_where_each_value_still_reaches_the_same_parameter():
    from llmproof import engine

    comparable, alike = engine._Run._comparable, engine._Run._laid_alike
    kwargs, star = _param("options", "VAR_KEYWORD", {"d": []}), _param("items", "VAR_POSITIONAL", {"t": []})
    rows = [[{"v": 1}, {"v": 0}, {"d": []}], [{"v": 1}, {"v": 5}, {"d": []}]]
    added = {"params": [_param("a"), _param("b", default={"v": 0}), kwargs], "inputs": rows}
    assert comparable({"params": [_param("a"), kwargs]}, added) == [0]  # b left at its default
    assert not alike({"params": [_param("a"), kwargs]}, added) and alike({"params": [_param("a")]}, added)
    # added before one passed by place: each value goes by its parameter's name, as a caller's f(1, 2) would now give b the 2
    before = [_param("a"), _param("c", default={"v": 0})]
    after = [_param("a"), _param("b", default={"v": 0}), _param("c", default={"v": 0})]
    assert comparable({"params": before}, {"params": after, "inputs": rows}) == [0]
    only = [_param(p["name"], "POSITIONAL_ONLY", p["default"]) for p in after]
    assert comparable({"params": before}, {"params": only, "inputs": rows}) is None  # which no call can pass by name
    # dropped, with a default: the old version is called with it
    assert comparable({"params": [_param("a"), _param("verbose", default={"v": False})]},
                      {"params": [_param("a")], "inputs": [[{"v": 1}]]}) == [0]
    assert comparable({"params": [_param("a"), _param("needed")]}, {"params": [_param("a")], "inputs": [[{"v": 1}]]}) \
        is None  # the old version needs a value the new one never takes
    assert comparable({"params": [_param("a"), _param("b")]},
                      {"params": [_param("b"), _param("a")], "inputs": [[{"v": 1}, {"v": 2}]]}) == [0]  # swapped: by name, too
    assert comparable({"params": [_param("a"), _param("items")]},
                      {"params": [_param("a"), star], "inputs": [[{"v": 1}, {"t": []}]]}) is None  # now *items
    assert comparable({"params": [_param("a")]},
                      {"params": [_param("a"), _param("b")], "inputs": [[{"v": 1}, {"v": 2}]]}) is None  # no default


SPREAD_TOTAL = """def total(*amounts, **options):
    rate = options.get("rate", 1)
    return sum(amounts) * rate
"""
SPREAD_TESTS = "from money import total\n\n\ndef test_total():\n    assert total(1, 2, 3) > 0\n    assert total(5, rate=2) > 0\n"


def test_a_function_that_takes_args_and_kwargs_is_called_as_your_tests_call_it(make_repo):
    # From SWE-bench (sympy-22714 and others): a function that takes only *args and **kwargs was called as total()
    # alone, so a change on three amounts went unseen
    changed = SPREAD_TOTAL.replace("return sum(amounts) * rate",
                                   "return sum(amounts) * rate + (1 if len(amounts) > 2 else 0)")
    repo = make_repo({"money.py": SPREAD_TOTAL, "test_money.py": SPREAD_TESTS}, {"money.py": changed})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    found = [(f.kind, f.call) for f in result.findings if f.kind == "changed"]
    assert found == [("changed", "total(1, 2, 3)")], (found, result.notes)
    proof = next(f for f in result.findings if f.kind == "changed")
    assert "total(1, 2, 3)" in proof.test_source


CLASSES = """class Shape:
    sides = 0


class Square(Shape):
    sides = 4


class Triangle(Shape):
    sides = 3


def corners(kind: type[Shape]) -> int:
    return kind.sides
"""


def test_a_function_that_takes_a_class_is_called_with_your_classes(make_repo):
    # type[Shape] was "cannot make values", so the function went unchecked
    repo = make_repo({"shapes.py": CLASSES}, {"shapes.py": CLASSES.replace("return kind.sides",
                                                                          "return kind.sides if kind.sides != 3 else 4")})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = [(f.kind, f.call) for f in result.findings]
    assert found == [("changed", "corners(Triangle)")], (found, result.notes)
    proof = result.findings[0]
    assert "from shapes import Triangle, corners" in proof.test_source or "import Triangle" in proof.test_source, \
        proof.test_source


CALLBACKS = """from typing import Callable


def apply_all(items: list[int], func: Callable[[int], int]) -> list[int]:
    return [func(item) for item in items]
"""


def test_a_function_that_takes_a_function_is_called_with_lambdas(make_repo):
    # Callable was "cannot make values", so a function that takes a key, a callback or a hook went unchecked
    repo = make_repo({"calls.py": CALLBACKS}, {"calls.py": CALLBACKS.replace("for item in items]",
                                                                            "for item in items if item]")})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = [(f.kind, f.call) for f in result.findings]
    # the change, and a law the old code kept: done twice, as once (the new code drops the zeros it made)
    assert {kind for kind, _ in found} == {"changed", "law"} and all("lambda" in call for _, call in found), \
        (found, result.notes)
    assert all("lambda" in f.test_source for f in result.findings)


RETRY = """from typing import Callable


def fetch(load: Callable[[], str], attempts: int = 3) -> str:
    for attempt in range(attempts):
        try:
            return load()
        except RuntimeError:
            if attempt == attempts - 1:
                raise
    return ""
"""


def test_a_retry_loop_that_gives_up_early_is_caught_by_the_calls_its_callback_got(make_repo):
    # Both versions raise the same error when the callback keeps failing; only how often they called it differs
    early = RETRY.replace("if attempt == attempts - 1:", "if attempt >= attempts - 2:")
    result = check(Options(path=str(make_repo({"net.py": RETRY}, {"net.py": early})), python=sys.executable,
                           examples=30, jobs=1, mutants=False))
    found = [f for f in result.findings if f.kind == "changed"]
    assert found, ([(f.kind, f.call) for f in result.findings], result.notes)
    assert any("call_count" in f.test_source and "pytest.raises(RuntimeError)" in f.test_source and
               "after calling load 3 times" in f.test_source for f in found), [f.test_source for f in found]


def test_each_changed_line_maps_to_the_lines_of_the_statement_a_call_would_report():
    source = (
        "def total(items, rate=1):\n"           # 1: the signature runs when the function is defined
        "    \"\"\"Add them up.\"\"\"\n"     # 2: a docstring runs nothing
        "    try:\n"                            # 3: nor does try:
        "        value = sum(\n"                # 4: a statement of three lines
        "            items)\n"                  # 5
        "    except TypeError as error:\n"      # 6: an except's header
        "        raise ValueError(error)\n"     # 7
        "    if value > 10 and \\\n"            # 8: an if's header, on two lines
        "            rate:\n"                   # 9
        "        value *= rate\n"               # 10
        "    else:\n"                           # 11: else: runs nothing
        "        value += 1\n"                  # 12
        "    # a comment\n"                     # 13
        "    return value\n")                   # 14
    fn = ast.parse(source).body[0]
    assert engine._regions(fn, set(range(1, 15))) == {4: (4, 5), 5: (4, 5), 6: (6, 6), 7: (7, 7), 8: (8, 9),
                                                     9: (8, 9), 10: (10, 10), 12: (12, 12), 14: (14, 14)}


LUCKY = """def label(amount: int) -> str:
    if str(amount)[::-1] == "8675309":
        return "lucky"
    return "plain"
"""


def test_a_changed_line_no_input_ran_is_said_so_the_held_verdict_is_read_for_what_it_is(make_repo):
    # Only 9035768 reaches the changed line, and nothing llmproof makes is that number: the check held, but it tried
    # nothing there, and said nothing about it until now
    result = check(Options(path=str(make_repo({"shop.py": LUCKY}, {"shop.py": LUCKY.replace('"lucky"', '"LUCKY"')})),
                           python=sys.executable, examples=30, jobs=1, mutants=False))
    assert not result.findings and result.stats.unreached == 1, ([f.kind for f in result.findings], result.notes)
    assert any(n.startswith("no input llmproof tried ran 1 changed line, so the check says nothing about it: "
                            "shop.label, line 3 (return \"LUCKY\")") for n in result.notes), result.notes
    # Where every changed line ran, nothing is said
    reached = check(Options(path=str(make_repo({"shop.py": LUCKY}, {"shop.py": LUCKY.replace('"plain"', '"PLAIN"')}, "other")),
                            python=sys.executable, examples=30, jobs=1, mutants=False))
    assert reached.stats.unreached == 0 and not any("no input llmproof tried" in n for n in reached.notes)


VIP = """def label(code: str, amount: int) -> str:
    if amount >= 1000 and code.startswith("vip-"):
        return "vip"
    return "normal"
"""


def test_a_changed_line_the_first_inputs_missed_is_searched_for_and_the_change_there_proven(make_repo):
    # Only an amount of 1000 or more with a code that starts "vip-" runs the changed line. llmproof's first inputs never
    # had both; nudged towards the numbers and texts the code compares with, inputs that ran the function do.
    changed = {"shop.py": VIP.replace('"vip"\n', '"VIP"\n')}
    result = check(Options(path=str(make_repo({"shop.py": VIP}, changed)), python=sys.executable, examples=10, jobs=1,
                           mutants=False))
    assert [f.kind for f in result.findings] == ["changed"] and result.stats.searched == 1, result.notes
    assert result.stats.search_goals == 1 and 0 < result.stats.search_tries <= 400 and result.stats.search_skipped == 0
    assert result.stats.unreached == 0 and any(n.startswith("llmproof's search found inputs for 1 changed line its "
                                                            "first inputs never ran") for n in result.notes)
    unsearched = check(Options(path=str(make_repo({"shop.py": VIP}, changed, "other")), python=sys.executable,
                               examples=10, jobs=1, mutants=False, search=0))
    assert not unsearched.findings and unsearched.stats.unreached == 1 and unsearched.stats.searched == 0
    assert unsearched.stats.search_goals == unsearched.stats.search_tries == unsearched.stats.search_skipped == 0


COUPON_SHOP = """from coupons import is_valid


def total(order: dict, *extras: int, fee: int = 0) -> int:
    items = [*order["items"], *extras]
    if is_valid(order.get("coupon")):
        return sum(items) + fee - 5
    return sum(items) + fee
"""
COUPONS = """import zlib

_CODES = {"SPRING" + "-" + str(6 * 4)}  # made when it runs: written nowhere
_SUMS = {zlib.crc32(code.encode()) for code in _CODES}


def is_valid(code):
    return zlib.crc32(str(code).encode()) in _SUMS
"""
COUPON_TEST = """from types import MappingProxyType

from coupons import _CODES
from shop import total


def test_a_valid_coupon_takes_money_off():
    order = {"coupon": next(iter(_CODES)), "items": [10, 20]}
    assert total(order, 30, fee=1) < 61


def test_a_read_only_order_adds_up_too():
    assert total(MappingProxyType({"items": [1, 2]})) == 3
"""


def test_a_changed_line_only_a_call_in_your_tests_runs_is_run_on_both_versions_and_the_change_proven(make_repo):
    # The coupon is made at run time and compared by its checksum, so neither llmproof's inputs nor its search can know it (one the
    # code compares as it is, llmproof hears: _shapes.py), and the test that passes
    # one writes no call out for llmproof to read. Recorded as the test runs, its call is an input like any other: its
    # values go by name, since the function's code lists fee before extras, and its signature after.
    files = {"shop.py": COUPON_SHOP, "coupons.py": COUPONS, "test_shop.py": COUPON_TEST}
    changed = {"shop.py": COUPON_SHOP.replace("- 5", "- 6")}
    result = check(Options(path=str(make_repo(files, changed)), python=sys.executable, examples=10, jobs=1))
    assert "changed" in [f.kind for f in result.findings] and result.stats.captured == 1, result.notes
    assert result.stats.unreached == 0 and any(n.startswith("llmproof ran 1 call your tests make") for n in result.notes)
    assert "SPRING-24" in next(f for f in result.findings if f.kind == "changed").test_source
    assert result.stats.unwritten == {"mappingproxy": 1}  # a call llmproof could not write down to run again
    unrecorded = check(Options(path=str(make_repo(files, changed, "other")), python=sys.executable, examples=10,
                               jobs=1, test_calls=0))
    assert "changed" not in [f.kind for f in unrecorded.findings] and unrecorded.stats.unreached == 1
    assert unrecorded.stats.captured == 0


PRICES = """def price(amount: int) -> int:
    return amount * 2
"""
SHOP_FILES = {
    "shop/__init__.py": "",
    "shop/prices.py": PRICES,
    "shop/labels.py": "from shop.prices import price\n\n\ndef label(amount: int) -> str:\n"
                      "    return f\"{price(amount)} EUR\"\n",
    "tests/test_prices.py": "from shop.prices import price\n\n\ndef test_a_price_is_positive():\n"
                            "    assert price(3) > 0\n",
    "tests/test_labels.py": "from shop.labels import label\n\n\ndef test_a_label_shows_the_doubled_amount():\n"
                            "    assert label(3) == \"6 EUR\"\n",
    "tests/test_misc.py": "def test_nothing_of_the_shop():\n    assert 1 + 1 == 2\n",
}


def test_a_test_the_change_breaks_in_a_file_the_check_was_not_given_is_found_and_proven(make_repo):
    # As on SWE-bench, where the check ran only the fix's own test files: the test that catches the change is in
    # another file, which imports neither the changed module nor its function, beside the changed package.
    changed = {"shop/prices.py": PRICES.replace("* 2", "* 3")}
    given = ["tests/test_prices.py"]
    result = check(Options(path=str(make_repo(SHOP_FILES, changed)), python=sys.executable, examples=10, jobs=1,
                           tests=given))
    broken = [f for f in result.findings if f.kind == "breaks"]
    assert [f.call for f in broken] == ["tests/test_labels.py::test_a_label_shows_the_doubled_amount"], result.notes
    assert result.stats.related == 2 and any(n.startswith("llmproof also ran 2 other test files") for n in result.notes)
    where = dict(broken[0].facts)["found in"]
    assert where.startswith("tests/test_labels.py, file ")
    assert where.endswith(" of the 2 other test files llmproof ran (see --related-tests)")
    unswept = check(Options(path=str(make_repo(SHOP_FILES, changed, "other")), python=sys.executable, examples=10,
                            jobs=1, tests=given, related_tests=0))
    assert "breaks" not in [f.kind for f in unswept.findings] and unswept.stats.related == 0


QUALITY = """from glob import glob
from os import walk
from os.path import dirname, join

SHOP = join(dirname(__file__), "..", "shop")


def test_no_file_ends_with_a_blank_line():
    for folder, _, _ in walk(SHOP):
        for name in glob(join(folder, "*.py")):
            with open(name, encoding="utf-8") as f:
                assert not f.read().endswith("\\n\\n"), "File ends with more than 1 newline: " + name
"""


def _lf_repo(root: Path, files: dict, changes: dict) -> Path:
    """make_repo's repository, every file with plain line ends on every system, as git stores it."""
    root.mkdir()
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    for args in (("init", "-q"), ("config", "core.autocrlf", "false"), ("add", "."), ("commit", "-q", "-m", "base")):
        git(root, *args)
    for rel, text in changes.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    return root


def test_a_test_that_reads_your_files_runs_on_the_old_files_too_and_proves_what_the_change_broke(tmp_path):
    # SWE-bench, 22 December: sympy-13877's and sympy-20801's wrong patches end a file with a blank line, which sympy's
    # test_code_quality.py::test_files fails on. The old code ran with the changed modules swapped back as they were
    # imported, and the files on disk stayed new, so the test failed on the old code too and proved nothing.
    files = {**SHOP_FILES, "tests/test_quality.py": QUALITY, ".gitignore": "shop/_built.py\n"}
    # as there, a change of code (one that behaves the same: a comment alone changes no function to check) and a
    # blank line at the end of the file
    changed = {"shop/prices.py": PRICES.replace("* 2", "* 2 if amount else 0") + "\n"}
    result = check(Options(path=str(_lf_repo(tmp_path / "repo", files, changed)), python=sys.executable, examples=10,
                           jobs=1, tests=["tests/test_prices.py"]))
    broken = [f for f in result.findings if f.kind == "breaks"]
    assert [f.call for f in broken] == ["tests/test_quality.py::test_no_file_ends_with_a_blank_line"], result.notes
    facts = dict(broken[0].facts)
    assert "shop" in facts["on your code"] and "prices.py" in facts["on your code"]
    assert facts["on the old code"].endswith("in a copy of it, as the test reads your files")
    assert result.stats.related_files[0] == "tests/test_quality.py"  # the first of your other test files
    # a file the change didn't make (one git ignores, which no copy of a commit holds) proves nothing about the change
    junk = {"shop/prices.py": PRICES.replace("* 2", "* 2 if amount else 0"), "shop/_built.py": "X = 1\n\n"}
    ignored = check(Options(path=str(_lf_repo(tmp_path / "other", files, junk)), python=sys.executable, examples=10,
                            jobs=1, tests=["tests/test_prices.py"]))
    assert "breaks" not in [f.kind for f in ignored.findings], ignored.notes
    # left out, and why: a failure that names no file the change made can't be proof in a copy of the old commit, so
    # the test never runs there; on the old code, with your files as they are (the ignored one too), it fails as it
    # does on yours: in your folder, it already fails, whatever the change
    nodeid = "tests/test_quality.py::test_no_file_ends_with_a_blank_line"
    assert ignored.stats.left_out == {nodeid: engine.FAILS_ON_OLD}, ignored.stats.left_out
    assert f"1 of your other tests already fails; llmproof left it out ({nodeid})" in ignored.notes, ignored.notes


# A test file that reads your files too, first by name, whose 11 tests fail on both versions, naming no file
LISTING = QUALITY.split("\n\ndef ")[0] + """


def _empty():
    found = 0
    for folder, _, _ in walk(SHOP):
        for name in glob(join(folder, "*.py")):
            with open(name, encoding="utf-8") as f:
                found += f.read() == ""
    return found
""" + "".join(f"\n\ndef test_a_listing_{n:02}():\n    assert _empty() == 7\n" for n in range(11))


def test_a_test_that_reads_your_files_is_proven_past_more_such_tests_that_fail_whatever_the_change(tmp_path):
    # SWE-bench, run 51189064722: sympy's test_args.py reads your files too, and about 110 of its tests fail on both
    # versions there. They came first by name, and took all 10 places in the copy of the old commit, so
    # test_code_quality.py::test_files, which three wrong patches break, ran only on the old code with the new files on
    # disk, failed there too, and was left out as already failing. Only a failure that names a file the change made
    # can be proof in the copy: those take the places now.
    files = {**SHOP_FILES, "tests/test_quality.py": QUALITY, "tests/test_a_listing.py": LISTING}
    changed = {"shop/prices.py": PRICES.replace("* 2", "* 2 if amount else 0") + "\n"}
    result = check(Options(path=str(_lf_repo(tmp_path / "repo", files, changed)), python=sys.executable, examples=10,
                           jobs=1, tests=["tests/test_prices.py"]))
    assert result.stats.related_files[:2] == ["tests/test_a_listing.py", "tests/test_quality.py"]
    broken = [f.call for f in result.findings if f.kind == "breaks"]
    assert broken == ["tests/test_quality.py::test_no_file_ends_with_a_blank_line"], result.stats.left_out
    assert result.stats.left_out == {f"tests/test_a_listing.py::test_a_listing_{n:02}": engine.FAILS_ON_OLD
                                     for n in range(11)}, result.stats.left_out


PROLOG = """def prepend(lines: list, prolog: str) -> list:
    if prolog:
        return [prolog, *lines]
    return lines
"""
PARSER = """from prolog import prepend


class Config:
    rst_prolog = ".. |psf| replace:: Python Software Foundation"


class Parser:
    def __init__(self):
        self.config = Config()

    def decorate(self, lines):
        return prepend(lines, self.config.rst_prolog)
"""


def test_a_change_in_a_function_handed_a_setting_the_intent_names_is_asked_for(make_repo):
    # SWE-bench sphinx-11445: the issue named the rst_prolog setting, and the accepted fix changed prepend_prolog,
    # which a parser hands it to. Named only in prose ("the prolog"), the setting asks for nothing.
    files = {"prolog.py": PROLOG, "parser.py": PARSER}
    changed = {"prolog.py": PROLOG.replace("[prolog, *lines]", "[prolog, '', *lines]")}
    intent = "Using rst_prolog removes the first heading of a document: keep the heading."
    asked = check(Options(path=str(make_repo(files, changed)), python=sys.executable, examples=20, jobs=1,
                          mutants=False, intent=intent))
    assert "changed" not in [f.kind for f in asked.findings], asked.notes
    assert [(i["via"], i["setting"]) for i in asked.intended][:1] == [("Parser.decorate", "rst_prolog")]
    shown = report.text(asked)
    assert "(Parser.decorate hands it rst_prolog, which the intent names)" in shown
    unnamed = check(Options(path=str(make_repo(files, changed, "other")), python=sys.executable, examples=20, jobs=1,
                            mutants=False, intent="Using the prolog removes the first heading: keep the heading."))
    assert "changed" in [f.kind for f in unnamed.findings] and not unnamed.intended


CART = """class Cart:
    def __init__(self, owner: str):
        self.owner = owner
        self.items = []

    def add(self, price: int) -> "Cart":
        self.items.append(price)
        return self


def total(cart: Cart) -> int:
    if cart.owner.startswith("staff-") and len(cart.items) >= 2:
        return sum(cart.items) * 9 // 10
    return sum(cart.items)
"""
CART_TEST = """from cart import Cart, total


def test_staff_pay_less_for_two_things():
    assert total(Cart("staff-ada").add(10).add(20)) < 30
"""


def test_an_object_a_test_built_step_by_step_is_made_again_from_its_state_and_the_change_proven(make_repo):
    # llmproof makes a Cart by calling Cart(owner), so its carts are empty: only one a test filled runs the changed
    # line. Its state written down, the proof makes it as pickle does, and runs on both versions as written.
    changed = {"cart.py": CART.replace("* 9 // 10", "* 8 // 10")}
    result = check(Options(path=str(make_repo({"cart.py": CART, "test_cart.py": CART_TEST}, changed)),
                           python=sys.executable, examples=10, jobs=1))
    proof = next(f for f in result.findings if f.kind == "changed").test_source
    assert result.stats.captured == 1 and result.stats.unwritten == {}, result.notes
    assert "total(_restored(Cart, {'items': [10, 20], 'owner': 'staff-ada'})) == 27" in proof
    assert "def _restored(cls, state, *made_with):" in proof


AMOUNT = """class Amount:
    __slots__ = ("cents", "currency")

    def __new__(cls, cents: int):
        made = super().__new__(cls)
        made.cents, made.currency = cents, "EUR"
        return made

    def __getnewargs__(self):
        return (self.cents,)

    def __getstate__(self):
        return {"currency": self.currency}

    def __setstate__(self, state):
        self.currency = state["currency"]

    def __eq__(self, other):
        return isinstance(other, Amount) and (self.cents, self.currency) == (other.cents, other.currency)

    __hash__ = None

    def converted(self, currency: str) -> "Amount":
        made = Amount(self.cents)
        made.currency = currency
        return made


def fee(amount: Amount) -> int:
    if amount.currency == "USD":
        return amount.cents // 50
    return amount.cents // 100
"""
AMOUNT_TEST = """from money import Amount, fee


def test_a_dollar_fee_is_charged():
    assert fee(Amount(1000).converted("USD")) > 10
"""


def test_an_object_made_with_arguments_and_given_state_is_made_again_as_pickle_makes_it_and_the_change_proven(make_repo):
    # Python's own __reduce_ex__ pickles sympy's Float so: Float.__new__ is given its digits, then its precision is
    # state. Such objects were left out, and every call that passed one (SWE-bench run 50817209567, sympy-20801:
    # "Float 639"). llmproof's own
    # amounts, made by calling Amount, are all in euros: only the one the test converted runs the changed line.
    changed = {"money.py": AMOUNT.replace("cents // 50", "cents // 40")}
    result = check(Options(path=str(make_repo({"money.py": AMOUNT, "test_money.py": AMOUNT_TEST}, changed)),
                           python=sys.executable, examples=10, jobs=1))
    proof = next(f for f in result.findings if f.kind == "changed").test_source
    assert result.stats.captured == 1 and result.stats.unwritten == {}, result.notes
    assert "fee(_restored(Amount, {'currency': 'USD'}, 1000)) == 20" in proof


READING = """class Reading:
    def __init__(self, digits: str):
        self.digits, self.precision = digits, 15

    def __reduce_ex__(self, protocol):  # as older sympy pickles a Float: a call of its class, then its state
        return type(self), (self.digits,), {"precision": self.precision}

    def __eq__(self, other):
        return isinstance(other, Reading) and vars(self) == vars(other)

    __hash__ = None

    def finer(self) -> "Reading":
        made = Reading(self.digits)
        made.precision = 53
        return made


def shown(reading: Reading) -> int:
    if reading.precision > 15:
        return len(reading.digits) * 3
    return len(reading.digits)
"""
READING_TEST = """from gauge import Reading, shown


def test_a_finer_reading_shows_more():
    assert shown(Reading("1.5").finer()) > 3
"""


def test_an_object_made_by_a_call_and_given_state_is_made_again_so_and_the_change_proven(make_repo):
    # older sympy's own __reduce_ex__ pickles a Float so: Float(digits), then its precision as state. Only __new__
    # given arguments was written down, and sympy-20801's calls to Float.__eq__ were still left out (SWE-bench run
    # 50826071042: "Float 414"). llmproof's own readings, made by calling Reading, all have a precision of 15.
    changed = {"gauge.py": READING.replace("* 3", "* 2")}
    result = check(Options(path=str(make_repo({"gauge.py": READING, "test_gauge.py": READING_TEST}, changed)),
                           python=sys.executable, examples=10, jobs=1))
    proof = next(f for f in result.findings if f.kind == "changed").test_source
    assert result.stats.captured == 1 and result.stats.unwritten == {}, result.notes
    assert "shown(_given_state(Reading('1.5'), {'precision': 53})) == 9" in proof
    assert "def _given_state(obj, state):" in proof and "_restored" not in proof


TAGS = """_MADE = {}


class Tag:
    def __new__(cls, name: str, level: int = 0):  # one object for each name and level, as sympy keeps one Symbol
        made = _MADE.get((name, level))
        if made is None:
            made = _MADE[(name, level)] = super().__new__(cls)
            made.name, made.level = name, level
        return made

    def __reduce_ex__(self, protocol):  # as older sympy pickles a Symbol: a call with its name, then its level
        return type(self), (self.name,), {"level": self.level}


def shown(tag: Tag) -> str:
    return f"{tag.name}:{tag.level}"
"""
TAGS_TEST = """from tags import Tag, shown


def test_a_tag_is_shown_with_its_level():
    assert shown(Tag("x", 2)) == "x:2"
    assert Tag("x").level == 0
"""


def test_recording_a_call_never_changes_an_object_your_test_holds(make_repo):
    # SWE-bench run 50857832228, sympy-19346's fix: made again to record a call, Symbol('x') was the x the test held,
    # and the state set on it broke it; test_dict and test_set failed under llmproof alone, were left out, and the
    # functions they test were reported untested. Tag("x", 2) is pickled as a call of Tag("x"), which is this x.
    changed = {"tags.py": TAGS.replace('return f"{tag.name}:{tag.level}"',
                                       'return f"{tag.name}:{tag.level}" if tag.level < 9 else tag.name')}
    result = check(Options(path=str(make_repo({"tags.py": TAGS, "test_tags.py": TAGS_TEST}, changed)),
                           python=sys.executable, examples=10, jobs=1))
    assert not any("already fail" in note for note in result.notes), result.notes
    assert result.stats.captured == 0 and "Tag" in result.stats.unwritten, (result.stats.unwritten, result.notes)


def test_a_proof_runs_on_the_old_code_even_where_a_plugin_imported_yours_first(make_repo, monkeypatch):
    # pytest loads plugins before any conftest.py, and astropy's import astropy: the run of astropy-14508's proof on
    # the old code ran the new code, which failed it as yours does, and the proof was left out
    price = "def price(amount: int) -> int:\n    return amount * 2\n"
    repo = make_repo({"shop.py": price, "preload.py": "import shop  # noqa: F401\n"},
                     {"shop.py": price.replace("amount * 2", "amount * 2 + (amount > 10)")})
    monkeypatch.setenv("PYTHONPATH", str(repo))
    monkeypatch.setenv("PYTEST_PLUGINS", "preload")
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1, mutants=False))
    assert [f.kind for f in result.findings] == ["changed"], (result.stats.dropped, result.notes)


FILL = "def fill(items: list) -> None:\n    items.append(1)\n"
FILL_CHANGED = "def fill(items: list) -> None:\n    items.append(2)\n"


def test_a_function_that_leaves_its_first_argument_changed_differently_is_proven(make_repo):
    # Found while testing render.py (G4): the proof checked the argument through `obj`, a method's object, which a
    # plain function's test never makes. It failed on the old code too, so the change went unproven.
    result = check(Options(path=str(make_repo({"cart.py": FILL}, {"cart.py": FILL_CHANGED})), python=sys.executable,
                           examples=40, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "cart.fill")], result.notes
    assert "assert items == [" in result.findings[0].test_source and "obj" not in result.findings[0].test_source


TOTAL = "def total(prices: list[int], discount: int) -> int:\n    return sum(prices) - discount\n"
TOTAL_CHANGED = ("def total(prices: list[int], discount: int) -> int:\n    if len(prices) > 5:\n"
                 "        return sum(prices) - discount + 1\n    return sum(prices) - discount\n")


def test_a_breaking_input_is_shrunk_to_a_simpler_one_that_still_breaks(make_repo):
    # G4: no test ran shrinking's replay of simpler inputs on both versions. Only a list of six or more prices shows
    # this change, and the first one llmproof finds is longer: shrunk, it is shorter and still shows the change, and
    # its proof still fails on the new code and passes on the old.
    found = []
    for shrink in (False, True):
        repo = make_repo({"cart.py": TOTAL}, {"cart.py": TOTAL_CHANGED}, name=f"shrink-{shrink}")
        result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, shrink=shrink))
        assert [(f.kind, f.function) for f in result.findings] == [("changed", "cart.total")], result.notes
        found.append(result.findings[0])
    first, shrunk = found
    assert 5 < len(shrunk.row[0]["l"]) < len(first.row[0]["l"]), (first.call, shrunk.call)
    assert shrunk.checked.startswith("fails on your code (2 fresh runs), passes on"), shrunk.checked


def test_a_finding_that_depends_on_the_machine_says_so(make_repo):
    code = "import os\n\n\ndef sep() -> str:\n    return '\\\\' if os.name == 'nt' else '/'\n"
    repo = make_repo({"paths.py": "def sep() -> str:\n    return '/'\n"}, {"paths.py": code})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    if result.findings:  # on Windows the new code differs from the old; elsewhere it does not
        facts = dict(result.findings[0].facts)
        assert facts["depends on"].startswith("os.name: this test pins what the code does on")
        assert "@pytest.mark.skipif(sys.platform != " in result.findings[0].test_source


def test_the_next_run_starts_with_only_the_tests_that_reached_the_change(make_repo):
    # From the llmshift run: 174 of 758 tests reached the changed files, but 33 of its 34 test files did,
    # so the map has to be kept test by test: here one file holds a test that reaches the change and one that doesn't.
    tests = ("from calc import double\nfrom other import same\n\n\n"
             "def test_double():\n    assert double(2) == 4\n\n\ndef test_same():\n    assert same(3) == 3\n")
    files = {"calc.py": "def double(x: int) -> int:\n    return x * 2\n",
             "other.py": "def same(x: int) -> int:\n    return x\n", "test_both.py": tests}
    repo = make_repo(files, {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    options = Options(path=str(repo), python=sys.executable, examples=5, jobs=1, fresh=True)  # a real second run
    first, again = check(options), check(options)
    assert not any("last time" in note for note in first.notes)  # no map yet: the whole suite ran
    assert any(note.startswith("traced 1 of 2 tests: the ones that reached the changed files") for note in again.notes)
    assert (again.stats.mutants, again.stats.killed) == (first.stats.mutants, first.stats.killed)
    kept = json.loads((repo / ".llmproof" / "cache" / "reach.json").read_text(encoding="utf-8"))
    assert sorted(kept["tests"]["test_both.py"]["tests"]) == ["test_both.py::test_double", "test_both.py::test_same"]
    (repo / "test_both.py").write_text(tests + "\n\ndef test_more():\n    assert double(1) == 2\n", encoding="utf-8")
    third = check(options)  # an edited test file runs whole, and the map learns its new test
    assert not any("traced" in note for note in third.notes) and third.stats.killed >= first.stats.killed


def test_a_function_copied_into_another_file_hides_no_test_that_runs_the_change(make_repo):
    # From llmproof's review of itself: its pytest plugin runs as a copy, so each of its functions is in two files,
    # and Python counts two functions as equal when their code and first line are, whatever their files. The copy
    # ran first, and the line recorder took the changed function for it: "no test runs this line", for a line a test
    # ran, and the test was not counted as reaching the changed file. A vendored copy of a module does the same.
    new = "def double(x: int) -> int:\n    return x + x\n"
    test = ("from calc import double\nfrom copied import double as copied_double\n\n\n"
            "def test_double():\n    assert copied_double(2) == double(2) == 4\n")
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "copied.py": new,
                      "test_calc.py": test}, {"calc.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    tried = [p for p in result.planted if p["verdict"] in ("caught", "survived")]
    assert tried and all(p["tests"] == 1 for p in tried) and any(p["verdict"] == "caught" for p in tried), tried
    kept = json.loads((repo / ".llmproof" / "cache" / "reach.json").read_text(encoding="utf-8"))
    assert {"calc.py", "copied.py"} <= set(kept["tests"]["test_calc.py"]["tests"]["test_calc.py::test_double"])


TURN_OLD = "def price(cost: int, n: int) -> int:\n    return cost * n\n"
TURN_NEW = ("def price(cost: int, n: int) -> int:\n    if n >= 10 and cost > 0:\n        return cost * n - n\n"
            "    return cost * n\n")
TURN_TESTS = {
    "test_price.py": "from calc import price\n\n\ndef test_price():\n    assert price(2, 1) == 2\n",
    "test_data.py": ("import json\nfrom pathlib import Path\n\nfrom calc import price\n\n\ndef test_from_data():\n"
                     "    n = json.loads((Path(__file__).parent / 'data.json').read_text(encoding='utf-8'))['n']\n"
                     "    assert price(3, n) == 3 * n\n"),
    "test_process.py": ("import subprocess\nimport sys\n\nfrom calc import price\n\n\ndef test_with_a_process():\n"
                        "    subprocess.run([sys.executable, '--version'], check=True, capture_output=True)\n"
                        "    assert price(1, 1) == 1\n"),
    "data.json": '{"n": 2}',
}
TURN_ADDED = "from calc import price\n\n\ndef test_bulk():\n    assert price(1, 10) == 0\n"


def _turn(make_repo, monkeypatch, name: str):
    """A repository after the first check of a change, and a list each later check adds what its baseline ran."""
    repo = make_repo({"calc.py": TURN_OLD, **TURN_TESTS}, {"calc.py": TURN_NEW}, name=name)
    ran: list = []
    traced = engine._Run._traced
    monkeypatch.setattr(engine._Run, "_traced", lambda self, args, env, spec, chosen: (
        ran.append(sorted(chosen or ["(every test)"])), traced(self, args, env, spec, chosen))[1])
    options = Options(path=str(repo), python=sys.executable, examples=10, jobs=1, session=False)
    check(options)  # the first turn: no map of what reaches what yet, so every test runs, and is kept
    ran.clear()
    return repo, options, ran


def _verdicts(result) -> list:
    return sorted((p["line"], p["op"], p["verdict"], p["tests"]) for p in result.planted)


def test_a_turn_that_only_adds_a_test_runs_only_that_test_and_reaches_the_same_verdicts(make_repo, monkeypatch):
    # The hook checks the change each time the agent stops, and the agent's next turn often only adds the test
    # llmproof gave it. Then the other tests' results and the planted bugs' verdicts still hold: only the new test
    # runs, in the baseline and against each bug it could catch, and the verdicts are the ones a check without
    # anything kept from the last one reaches.
    repo, options, ran = _turn(make_repo, monkeypatch, "added")
    (repo / "test_bulk.py").write_text(TURN_ADDED, encoding="utf-8")
    turn = check(options)
    assert ran == [["test_bulk.py", "test_process.py::test_with_a_process"]]  # it started a process: it runs again
    assert any(note.startswith("reused the results of 2 tests from the last check") for note in turn.notes)
    assert turn.stats.cached > 0 and any(p["verdict"] == "caught" for p in turn.planted)
    for name in ("turn.json", "mutants.json"):
        (repo / ".llmproof" / "cache" / name).unlink()
    afresh = check(options)
    assert _verdicts(turn) == _verdicts(afresh) and [f.kind for f in turn.findings] == [f.kind for f in afresh.findings]


def test_a_turn_reuses_nothing_a_change_could_have_moved(make_repo, monkeypatch):
    repo, options, ran = _turn(make_repo, monkeypatch, "moved")
    (repo / "data.json").write_text('{"n": 4}', encoding="utf-8")  # a file a test read while it ran
    check(options)
    assert ran[-1] == ["test_data.py::test_from_data", "test_process.py::test_with_a_process"]
    (repo / "calc.py").write_text(TURN_NEW + "\n\nEXTRA = 1\n", encoding="utf-8")  # your code: nothing holds
    changed = check(options)
    assert len(ran[-1]) == 3 and not any("from the last check" in note for note in changed.notes)
    check(options)
    (repo / "conftest.py").write_text("import pytest\n", encoding="utf-8")  # the tests' configuration: nothing holds
    configured = check(options)
    assert not any("from the last check" in note for note in configured.notes)


def test_a_data_file_your_code_reads_once_makes_every_test_that_used_it_run_again(make_repo, monkeypatch):
    # A loader that keeps what it read (lru_cache) opens the file in the first test that calls it, and a module that reads
    # one as it loads opens it before any test runs: the results of the other tests that use it hold no longer either.
    rates = ("import json\nfrom functools import lru_cache\nfrom pathlib import Path\n\nHERE = Path(__file__).parent\n"
             "BASE = json.loads((HERE / 'base.json').read_text())\n\n\n@lru_cache\ndef table() -> dict:\n"
             "    return json.loads((HERE / 'rates.json').read_text())\n\n\ndef rate(name: str) -> int:\n"
             "    return table()[name] + BASE['more']\n")
    tests = {f"test_{name}.py": f"from rates import rate\n\n\ndef test_{name}():\n    assert rate('{name}') == {value}\n"
             for name, value in (("a", 1), ("b", 2))}
    repo = make_repo({"calc.py": TURN_OLD, "test_price.py": TURN_TESTS["test_price.py"], "rates.py": rates, **tests,
                      "rates.json": '{"a": 1, "b": 2}', "base.json": '{"more": 0}'}, {"calc.py": TURN_NEW})
    options, ran, traced = Options(path=str(repo), python=sys.executable, examples=10, jobs=1, session=False), [], engine._Run._traced
    monkeypatch.setattr(engine._Run, "_traced", lambda self, args, env, spec, chosen: (
        ran.append(sorted(chosen or ["(every test)"])), traced(self, args, env, spec, chosen))[1])
    assert not [f for f in check(options).findings if f.kind == "breaks"]
    (repo / "rates.json").write_text('{"a": 1, "b": 3}', encoding="utf-8")
    found = [f.call for f in check(options).findings if f.kind == "breaks"]
    assert ran[-1] == ["test_a.py::test_a", "test_b.py::test_b"] and found == ["test_b.py::test_b"], (ran[-1], found)
    (repo / "base.json").write_text('{"more": 1}', encoding="utf-8")
    check(options)
    assert ran[-1] == ["(every test)"] or len(ran[-1]) == 3, ran[-1]


def test_a_turn_cache_that_git_tracks_is_never_trusted(make_repo, monkeypatch):
    # Like the planted-bug cache: a commit could plant results there, so a check would skip tests and bugs.
    repo, options, ran = _turn(make_repo, monkeypatch, "tracked")
    options.base = git(repo, "rev-parse", "HEAD").strip()  # the same base after the commit below: only git's say
    check(options)
    ran.clear()
    git(repo, "add", "-f", ".llmproof/cache/turn.json")
    git(repo, "commit", "-q", "-m", "a cache that should not be here")
    again = check(options)
    assert not any("from the last check" in note for note in again.notes) and again.stats.cached == 0
    assert ran == [["(every test)"]]


def test_idle_workers_share_one_planted_bugs_tests_and_agree_with_one_worker(make_repo):
    # With one planted bug left and three workers, its six tests run as three chunks side by side.
    tests = {f"test_bump_{i}.py": f"from calc import bump\n\n\ndef test_bump_{i}():\n    assert bump({i}) > {i}\n"
             for i in range(5)}
    tests["test_bump_exact.py"] = "from calc import bump\n\n\ndef test_bump_exact():\n    assert bump(1) == 2\n"
    verdicts = []
    for jobs in (3, 1):
        repo = make_repo({"calc.py": "def bump(x: int) -> int:\n    return x\n", **tests},
                         {"calc.py": "def bump(x: int) -> int:\n    return x + 1\n"}, name=f"jobs{jobs}")
        result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=jobs, max_mutants=1))
        verdicts.append((result.stats.mutants, result.stats.killed, result.stats.survived))
    assert verdicts[0] == verdicts[1] == (1, 1, 0)  # x + 2: only test_bump_exact catches it


def test_planted_bugs_share_a_switched_module_and_agree_with_a_process_each(make_repo, monkeypatch):
    test = "from calc import price\n\n\ndef test_price():\n    assert price(2, 1) == 2\n"
    old = "def price(cost: int, n: int) -> int:\n    return cost * n\n"
    new = ("def price(cost: int, n: int) -> int:\n    if n >= 10 and cost > 0:\n        return cost * n - n\n"
           "    return cost * n\n")
    alone, shared, runs = [], [], []
    replay_bug, switch_sessions = engine._Run._replay_bug, engine._Run._switch_sessions
    monkeypatch.setattr(engine._Run, "_replay_bug", lambda self, m: alone.append(m.id) or replay_bug(self, m))
    monkeypatch.setattr(engine._Run, "_switch_sessions",  # a copy: the verdicts of the runs that follow join it
                        lambda self, *args: shared.append(dict(switch_sessions(self, *args))) or dict(shared[-1]))
    for switched in (True, False):
        if not switched:
            monkeypatch.setattr(engine.mutate, "switch", lambda text, mutants: (text, []))
        repo = make_repo({"calc.py": old, "test_calc.py": test}, {"calc.py": new}, name=f"switched{switched}")
        result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=2))
        s = result.stats
        runs.append(((s.mutants, s.killed, s.survived, s.skipped), [(f.kind, f.call) for f in result.findings]))
        if switched:
            assert s.mutants >= 6 and alone == []  # no planted bug needed a process of its own to replay
            assert len(shared[0]) == s.killed >= 2  # and every one caught was caught in a shared session
    assert runs[0] == runs[1] and len(alone) == runs[1][0][0] and shared[1] == {}


# 11 planted bugs, of which test_price catches 2 (not (...), and -> or); 3 change nothing, and 3 are on a line no test
# runs. The other 3 run test_price in a run of their own, in about 3 s of the 20 s it has, and survive.
PRICE_TEST = "from calc import price\n\n\ndef test_price():\n    assert price(2, 1) == 2\n"
PRICE_OLD = "def price(cost: int, n: int) -> int:\n    return cost * n\n"
PRICE_NEW = ("def price(cost: int, n: int) -> int:\n    if n >= 10 and cost > 0:\n        return cost * n - n\n"
             "    return cost * n\n")


def _own_run(cmd, env) -> str:
    """The planted bug a run of its own is for (its replacement file), or "" for any other run."""
    if "-x" not in cmd or "LLMPROOF_SWITCH" in env or "LLMPROOF_TEST_LIMITS" not in env:
        return ""
    return json.loads(Path(env["LLMPROOF_MUTANT"]).read_text(encoding="utf-8"))["replacement"]


@pytest.mark.parametrize("how", ["timed out", "ended by its watchdog"])
def test_a_planted_bugs_run_that_hangs_once_runs_again_with_twice_the_time_before_it_counts_as_caught(
        make_repo, monkeypatch, how):
    # A full local run of these tests, on a busy machine, counted 5 of these planted bugs caught: the 3 that survive
    # took their runs past the 20 s they had, and a run that hangs counted as caught, as a test the bug made hang.
    # Each run here hangs the first time: by its time limit, or by the watchdog that ends a test that runs too long.
    first: dict = {}
    real = engine.sandbox.run

    def slow_once(cmd, cwd, env, timeout):
        bug = _own_run(cmd, env)
        if bug and bug not in first:
            first[bug] = timeout
            return engine.sandbox.Run(None if how == "timed out" else 1, "", timeout)  # no record of any test
        return real(cmd, cwd, env, timeout)

    monkeypatch.setattr(engine.sandbox, "run", slow_once)
    monkeypatch.setattr(engine.mutate, "switch", lambda text, mutants: (text, []))  # each bug in a run of its own
    repo = make_repo({"calc.py": PRICE_OLD, "test_calc.py": PRICE_TEST}, {"calc.py": PRICE_NEW})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=2))
    s = result.stats
    assert (s.mutants, s.killed, s.survived, s.skipped) == (11, 2, 6, 3), result.planted
    assert len(first) == 5  # each bug a test runs hung once, and its second run decided it


def test_a_planted_bugs_run_that_hangs_again_with_twice_the_time_counts_as_caught(make_repo, monkeypatch):
    # A bug that makes a test hang still counts as caught: your tests did not let it through
    runs: dict = {}
    real = engine.sandbox.run

    def always_slow(cmd, cwd, env, timeout):
        bug = _own_run(cmd, env)
        if bug:
            limits = json.loads(Path(env["LLMPROOF_TEST_LIMITS"]).read_text(encoding="utf-8"))
            runs.setdefault(bug, []).append((timeout, limits["test_calc.py::test_price"]))
            return engine.sandbox.Run(None, "", timeout)
        return real(cmd, cwd, env, timeout)

    monkeypatch.setattr(engine.sandbox, "run", always_slow)
    monkeypatch.setattr(engine.mutate, "switch", lambda text, mutants: (text, []))
    repo = make_repo({"calc.py": PRICE_OLD, "test_calc.py": PRICE_TEST}, {"calc.py": PRICE_NEW})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=2))
    s = result.stats
    assert (s.mutants, s.killed, s.survived, s.skipped) == (11, 5, 3, 3), result.planted
    assert len(runs) == 5 and all(len(r) == 2 for r in runs.values()), runs
    assert all(again == (2 * once[0], 2 * once[1]) for once, again in runs.values()), runs  # twice the time


def test_a_planted_bug_that_hung_a_shared_session_runs_on_its_own_with_twice_the_time(make_repo, monkeypatch):
    # A shared session counted a test that ran past its limit as a hang the bug caused, and so the bug as caught.
    # Here a session says a bug it saw survive hung: its own run, with twice the time, says it survives.
    hung: list = []
    own: dict = {}
    real = engine.sandbox.run

    def one_hang(cmd, cwd, env, timeout):
        run = real(cmd, cwd, env, timeout)
        if "LLMPROOF_SWITCH" in env and not hung:
            progress = Path(json.loads(Path(env["LLMPROOF_SWITCH"]).read_text(encoding="utf-8"))["progress"])
            done = json.loads(progress.read_text(encoding="utf-8"))
            survivor = next((i for i, status in done.items() if status == "survived"), None)
            if survivor is not None:
                hung.append(survivor)
                del done[survivor]
                progress.write_text(json.dumps(dict(done, hung=survivor)), encoding="utf-8")
        elif _own_run(cmd, env):
            own[_own_run(cmd, env)] = timeout
        return run

    monkeypatch.setattr(engine.sandbox, "run", one_hang)
    repo = make_repo({"calc.py": PRICE_OLD, "test_calc.py": PRICE_TEST}, {"calc.py": PRICE_NEW})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=2))
    s = result.stats
    assert hung, "no shared session saw a bug survive"
    assert (s.mutants, s.killed, s.survived, s.skipped) == (11, 2, 6, 3), result.planted
    assert sorted(own.values())[-1] == 2 * sorted(own.values())[0], own  # the bug that "hung" had twice the time


def test_tests_are_split_into_groups_of_about_the_same_time():
    groups = engine._split_tests(["a", "b", "c", "d"], {"a": 3.0, "b": 1.0, "c": 1.0, "d": 1.0}, 2)
    assert groups == [["a"], ["b", "c", "d"]]
    assert engine._split_tests(["a"], {}, 4) == [["a"]]


def test_a_budget_also_ends_a_planted_bugs_own_run_and_leaves_the_bug_unchecked(make_repo, monkeypatch):
    # From llmshift, with the hook's settings: two planted bugs started their own runs just before the 60 s budget
    # ran out, and the check took 100 s. An own run now ends with the budget, and its bug is left unchecked: never
    # counted as caught, the way a run that ends because a test hung is.
    import time

    tests = ("import time\n\nfrom calc import scale\n\n\ndef test_a():\n    time.sleep(2.5)\n    assert scale(1) > 0\n\n\n"
             "def test_b():\n    time.sleep(2.5)\n    assert scale(2) > 0\n")
    repo = make_repo({"calc.py": "def scale(x: int) -> int:\n    return x * 2\n", "test_calc.py": tests},
                     {"calc.py": "def scale(x: int) -> int:\n    return x * 3\n"})
    monkeypatch.setattr(engine.mutate, "switch", lambda text, mutants: (text, []))  # no shared session: own runs only
    spent = []
    run_mutants = engine._Run._run_mutants

    def with_a_deadline(self, mutants, suite):
        self.deadline = time.monotonic() + 1.5  # what is left of the budget when the planted bugs' runs start
        started = time.monotonic()
        try:
            return run_mutants(self, mutants, suite)
        finally:
            spent.append(time.monotonic() - started)

    monkeypatch.setattr(engine._Run, "_run_mutants", with_a_deadline)
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, max_mutants=1, session=False))
    assert [p["verdict"] for p in result.planted] == ["unchecked"], result.planted
    assert spent and spent[0] < 1.5 + 3.0, spent  # its tests needed 5 s
    assert any("budget ran out" in note for note in result.notes), result.notes


def test_a_budget_stops_the_search_and_says_what_was_left(make_repo):
    # "Keep searching until 30 s or 5 proofs": a budget already spent leaves every planted bug unchecked.
    test = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": test},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, budget=0.01))
    assert result.stats.mutants and result.stats.unchecked == result.stats.mutants
    assert any(note.endswith("left unchecked: the 0.01s budget ran out (--budget)") for note in result.notes)
    assert "left unchecked" in report.summary(result)


# Recall, idea 1 (the owner's step 3, 15 November): a test of yours that passes on the old code and fails on the
# change is proof in itself. It is checked as every proof is: twice in fresh processes on each side, and only for
# tests the change didn't write or edit.

DOUBLE = "def double(x: int) -> int:\n    return x * 2\n"
DOUBLE_BROKEN = "def double(x: int) -> int:\n    return x * 2 + 1\n"
DOUBLE_TEST = "from calc import double\n\n\ndef test_double():\n    assert double(3) == 6\n"


def test_a_change_that_breaks_one_of_your_tests_is_proven_by_that_test(make_repo):
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": DOUBLE_TEST}, {"calc.py": DOUBLE_BROKEN})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    broken = [f for f in result.findings if f.kind == "breaks"]
    assert len(broken) == 1, [(f.kind, f.call) for f in result.findings]
    f = broken[0]
    assert (f.call, f.function, f.title) == ("test_calc.py::test_double", "calc.double",
                                             "Your change breaks one of your tests")
    assert f.command == "python -m pytest test_calc.py::test_double" and f.test_file == "test_calc.py"
    assert f.checked.startswith("fails on your code (2 fresh runs), passes on ") and "(2 fresh runs)" in f.checked
    assert "assert 7 == 6" in f.actual and f.expected.startswith("passes, as on ")
    assert not any("already fail" in note for note in result.notes)  # it didn't fail before the change
    assert result.findings[0].kind == "breaks"  # the strongest proof comes first


def test_a_test_that_fails_before_the_change_too_proves_nothing(make_repo):
    tests = DOUBLE_TEST + "\n\ndef test_wrong():\n    assert double(2) == 99\n"  # wrong on both versions
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": tests}, {"calc.py": DOUBLE_BROKEN})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_calc.py::test_double"]
    assert "1 of your tests already fails; llmproof left it out (test_calc.py::test_wrong)" in result.notes
    assert result.stats.left_out == {"test_calc.py::test_wrong": "fails on the old code too"}  # the report says why


# A change that only adds functions: llmproof copied the old commit out only to run changed functions it already had,
# so a test of yours that a new one breaks had nothing to run on there, and was left out. Found on SWE-bench: both
# sympy-19346 patches add ReprPrinter._print_set and _print_dict, which the printer finds by name, and each of their
# failing tests was left out with "llmproof had no old version of the changed code to run it on" (run 51189064722).
SHOW = """class Printer:
    def show(self, value) -> str:
        method = getattr(self, "_show_" + type(value).__name__, None)
        return method(value) if method else repr(value)
"""
SHOW_TEST = 'from printer import Printer\n\n\ndef test_a_set_shows_as_python_shows_it():\n    assert Printer().show({1}) == "{1}"\n'


def test_a_test_broken_by_a_change_that_only_adds_a_function_is_run_on_the_old_code_and_proves_it(make_repo):
    added = SHOW + '\n    def _show_set(self, value) -> str:\n        return "set(" + repr(sorted(value)) + ")"\n'
    repo = make_repo({"printer.py": SHOW, "test_printer.py": SHOW_TEST}, {"printer.py": added})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == \
        ["test_printer.py::test_a_set_shows_as_python_shows_it"], (result.stats.left_out, result.notes)
    assert result.stats.left_out == {} and not any("left it out" in n for n in result.notes), result.notes


# A package whose __init__ imports the changed module, and a pytest plugin of its own that your settings load: pytest
# puts your addopts before llmproof's options, so the plugin imports your code before llmproof can swap any of it.
# Found on SWE-bench: scikit-learn's setup.cfg has "-p sklearn.tests.random_seed" in addopts.
EARLY = {"shop/__init__.py": "from shop.calc import double\n", "shop/calc.py": DOUBLE,
         "shop/seed.py": "import shop  # noqa: F401, as sklearn's random_seed plugin imports sklearn\n",
         "pytest.ini": "[pytest]\naddopts = -p shop.seed\n",
         "test_calc.py": "from shop.calc import double\n\n\ndef test_double():\n    assert double(3) == 6\n"}


def test_a_test_the_change_breaks_runs_on_the_old_code_when_your_settings_load_a_plugin_that_imports_your_code(
        make_repo):
    repo = make_repo(EARLY, {"shop/calc.py": DOUBLE_BROKEN})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_calc.py::test_double"], result.notes
    assert not any("already fail" in note for note in result.notes), result.notes


def test_planted_bugs_are_in_place_when_your_settings_load_a_plugin_that_imports_your_code(make_repo):
    # Every planted bug would otherwise survive, as your tests ran your code and not the bug: a false gap in them
    verdicts = []
    for settings in ("[pytest]\naddopts = -p shop.seed\n", "[pytest]\n"):  # the second: no plugin to load first
        repo = make_repo(dict(EARLY, **{"pytest.ini": settings}),
                         {"shop/calc.py": "def double(x: int) -> int:\n    return x + x\n"}, name=f"repo{len(verdicts)}")
        result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
        verdicts.append((result.stats.mutants, result.stats.killed, result.stats.survived))
    assert verdicts[0] == verdicts[1] and verdicts[1][1] > 0, verdicts


def test_a_test_the_change_breaks_is_found_among_more_failing_tests_than_are_checked_four_times(make_repo):
    # SWE-bench: 215 of xarray's other tests failed on both versions (packages its image lacks), and only the first
    # ten failing tests were run on the old code, so the one a wrong patch broke never was
    many = engine.BROKEN_LIMIT + 2
    tests = "from calc import double\n" + "".join(f"\n\ndef test_a_missing_package_{n:02}():\n    assert False\n"
                                                  for n in range(many))
    tests += "\n\ndef test_zz_double():\n    assert double(3) == 6\n"
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": tests}, {"calc.py": DOUBLE_BROKEN})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_calc.py::test_zz_double"]
    assert f"{many} of your tests already fail; llmproof left them out (test_calc.py::test_a_missing_package_00, " \
           "test_calc.py::test_a_missing_package_01, test_calc.py::test_a_missing_package_02, ...)" in result.notes
    # each failed on the old code too, in the one run there that screens them all
    assert result.stats.left_out == {f"test_calc.py::test_a_missing_package_{n:02}": engine.FAILS_ON_OLD
                                     for n in range(many)}


def test_a_failing_test_not_run_on_the_old_code_is_never_said_to_fail_there(make_repo, monkeypatch):
    # Past the most run there one by one (BROKEN_LIMIT), a failing test that passed the screen was left out unrun,
    # and the note said it already failed: on SWE-bench, 48 of scikit-learn's tests a wrong patch broke were
    # "already failing", run where the old code never was (an import before llmproof's swaps)
    monkeypatch.setattr(engine, "BROKEN_LIMIT", 1)
    tests = DOUBLE_TEST + "\n\ndef test_double_again():\n    assert double(4) == 8\n"  # both pass on the old code
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": tests}, {"calc.py": DOUBLE_BROKEN})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_calc.py::test_double"]
    why = "it passed on the old code once, but llmproof proves only the first 1 such test, in four runs each"
    assert result.stats.left_out == {"test_calc.py::test_double_again": why}, result.stats.left_out
    assert ("1 of your tests fails on your code, and llmproof couldn't show it passes on the old code, so it left it "
            f"out (test_calc.py::test_double_again: {why})") in result.notes, result.notes
    assert not any("already fail" in n for n in result.notes), result.notes


def test_a_test_the_change_edits_is_never_called_broken(make_repo):
    # The change's own tests are the change's: one that fails is the agent's to fix, not a test it broke.
    edited = DOUBLE_TEST.replace("def test_double():\n", "def test_double():\n    # the agent touched this test\n")
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": DOUBLE_TEST}, {"calc.py": DOUBLE_BROKEN,
                                                                       "test_calc.py": edited})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert not [f for f in result.findings if f.kind == "breaks"]
    # and the notes say so: they said it "already fails", which it doesn't, and which tells the agent to look away
    assert result.stats.left_out == {"test_calc.py::test_double": "the change wrote or edited it"}
    assert ("1 test the change wrote or edited fails on your code; it's the change's own, so llmproof didn't count it "
            "(test_calc.py::test_double)") in result.notes, result.notes
    assert not any("already fail" in n for n in result.notes), result.notes


LABEL = 'def label(name: str) -> str:\n    return name.title()\n'
LABEL_TESTS = """from label import label


def test_a_label_has_no_spaces_around_it():
    assert label("  ada ") == "Ada"


def test_a_label_starts_with_a_capital():
    assert label("ada") == "Ada"
"""


def test_a_new_test_that_checks_only_what_was_true_is_no_finding_beside_one_that_catches_the_change(make_repo):
    # sphinx-11445's fix (SWE-bench run 50805849269): one of its three new tests passes on the old code too, and the
    # fix was flagged as if none of them could catch the change it was asked for
    stripped = LABEL.replace("name.title()", "name.strip().title()")
    repo = make_repo({"label.py": LABEL}, {"label.py": stripped, "test_label.py": LABEL_TESTS})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1,
                           intent="label: strip the spaces around a name"))
    assert [i["function"] for i in result.intended] == ["label.label"]
    assert not [f for f in result.findings if f.kind == "cant-fail"], [(f.kind, f.call) for f in result.findings]


TIDY = "def tidy(name):\n    text = name.strip()\n    return text\n"
TIDY_TESTS = 'from tidy import tidy\n\n\ndef test_tidy_strips_the_spaces():\n    assert tidy("  ada ") == "ada"\n'


def test_a_test_the_change_breaks_is_found_when_no_bug_can_be_planted_in_the_changed_lines(make_repo):
    # sympy-22456's, sympy-24443's and requests-2317's wrong patches (SWE-bench run 50817209567): llmproof knew no small
    # edit to make in their changed lines, so it never ran their tests, and missed the tests each change breaks
    repo = make_repo({"tidy.py": TIDY, "test_tidy.py": TIDY_TESTS}, {"tidy.py": TIDY.replace("strip()", "casefold()")})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert not result.stats.mutants and "no bugs were planted: llmproof knows no small edit to make in the changed " \
                                       "lines" in result.notes
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_tidy.py::test_tidy_strips_the_spaces"]


def test_a_flaky_test_proves_nothing(make_repo, tmp_path, monkeypatch):
    # It fails the first time it runs (the baseline, on the change) and passes ever after.
    flaky = ("import os\nfrom pathlib import Path\n\nfrom calc import double\n\n\ndef test_double():\n"
             "    marker = Path(os.environ['FLAKY_MARKER'])\n    first = not marker.exists()\n"
             "    marker.write_text('ran', encoding='utf-8')\n    assert not first and double(3) in (6, 7)\n")
    repo = make_repo({"calc.py": DOUBLE, "test_calc.py": flaky}, {"calc.py": DOUBLE_BROKEN})
    monkeypatch.setenv("FLAKY_MARKER", str(tmp_path / "ran-once"))
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert (tmp_path / "ran-once").exists() and not [f for f in result.findings if f.kind == "breaks"]


def test_a_check_a_newer_one_replaced_stops_planting_bugs_and_says_why(make_repo, tmp_path):
    # The hook's background check: when the agent stops again, a newer check replaces it, and the old one gives the
    # project back as a budget that ran out would, instead of checking code that has moved on.
    test = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": test},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    stop = tmp_path / "replaced"
    stop.write_text("", encoding="utf-8")
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, stop_file=str(stop)))
    assert result.stats.mutants and result.stats.unchecked == result.stats.mutants
    assert any(note.endswith("left unchecked: a newer check of this project replaced this one")
               for note in result.notes), result.notes


def test_the_report_says_where_the_time_went(make_repo):
    test = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": test},
                     {"calc.py": "def double(x: int) -> int:\n    return x * 2 + (x > 100)\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1))
    phases = result.stats.phases
    # Each of these starts a process at least; a phase that rounds to 0.0s (replay, on a fast machine) is left out.
    assert result.findings and {"inputs", "baseline", "planted bugs", "checks"} <= set(phases)
    assert abs(sum(phases.values()) - result.stats.seconds) <= 0.05 * (len(phases) + 1) + 1e-9  # adds up to the run
    line = next(row for row in report.text(result).splitlines() if row.startswith("time: "))
    assert f"inputs {phases['inputs']:.1f}s, " in line and f"baseline {phases['baseline']:.1f}s" in line
    assert list(phases) == sorted(phases, key=lambda name: (engine.PHASES + ("other",)).index(name))  # in run order


def test_a_phase_inside_another_counts_only_towards_itself(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(engine, "time", type("Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
    phases: dict = {}
    clock = engine._Clock(phases)
    with clock("planted bugs"):
        now[0] += 1
        with clock("replay"):
            now[0] += 2
        now[0] += 3
    assert phases == {"planted bugs": 4.0, "replay": 2.0}
    stats = engine.Stats(seconds=10.0, phases={"inputs": 3.04, "baseline": 0.01})
    engine._settle(stats)
    assert stats.phases == {"inputs": 3.0, "other": 7.0}  # what no phase covers is named, not lost


def test_a_planted_bug_that_changes_no_result_never_costs_a_test_run(make_repo):
    # From the llmshift run: a planted bug whose replay showed no change still cost a full 173-test run.
    test = "from calc import f\n\n\ndef test_f():\n    assert f(1) == 2\n"
    repo = make_repo({"calc.py": "def f(x: int) -> int:\n    return x\n", "test_calc.py": test},
                     {"calc.py": "def f(x: int) -> int:\n    str(x)\n    return x + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    s = result.stats
    assert s.skipped >= 1 and s.killed >= 1  # deleting `str(x)` changes nothing; the rest were run and caught
    assert s.killed + s.survived + s.skipped <= s.mutants
    assert "changed no result" in report.summary(result)


WITHIN = ("import os\nfrom pathlib import Path\n\n\ndef within(path: Path, folder: Path) -> bool:\n"
          "    inner, outer = os.path.normcase(str(path)), os.path.normcase(str(folder)).rstrip('\\\\/')\n"
          "    return inner == outer or inner.startswith(outer + os.sep)\n")


def test_a_planted_bug_that_changes_nothing_on_this_system_costs_no_test_run(make_repo, monkeypatch):
    # From the llmshift run (m8): rstrip -> lstrip on a folder name. Windows paths never start with a separator,
    # so there it changed nothing, yet cost a full 173-test run. On Linux and macOS the test's own call, recorded as it
    # ran (--test-calls), passes paths that start with one: there the bug shows, and the test catches it.
    test = ("from pathlib import Path\n\nfrom paths import within\n\n\n"
            "def test_within():\n    assert within(Path.cwd() / 'a', Path.cwd())\n")
    repo = make_repo({"paths.py": WITHIN.replace(".rstrip('\\\\/')", ""), "test_paths.py": test},
                     {"paths.py": WITHIN})
    planted, ran = [], []
    real_plant, real_run = engine._Run._mutants, engine._Run._run_mutants

    def plant(self):
        mutants = real_plant(self)
        planted.extend(m.after for m in mutants)
        return mutants

    def run(self, mutants, suite):
        ran.extend(m.after for m in mutants)
        return real_run(self, mutants, suite)

    monkeypatch.setattr(engine._Run, "_mutants", plant)
    monkeypatch.setattr(engine._Run, "_run_mutants", run)
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1))
    assert [a for a in planted if ".lstrip(" in a], planted
    if os.name == "nt":
        assert not [a for a in ran if ".lstrip(" in a], ran  # no input it can be replayed on shows it
        assert result.stats.skipped >= 1
    else:
        assert [a for a in ran if ".lstrip(" in a] and result.stats.killed >= 1, (ran, result.planted)


def test_a_test_for_code_that_asks_which_system_it_runs_on_runs_only_there(make_repo):
    # Found on llmshift: a bare `assert _windows_rules() is True` fails on Linux and macOS, where False is right.
    test = "from rules import windows_rules\n\n\ndef test_it_runs():\n    windows_rules()\n"
    repo = make_repo({"rules.py": "import os\n\n\ndef windows_rules() -> bool:\n    return os.name == 'nt'\n",
                      "test_rules.py": test},
                     {"rules.py": "import os\n\n\ndef windows_rules() -> bool:\n    return bool(os.name == 'nt')\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    finding = next(f for f in result.findings if f.kind == "weak-tests")
    # It leads with the bug that slips past on every system, not the flip another system's tests catch.
    assert finding.mutant["after"] == "return None" and "os.name != 'nt'" in finding.test_source
    assert "@pytest.mark.skipif(sys.platform != " in finding.test_source
    assert "your tests would not notice" in finding.test_source
    assert dict(finding.facts)["depends on"].startswith("os.name: this test pins what the code does on")
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", finding.test_file],
                         cwd=str(repo), capture_output=True, text=True)
    assert run.returncode == 0, run.stdout[-600:]  # it passes here, and pytest skips it on the other systems


def test_a_change_that_breaks_an_import_is_proven_with_a_test_that_imports_it(make_repo):
    # Found on a real repository: an agent deleted a helper that the package's __init__ still imported.
    util = "def helper() -> int:\n    return 1\n\n\ndef scale(x: int) -> int:\n    return x * 2\n"
    repo = make_repo({"pkg/__init__.py": "from .util import helper, scale\n", "pkg/util.py": util},
                     {"pkg/util.py": "def scale(x: int) -> int:\n    return x * 3\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, mutants=False))
    assert result.verdict == "proven", result.notes
    finding, = result.findings
    assert (finding.kind, finding.function, finding.call) == ("changed", "pkg.util", "import pkg.util")
    assert finding.suspect == {"file": "pkg/__init__.py", "line": 1, "code": "from .util import helper, scale"}
    assert finding.actual.startswith("raised ImportError: cannot import name 'helper'")
    assert "fails on your code" in finding.checked and "passes on" in finding.checked


def test_a_deleted_name_is_proof_even_where_the_old_version_cannot_be_imported(make_repo):
    # Found on a real repository: an agent deleted update_item_logical_id, which the package's __init__
    # still imported; the old version could not be imported off its home platform, for another reason.
    util = "def helper() -> int:\n    return 1\n\n\ndef scale(x: int) -> int:\n    return x * 2\n"
    repo = make_repo({"pkg/__init__.py": "from .util import helper, scale\nimport not_installed_anywhere\n",
                      "pkg/util.py": util},
                     {"pkg/util.py": "def scale(x: int) -> int:\n    return x * 3\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, mutants=False))
    assert result.verdict == "proven", result.notes
    finding, = result.findings
    facts = dict(finding.facts)
    assert facts["deleted"] == "this change removed helper from pkg/util.py, but the import still needs it"
    assert facts["before"].endswith("No module named 'not_installed_anywhere'")
    assert "the old version can't be imported here to compare" in finding.checked


def test_changed_modules_that_a_deleted_name_stops_at_one_line_are_one_finding_and_each_has_its_note(make_repo):
    # The package's __init__ imports what the change deleted, so every changed module of the package fails on its
    # line: one cause, which was one finding for each module changed. The module that lost the name has its note too.
    util = "def helper() -> int:\n    return 1\n\n\ndef scale(x: int) -> int:\n    return x * 2\n"
    files = {"src/pkg/__init__.py": "from ._util import helper, scale\n", "src/pkg/_util.py": util,
             "src/pkg/_app.py": "def run(x: int) -> int:\n    return x\n", "src/pkg/lake/__init__.py": "",
             "src/pkg/lake/blobs.py": "def recover(x: int) -> int:\n    return x + 1\n"}
    repo = make_repo(files, {"src/pkg/_util.py": "def scale(x: int) -> int:\n    return x * 2\n",
                             "src/pkg/_app.py": "def run(x: int) -> int:\n    return x - 1\n",
                             "src/pkg/lake/blobs.py": "def recover(x: int) -> int:\n    return x + 2\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, mutants=False))
    assert result.verdict == "proven", result.notes
    finding, = result.findings
    assert (finding.kind, finding.function, finding.call) == ("changed", "pkg._app", "import pkg._app")
    assert finding.suspect == {"file": "src/pkg/__init__.py", "line": 1, "code": "from ._util import helper, scale"}
    stopped = [note.split(":")[0] for note in result.notes if note.startswith("could not import ")]
    assert stopped == ["could not import pkg._app", "could not import pkg.lake.blobs", "could not import pkg._util"]


def test_code_broken_in_both_versions_stops_with_both_reasons_and_no_install_advice(make_repo):
    # Found on a real repository: the old helpers file had a syntax error, and the agent's fix deleted the
    # function while the package's __init__ still imported it. Neither version imports.
    repo = make_repo({"pkg/__init__.py": "from .util import helper\nfrom .app import run\n",
                      "pkg/util.py": "def helper() -> int:\n    return 1 1\n",
                      "pkg/app.py": "def run(x: int) -> int:\n    return x\n"},
                     {"pkg/util.py": "def other() -> int:\n    return 2\n",
                      "pkg/app.py": "def run(x: int) -> int:\n    return x + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    assert result.verdict == "stopped"
    assert "cannot import name 'helper'" in result.stopped and "(raised at pkg/__init__.py:1)" in result.stopped
    assert "Its old version doesn't import either (SyntaxError" in result.stopped and "--python" not in result.stopped


def test_code_that_imports_a_folder_above_its_package_by_name_is_found(make_repo):
    # Found on a real repository: claude-tooling/app/api/... imported `from app.api...`, so the project
    # runs with claude-tooling/ on the path, above the folders that have an __init__.py.
    files = {"tool/app/api/routes/__init__.py": "",
             "tool/app/api/routes/chat.py": "from ..services.helper import shout\n\n\n"
                                            "def reply(text: str) -> str:\n    return shout(text) + '!'\n",
             "tool/app/api/services/helper.py": "from app.api.services.base import BANG\n\n\n"
                                                "def shout(text: str) -> str:\n    return text.upper() + BANG\n",
             "tool/app/api/services/base.py": "BANG = ''\n"}
    changed = {"tool/app/api/routes/chat.py": files["tool/app/api/routes/chat.py"].replace("+ '!'", "+ '?'")}
    repo = make_repo(files, changed)
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "app.api.routes.chat.reply")], result.notes


def test_when_the_changed_code_cannot_be_imported_at_all_the_check_stops_and_says_why(make_repo):
    # Found on a real repository: llmproof said HELD after checking nothing, because a dependency was missing.
    old = "import not_installed_anywhere\n\n\ndef f(x: int) -> int:\n    return x\n"
    repo = make_repo({"m.py": old}, {"m.py": old.replace("return x", "return x + 1")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    assert result.verdict == "stopped"
    assert "No module named 'not_installed_anywhere' (raised at m.py:1)" in result.stopped
    assert "--python" in result.stopped


def test_a_function_that_passes_on_kwargs_is_not_blamed_for_arguments_it_was_not_given(make_repo):
    # Found on a real repository: def _create_deviation(self, **kwargs): return Deviation(id=..., **kwargs).
    new = ("VERSION = 1\n\n\nclass Point:\n    def __init__(self, x: int, y: int) -> None:\n"
           "        self.x, self.y = x, y\n\n\ndef make_point(**fields) -> Point:\n    return Point(**fields)\n\n\n"
           "def per_item(total: int, items: int) -> int:\n    return total // items\n")
    repo = make_repo({"geo.py": "VERSION = 1\n"}, {"geo.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function.rsplit(".", 1)[1]) for f in result.findings] == [("crash", "per_item")]


def test_a_change_only_on_a_value_the_intent_names_is_listed_not_counted(make_repo):
    # Found on a real repository: "Add IMX500 Converter 3.19 ..." made get_tpc('3.19') return instead of raise.
    old = "def tpc(version: str) -> int:\n    table = {\n        '3.18': 5,\n    }\n    return table[version]\n"
    new = old.replace("        '3.18': 5,\n", "        '3.18': 5,\n        '3.19': 6,\n")
    test = "from tpcs import tpc\n\n\ndef test_the_new_converter():\n    assert tpc('3.19') == 6\n"
    repo = make_repo({"tpcs.py": old}, {"tpcs.py": new, "test_tpcs.py": test})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Add IMX500 Converter 3.19 test badges"))
    assert [(i["call"], i["matched"]) for i in result.intended] == [("tpc('3.19')", "3.19")]
    assert result.verdict == "held" and not result.findings


GLUE = "def glue(left: list, right: list) -> list:\n    return left + right\n"
GLUE_NOW = GLUE.replace("left + right", "left + right + [None]")


def test_a_change_in_a_function_that_a_named_function_calls_is_listed_not_counted(make_repo):
    # Found on SWE-bench (sympy-13031): the issue named Matrix.hstack, and the accepted fix changed
    # SparseMatrix.row_join, which hstack calls with reduce from another file.
    stacking = "from functools import reduce\n\nfrom joins import glue\n\n\ndef stack(*parts: list) -> list:\n" \
               "    return reduce(glue, parts, [])\n"
    test = "from stacking import stack\n\n\ndef test_stack_marks_each_part():\n" \
           "    assert stack([1], [2]) == [1, None, 2, None]\n"
    repo = make_repo({"joins.py": GLUE, "stacking.py": stacking}, {"joins.py": GLUE_NOW, "test_stacking.py": test})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Make stack end each part with a None marker."))
    assert [(i["function"], i["via"], i["matched"]) for i in result.intended] == [("joins.glue", "stack", "stack")]
    assert result.verdict == "held" and not result.findings
    assert "(through stack, which the intent names)" in report.text(result)


def test_a_named_function_that_calls_the_change_through_another_one_still_asks_for_it(make_repo):
    rows = "from joins import glue\n\n\ndef widen(rows: list) -> list:\n    return [glue(row, []) for row in rows]\n\n\n" \
           "def table(rows: list) -> list:\n    return widen(rows)\n"
    repo = make_repo({"joins.py": GLUE, "tables.py": rows}, {"joins.py": GLUE_NOW})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Give every row of a table a trailing None."))
    assert [(i["function"], i["via"]) for i in result.intended] == [("joins.glue", "table")]
    assert not [f for f in result.findings if f.kind == "changed"]


def test_a_named_function_that_never_calls_the_change_leaves_it_counted(make_repo):
    other = "def stack(*parts: list) -> list:\n    return [item for part in parts for item in part]\n"
    repo = make_repo({"joins.py": GLUE, "stacking.py": other}, {"joins.py": GLUE_NOW})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Make stack end each part with a None marker."))
    assert result.intended == []
    assert [(f.kind, f.function) for f in result.findings if f.kind == "changed"] == [("changed", "joins.glue")]


# No [0] * size: on macOS, where nothing caps memory, a generated size of 2**31 - 1 would fill 16 GB (see
# test_a_call_that_holds_the_interpreter_past_its_time_limit_times_out_alone).
GRID = "class Grid(Shape):\n    def cells(self, size: int) -> int:\n        return size * size\n"
GRID_NOW = GRID.replace("size * size", "max(size * size, 1)")


def test_a_name_a_function_keeps_a_value_in_is_not_a_call(make_repo):
    # Found on SWE-bench (sympy-15017): the issue's "rank-0" named Matrix.rank, which keeps a list in a variable
    # named zeros, and the arrays' zeros calls the changed _new. llmproof took the variable for a call, and the
    # change for asked for, so the wrong patch's change to the mutable array, which the fix leaves alone, went
    # unflagged.
    shapes = "class Shape:\n    def zeros(self, size: int) -> int:\n        return self.cells(size)\n\n\n"
    matrix = ("class Matrix:\n    def __init__(self) -> None:\n        self.rows = [1, 0]\n\n"
              "    def rank(self) -> int:\n        zeros = [row for row in self.rows if not row]\n"
              "        return len(self.rows) - len(zeros)\n")
    repo = make_repo({"shapes.py": shapes + GRID, "matrix.py": matrix}, {"shapes.py": shapes + GRID_NOW})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="A rank-0 grid has one cell."))
    assert result.intended == []
    assert [(f.kind, f.function) for f in result.findings if f.kind == "changed"] == [("changed", "shapes.Grid.cells")]


def test_a_call_through_self_reaches_only_a_class_that_can_run_it(make_repo):
    # Report's self.cells runs Report's cells, never Grid's: a class beside it, named by the intent, doesn't ask
    # for Grid's change.
    shape = "class Shape:\n    pass\n\n\n"
    reports = ("class Report:\n    def cells(self, size: int) -> list:\n        return []\n\n"
               "    def summary(self) -> list:\n        return self.cells(3)\n")
    repo = make_repo({"grids.py": shape + GRID, "reports.py": reports}, {"grids.py": shape + GRID_NOW})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Make the summary show one row per cell."))
    assert result.intended == []
    assert [(f.kind, f.function) for f in result.findings if f.kind == "changed"] == [("changed", "grids.Grid.cells")]


def test_a_call_through_self_in_a_base_class_reaches_the_subclass_method(make_repo):
    shape = "class Shape:\n    def summary(self) -> int:\n        return self.cells(3)\n\n\n"
    repo = make_repo({"shapes.py": shape + GRID}, {"shapes.py": shape + GRID_NOW})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False,
                           intent="Make the summary show one row per cell."))
    assert [(i["function"], i["via"]) for i in result.intended] == [("shapes.Grid.cells", "Shape.summary")]
    assert not [f for f in result.findings if f.kind == "changed"]


def test_a_call_that_holds_the_interpreter_past_its_time_limit_times_out_alone(make_repo):
    # Found by CI on macOS, where nothing caps memory: [0] * (2**31 - 1) filled memory in one C call, which holds
    # the interpreter, so the harness's watchdog thread never ran to stop it. The harness was stopped from outside
    # after a minute, and every result for the module was lost, with them a change proven on another input. One
    # sum() over a huge range holds the interpreter the same way, on every system.
    old = ("def cells(size: int) -> int:\n    if size == 2**31 - 1:\n        return sum(range(10**12))\n"
           "    return size * size\n")
    repo = make_repo({"grid.py": old}, {"grid.py": old.replace("return size * size", "return max(size * size, 1)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function, f.call) for f in result.findings] == [("changed", "grid.cells", "cells(0)")]


def test_a_function_that_arms_faulthandler_never_ends_the_check(make_repo):
    # From llmproof's review of itself: a function being checked (the harness's own Watchdog.ready) armed
    # faulthandler's timer, one per process and the harness's hard stop, with exit=True. The harness ended a few
    # seconds later, and every result for the module was lost.
    old = ("import faulthandler\n\n\ndef arm(size: int) -> int:\n    faulthandler.dump_traceback_later(0.2, exit=True)\n"
           "    return size * size\n")
    repo = make_repo({"timers.py": old}, {"timers.py": old.replace("return size * size", "return max(size * size, 1)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function, f.call) for f in result.findings] == [("changed", "timers.arm", "arm(0)")]


def test_a_call_that_ends_the_harness_itself_loses_only_that_call(make_repo):
    # From SWE-bench (sympy-20801): a harness run that ended on its own after the module had imported lost every
    # result for the module, and read "could not import sympy.core.numbers", with the last line the run printed.
    old = "import os\n\n\ndef pick(n: int) -> int:\n    if n == 7:\n        os._exit(3)\n    return n * 2\n"
    repo = make_repo({"calls.py": old}, {"calls.py": old.replace("return n * 2", "return n * 2 + 1")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "calls.pick")]
    assert any(note.startswith("calls.pick: input ") and "ended llmproof's harness itself (it ended with exit code 3"
               in note for note in result.notes), result.notes
    assert not any("could not import" in note for note in result.notes)


FLOAT_OLD = ('def format_float(value):\n    text = f"{value:.16G}"\n    if "." not in text and "E" not in text:\n'
             '        text += ".0"\n    return text\n')
# astropy-14508's wrong patch, made small: str() is shorter, but 1e-09 becomes '1e-09.0', and int('-09.0') raises
FLOAT_NEW = ('def format_float(value):\n    text = str(value)\n    if "." not in text and "E" not in text:\n'
             '        text += ".0"\n    if "e" in text:\n        digits, power = text.split("e")\n'
             '        text = f"{digits}E{int(power):+03d}"\n    return text\n')


def test_a_crash_where_the_old_code_returned_is_kept_though_the_task_asked_for_the_change(make_repo):
    # From SWE-bench (astropy-14508): the issue asked for a shorter text for floats in _format_float, so every
    # change to it was set aside as asked for, the crash included. A change asked for rarely means a crash.
    repo = make_repo({"cards.py": FLOAT_OLD}, {"cards.py": FLOAT_NEW})
    task = "format_float should give the shortest text that reads back as the same float."
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, intent=task))
    assert [(f.kind, f.function, f.call) for f in result.findings] == [("changed", "cards.format_float",
                                                                         "format_float(1e-09)")]
    found = result.findings[0]
    assert "ValueError" in found.actual and "1E-09" in found.expected
    assert "the task asks for a change here" in dict(found.facts)["crash"]
    assert "It raises by accident, where it used to return" in found.test_source
    assert "fails on your code (2 fresh runs), passes on" in found.checked
    # Without the task, the same crash is what is shown: an input that crashes, before one that only differs
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.call) for f in result.findings] == [("changed", "format_float(1e-09)")]


SHAPES = ("class Shape:\n    def __init__(self, name: str):\n        self.name = name\n\n"
          "    def __eq__(self, other):\n        return isinstance(other, Shape) and self.name == other.name\n\n"
          "    def __hash__(self):\n        return hash(self.name)\n\n\nclass Circle(Shape):\n    pass\n")


def test_a_method_that_now_overrides_an_inherited_one_is_compared_with_it(make_repo):
    # From SWE-bench (sympy-20801): the wrong patch gave BooleanFalse an __eq__ of its own, and so took away the
    # hash it had from Basic: S.false could no longer go in a set. The method was new, so nothing compared it.
    circle = ("class Circle(Shape):\n    def __eq__(self, other):\n"
              "        return isinstance(other, Shape) and self.name.lower() == other.name.lower()\n")
    repo = make_repo({"shapes.py": SHAPES}, {"shapes.py": SHAPES.replace("class Circle(Shape):\n    pass\n", circle)})
    task = "Circle should compare names without regard to case."
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, intent=task))
    found = {(f.kind, f.function, f.test_file.rsplit("/", 1)[-1]) for f in result.findings}
    # both of Python's laws for equality: two built alike are equal and hash alike; two found equal hash alike
    assert found == {("law", "shapes.Circle.__eq__", "test_circle___eq_copies_equal_and_hash_alike.py"),
                     ("law", "shapes.Circle.__eq__", "test_circle___eq_equal_means_equal_hash.py")}, found
    proof = next(f for f in result.findings if f.test_file.endswith("copies_equal_and_hash_alike.py"))
    assert "TypeError" in proof.actual or "raises" in proof.actual, proof.actual


def test_a_changed_property_is_read_and_compared(make_repo):
    # Properties were never checked ("properties are not supported yet"), and neither was any change made in one
    base = ("class Order:\n    def __init__(self, price: float, count: int):\n        self.price, self.count = price, count\n"
            "\n    @property\n    def total(self) -> float:\n        return self.price * self.count\n")
    repo = make_repo({"orders.py": base}, {"orders.py": base.replace("return self.price * self.count",
                                                                     "return round(self.price * self.count)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "orders.Order.total")]
    assert "obj.total\n" in result.findings[0].test_source or "obj.total ==" in result.findings[0].test_source
    assert "obj.total(" not in result.findings[0].test_source  # read, not called


def test_a_changed_new_is_called_through_its_class(make_repo):
    # __new__ was never checked either: sympy makes nearly every object in it (SWE-bench's sympy-22714)
    base = "class Celsius(float):\n    def __new__(cls, degrees: float):\n        return super().__new__(cls, degrees)\n"
    repo = make_repo({"temps.py": base}, {"temps.py": base.replace("super().__new__(cls, degrees)",
                                                                   "super().__new__(cls, max(degrees, -273.15))")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "temps.Celsius.__new__")]
    assert "Celsius(" in result.findings[0].call


def test_a_changed_class_attribute_checks_the_methods_that_read_it(make_repo):
    # From SWE-bench (sympy-22456): the change removed one of String's class attributes and changed no function, so
    # nothing was checked. The methods that read it show what changed, the class's own and those it inherits.
    base = ("class Fee:\n    rate = 0.1\n\n    def __init__(self, amount: float):\n        self.amount = amount\n\n"
            "    def charge(self) -> float:\n        return round(self.amount * self.rate, 2)\n\n\n"
            "class LateFee(Fee):\n    rate = 0.2\n")
    repo = make_repo({"fees.py": base}, {"fees.py": base.replace("    rate = 0.2\n", "    rate = 2.0\n")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "fees.LateFee.charge")]
    assert result.changed == ["fees.LateFee.charge"]


def test_calls_are_read_as_they_are_written():
    source = ("import thing\n\n\nclass A:\n    def run(self, size):\n        zeros = []\n        self.cells(zeros)\n"
              "        A.make()\n        helper(size)\n        thing.cells(1)\n        self.rows = 1\n\n"
              "    @staticmethod\n    def plain(self):\n        return self.cells()\n\n"
              "    @property\n    def shown(self):\n        return helper(1)\n")
    written = engine._calls_written(ast.parse(source), {"A"})
    cls, how = written["A.run"]
    # (a class's or a module's name, read as A.make or thing.cells, counts as written too: A(...) makes an A)
    assert cls == "A" and how == {"cells": {"self", "attribute"}, "make": {("class", "A")}, "helper": {"name"},
                                  "thing": {"name"}, "A": {"name"}}
    assert written["A.plain"] == ("A", {"cells": {"attribute"}})  # a staticmethod has no self
    assert written["A.shown"] is None  # a property runs without its name
    bases = engine._class_bases("class A(b.Base, metaclass=M):\n    pass\n\n\nclass C:\n    pass\n")
    assert bases == {"A": {"Base"}, "C": set()}
    family = {"Base": set(), "Left": {"Base"}, "Right": {"Base"}, "Both": {"Left", "Right"}, "Other": set()}
    assert engine._lineage("Both", family) == {"Both", "Left", "Right", "Base"}
    # self.x in Left can run Right's x, in a subclass of both; never Other's
    assert engine._dispatch("Left", family) == {"Left", "Base", "Both", "Right"}


def test_a_call_is_matched_by_the_name_it_writes():
    called_as = engine._called_as
    assert called_as("SparseMatrix.row_join") == "row_join" and called_as("stack") == "stack"
    assert called_as("Cart.__init__") == "Cart"  # Cart(...) calls it
    assert called_as("Cart.__eq__") is None  # == calls it, without its name
    assert called_as("Settings.update") is None and called_as("Path.join") is None  # dict.update, str.join


def test_files_one_function_writes_where_it_runs_never_reach_another(make_repo):
    # Found on a real repository: a session file written during one run made another function's
    # result a fresh timestamp, so old and new versions looked different when they were not.
    old = ("import time\nfrom pathlib import Path\n\n\ndef start_session() -> str:\n"
           "    Path('session.txt').write_text(str(time.time()))\n    return 'started'\n\n\n"
           "def current_session() -> str:\n    path = Path('session.txt')\n"
           "    return path.read_text() if path.exists() else ''\n")
    new = old.replace("return 'started'", "return 'started!'").replace("else ''", "else ''.strip()")
    repo = make_repo({"sessions.py": old}, {"sessions.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    assert [(f.kind, f.function.rsplit(".", 1)[1]) for f in result.findings] == [("changed", "start_session")]
    assert result.stats.dropped == 0  # not even a candidate that the final checks had to throw away


def test_a_crash_inside_pythons_own_library_is_that_of_the_line_that_calls_it(make_repo):
    # os.path.join(None) fails in a line of Python's own, where len(None) fails in yours. It counted only from Python 3.11 on,
    # which freezes that module, and only for a check started in the project's folder. json.loads(None) counted nowhere: json
    # refuses it with a raise, as it does malformed text, which is no crash
    base = "import json\nimport os\nimport re\nfrom typing import Optional\n\n\ndef keep(x: int) -> int:\n    return x\n"
    new = base + ("\n\ndef folder(name: str = None) -> str:\n    return os.path.join('data', name)\n"
                  "\n\ndef tidy(text: Optional[str]) -> str:\n    return re.sub(' +', ' ', text)\n"
                  "\n\ndef read(text: Optional[str]) -> object:\n    return json.loads(text)\n"
                  "\n\ndef parse(text: str) -> object:\n    return json.loads(text)\n")
    result = check(Options(path=str(make_repo({"app.py": base}, {"app.py": new})), python=sys.executable, examples=10, jobs=1,
                           mutants=False))
    assert sorted((f.kind, f.function, f.line) for f in result.findings) == [
        ("crash", "app.folder", 12), ("crash", "app.read", 20), ("crash", "app.tidy", 16)], (
        [(f.function, f.actual) for f in result.findings], result.notes)


def test_a_key_missing_from_a_dict_llmproof_made_up_is_not_a_crash(make_repo):
    # Found on a real repository: merge_glossary_terms(terms: list[dict]) read term["english"]; llmproof's
    # dicts had other keys, and the hint never said which keys the function needs.
    new = ("def total(rows: list[dict]) -> int:\n    return sum(row['price'] for row in rows)\n\n\n"
           "def code_for(name: str) -> int:\n    return {'gold': 1}[name]\n")
    repo = make_repo({"cart.py": "VERSION = 1\n"}, {"cart.py": "VERSION = 1\n\n\n" + new})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))
    assert [(f.kind, f.function.rsplit(".", 1)[1]) for f in result.findings] == [("crash", "code_for")]


CALC = "def double(x: int) -> int:\n    return x * 2\n"
CALC_TEST = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"


def test_a_test_file_that_cannot_be_imported_does_not_stop_the_others(make_repo):
    # Found on real repositories: one test module needed torch, and pytest then ran nothing at all.
    repo = make_repo({"calc.py": CALC, "test_calc.py": CALC_TEST,
                      "test_broken.py": "import not_installed_anywhere\n\n\ndef test_x():\n    pass\n"},
                     {"calc.py": CALC.replace("x * 2", "x + x")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    assert result.stats.mutants and result.stats.killed, result.notes
    assert any(n.startswith("1 test file could not be imported here") and "not_installed_anywhere" in n
               for n in result.notes)


def test_pytest_settings_that_name_a_missing_plugin_are_left_out(make_repo):
    # Found on a real repository: addopts asked for --cov, and pytest-cov was not installed. Where it is (CI
    # installs it, for coverage), an option no plugin anywhere has stands in for it.
    settings = "[pytest]\naddopts = --cov=calc --llmproof-test-no-such-plugin\n"
    repo = make_repo({"calc.py": CALC, "test_calc.py": CALC_TEST, "pytest.ini": settings},
                     {"calc.py": CALC.replace("x * 2", "x + x")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    assert result.stats.mutants and result.stats.killed, result.notes
    assert any("so llmproof ran your tests without your addopts" in n for n in result.notes)


def test_when_the_whole_suite_is_too_slow_the_tests_that_import_the_change_run(make_repo):
    # Found on real repositories: two suites took longer than the time allowed, so nothing was planted.
    repo = make_repo({"calc.py": CALC, "test_calc.py": CALC_TEST,
                      "test_slow.py": "import time\n\n\ndef test_slow():\n    time.sleep(60)\n"},
                     {"calc.py": CALC.replace("x * 2", "x + x")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, suite_timeout=8))
    assert result.stats.mutants and result.stats.killed, result.notes
    assert any("so llmproof ran only the 1 test file that import" in n for n in result.notes)


def test_a_difference_that_comes_from_the_folder_the_code_runs_in_says_so(make_repo):
    # Found on a real repository: the old code opened a path relative to where it ran, the new one did not. Run from your
    # project's folder, both find the file. llmproof runs them in an empty one, and called that a difference of the change's.
    old = "from pathlib import Path\n\n\ndef banner() -> str:\n    return Path('banner.md').read_text()\n"
    new = old.replace("Path('banner.md')", "(Path(__file__).parent / 'banner.md')")
    repo = make_repo({"show.py": old, "banner.md": "hello\n"}, {"show.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False))
    assert not result.findings and result.stats.functions == 1, result.notes
    # Where your project doesn't have the file, what the code does without it can still change.
    copes = old.replace("    return Path('banner.md').read_text()\n",
                        "    try:\n        return Path('banner.md').read_text()\n    except FileNotFoundError:\n        return ''\n")
    repo = make_repo({"show.py": copes}, {"show.py": old}, name="without")
    finding, = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False)).findings
    assert dict(finding.facts)["depends on"].startswith("the folder it runs in: 'banner.md' isn't there, nor in your project"), \
        finding.facts


def test_the_cli_prints_a_fix_packet_and_exits_1_when_it_has_proof(make_repo, capsys):
    repo = make_repo({"fees.py": FEE}, {"fees.py": FEE_CHANGED})
    code = cli.main(["check", str(repo), "--json", "--no-mutants", "--examples", "40", "--python", sys.executable])
    data = json.loads(capsys.readouterr().out)
    assert code == 1 and data["verdict"] == "proven" and data["summary"].startswith("PROVEN: 1 proof")
    finding = data["findings"][0]
    assert finding["kind"] == "changed" and finding["input"] == "fee(3)"
    assert (finding["expected"], finding["actual"]) == ("returned 0", "returned 1")
    assert finding["suspect"] == {"file": "fees.py", "line": 2, "code": "return amount // 10 + 1"}
    assert finding["test"]["command"] == f"python -m pytest {finding['test']['file']}"
    assert "assert fee(3) == 0" in finding["test"]["source"]
    assert (repo / finding["test"]["file"]).is_file()


def test_review_is_advisory_and_writes_markdown(make_repo, tmp_path, capsys):
    repo = make_repo({"fees.py": FEE}, {"fees.py": FEE_CHANGED})
    comment = tmp_path / "comment.md"
    code = cli.main(["review", str(repo), "--no-mutants", "--examples", "40", "--python", sys.executable,
                     "--markdown-out", str(comment)])
    assert code == 0  # proof was found, but review never fails the job
    text = comment.read_text(encoding="utf-8")
    assert text.startswith("### llmproof: PROVEN") and "<details>" in text
    assert "PROVEN" in capsys.readouterr().out


def test_outside_a_git_repository_the_check_stops_with_exit_code_2(tmp_path, capsys):
    assert cli.main(["check", str(tmp_path)]) == 2
    assert "not inside a git repository" in capsys.readouterr().out


def test_each_command_reaches_its_job_with_what_the_user_typed(make_repo, tmp_path, monkeypatch, capsys):
    # G4: the jobs behind watch, browse and hook are tested where they are; here, that the command line reaches each
    # with what the user typed, and that the light commands answer as their help says.
    repo = make_repo({"fees.py": FEE})
    assert cli.main([]) == 0 and "usage: llmproof" in capsys.readouterr().out
    assert cli.main(["badge"]) == 0 and "img.shields.io/badge/proof--checked-llmproof-" in capsys.readouterr().out
    assert cli.main(["badge", str(repo), "--stats"]) == 0 and "proof-checked" in capsys.readouterr().out
    assert cli.main(["stats", str(repo)]) == 0 and capsys.readouterr().out.strip()
    assert cli.main(["keep", str(repo), "--dry-run"]) == 0 and "Nothing to keep" in capsys.readouterr().out
    assert cli.main(["stats", str(tmp_path)]) == 2 and "is not inside a git repository" in capsys.readouterr().err
    seen: dict = {}

    def watching(options):
        seen["watch"] = options
        raise KeyboardInterrupt  # how watching ends

    monkeypatch.setattr("llmproof.watch.watch", watching)
    assert cli.main(["watch", str(repo), "--examples", "7", "--intent", "round up"]) == 0
    assert (seen["watch"].examples, seen["watch"].intent, seen["watch"].mutants) == (7, "round up", False)
    assert seen["watch"].own_tests is False  # it answers in seconds
    monkeypatch.setattr("llmproof.browse.browse", lambda root, python=None: seen.update(browse=(root, python)) or 3)
    assert cli.main(["browse", str(repo), "--python", "py"]) == 3
    assert Path(seen["browse"][0]).samefile(repo) and seen["browse"][1] == "py"
    monkeypatch.setattr("llmproof.hook.run", lambda event, options: seen.update(hook=(event, options)) or 2)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"stop_hook_active": false}'))
    assert cli.main(["hook", "--no-mutants", "--examples", "9"]) == 2
    event, options = seen["hook"]
    # the hook's budget is how long the agent may wait, 10 s by default since the hook stopped blocking (L3)
    assert event == '{"stop_hook_active": false}' and (options.mutants, options.examples, options.budget) == (False, 9, 10)


def test_the_demo_makes_its_project_and_checks_it_against_the_task(tmp_path, monkeypatch, capsys):
    # G4: the check of the demo's project is the demo_run fixture's; here, the demo's own steps: it makes the
    # project where temporary files go, checks it with the task as the intent, and says where the project is.
    monkeypatch.setattr(demo.tempfile, "tempdir", str(tmp_path))
    asked = []

    def checked(options, say):
        asked.append(options)
        return engine.Result(base="HEAD (demo)", changed=["shop.total"])

    monkeypatch.setattr(demo, "check", checked)
    assert cli.main(["demo"]) == 0
    options, = asked
    project = Path(options.path)
    assert options.intent == demo.TASK and tmp_path in project.parents and (project / ".git").is_dir()
    said = capsys.readouterr()
    assert f"the demo project and its findings are in {project}" in said.out + said.err


def test_the_demo_without_pytest_says_how_to_add_it_however_llmproof_was_installed(monkeypatch, capsys):
    # L5: uvx and pipx give llmproof an environment of its own, with no pytest, which runs the proofs.
    monkeypatch.setattr(demo.importlib.util, "find_spec", lambda name: None if name == "pytest" else object())
    assert cli.main(["demo"]) == 2
    said = capsys.readouterr().err
    for way in ("python -m pip install pytest", "uvx --with pytest llmproof demo", "pipx inject llmproof pytest"):
        assert way in said, said


SAME_FEE = "def fee(amount: int) -> int:\n    return amount // 10 if amount else 0\n"  # the same results, rewritten
FEE_TEST = "from fees import fee\n\n\ndef test_fee():\n    assert fee(100) == 10\n"


def test_a_score_gate_fails_even_a_review_and_says_why(make_repo, capsys, monkeypatch):
    # G4: --min-score fails a check whose tests catch too few of the planted bugs, a review included, which nothing
    # else fails; --markdown prints the result as a pull-request comment.
    # The report as a terminal shows it. In GitHub Actions' log, captured output counts as the log and comes fenced
    # by ::stop-commands:: (tests/test_comments.py checks that), which once failed this test there.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    repo = make_repo({"fees.py": FEE, "test_fees.py": FEE_TEST}, {"fees.py": SAME_FEE})
    code = cli.main(["review", str(repo), "--examples", "20", "--max-mutants", "8", "--min-score", "100", "--markdown",
                     "--python", sys.executable])
    text = capsys.readouterr().out
    assert code == 1 and text.startswith("### llmproof:"), text
    assert "is below --min-score 100%: your tests caught" in text


def test_a_big_branch_is_checked_over_several_runs_and_each_reports_all_found_so_far(make_repo):
    # "113 functions changed; only the first 40 were checked": now the next run checks the next ones.
    old = "".join(f"def f{i}(x: int) -> int:\n    return x\n\n\n" for i in range(3))
    new = "".join(f"def f{i}(x: int) -> int:\n    return x + {i + 1}\n\n\n" for i in range(3))
    repo = make_repo({"calc.py": old}, {"calc.py": new})

    def run(**options):
        result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False,
                               max_functions=1, **options))
        assert not [n for n in result.notes if "could not" in n and "session" in n]  # e.g. a file Windows kept locked
        return result

    seen = []
    for _ in range(3):
        result = run()
        seen.append(sorted(f.function for f in result.findings))
    assert seen == [["calc.f0"], ["calc.f0", "calc.f1"], ["calc.f0", "calc.f1", "calc.f2"]]
    assert "this run checked 1 (see --max-functions); run llmproof again" in " ".join(run(fresh=True).notes)
    assert "checked 1 of the 2 left" in " ".join(run().notes)  # --fresh started over: f1 is next
    run()
    again = run()  # everything was checked: nothing runs, and everything found is listed
    assert sorted(f.function for f in again.findings) == ["calc.f0", "calc.f1", "calc.f2"]
    assert again.stats.functions == 3 and any("picked up this check" in n for n in again.notes)
    for f in again.findings:
        assert (repo / f.test_file).read_text(encoding="utf-8") == f.test_source  # written back to run
    (repo / "calc.py").write_text(new.replace("x + 1", "x + 7"), encoding="utf-8")
    assert [f.function for f in run().findings] == ["calc.f0"]  # new code, new session


@pytest.mark.skipif(sys.version_info < (3, 11), reason="pyproject.toml is read with tomllib, new in 3.11")
def test_your_teams_operators_plant_the_bugs_it_knows_and_say_why(make_repo):
    pyproject = '[tool.llmproof]\noperators = [{find = "timezone.utc", replace = "None", why = "a naive datetime"}]\n'
    clock = ("from datetime import datetime, timezone\n\n\ndef stamp(year: int) -> str:\n"
             "    return datetime(max(year, 1), 1, 1, tzinfo=timezone.utc).isoformat()\n")
    test = "from clock import stamp\n\n\ndef test_stamp():\n    assert stamp(2024).startswith('2024')\n"
    repo = make_repo({"clock.py": clock, "test_clock.py": test, "pyproject.toml": pyproject},
                     {"clock.py": clock.replace("max(year, 1)", "min(max(year, 1), 9999)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1))
    bugs = [dict(f.facts)["bug"] for f in result.findings if f.kind == "weak-tests"]
    assert any("tzinfo=None" in bug and bug.endswith("(a naive datetime)") for bug in bugs), bugs


def test_an_input_that_broke_the_code_once_is_tried_first_ever_after(make_repo, capsys):
    # Hypothesis keeps each failure and replays it first; llmproof keeps each proof's input the same way.
    repo = make_repo({"calc.py": "def f(n: int) -> int:\n    return n\n"},
                     {"calc.py": "def f(n: int) -> int:\n    return -1 if n == 9876 else n\n"})

    def run(examples):
        return check(Options(path=str(repo), python=sys.executable, examples=examples, jobs=1, mutants=False,
                             fresh=True))

    assert [f.call for f in run(60).findings] == ["f(9876)"]
    assert [f.call for f in run(1).findings] == ["f(9876)"]  # one input allowed: the one that broke it before
    assert cli.main(["replay", "--path", str(repo)]) == 1
    assert "still fails" in capsys.readouterr().out
    assert cli.main(["replay", "--path", str(repo), "--json"]) == 1
    assert [r["status"] for r in json.loads(capsys.readouterr().out)] == ["still fails"]
    (repo / "calc.py").write_text("def f(n: int) -> int:\n    return n\n", encoding="utf-8")  # the bug, fixed
    assert cli.main(["replay", "f", "--path", str(repo)]) == 0
    assert "1 passes now: what it found is gone." in capsys.readouterr().out
    assert cli.main(["replay", "nothing_like_this", "--path", str(repo)]) == 2


def test_replay_never_trusts_findings_git_tracks_and_says_when_it_has_none_or_cant_read_them(make_repo):
    # G4, as check does (test_a_session_that_git_tracks_is_never_trusted): a session file a commit brought could hold
    # any test source, and replay runs what it holds.
    from llmproof import replay

    repo = make_repo({"calc.py": "def f(n: int) -> int:\n    return n\n"})
    assert replay.replay(repo)[1].startswith("llmproof remembers no finding to replay here yet")
    (repo / ".llmproof").mkdir()
    (repo / ".llmproof" / "session.sqlite").write_bytes(b"not a database, though it has the name")
    assert replay.replay(repo)[1].startswith("could not read the findings remembered in .llmproof/session.sqlite")
    git(repo, "add", "-f", ".llmproof/session.sqlite")
    results, problem = replay.replay(repo)
    assert results == [] and problem == "git tracks files in .llmproof/, so llmproof does not trust the findings remembered there"


REGISTRY = '''class Registry:
    def __init__(self, entries: dict, /):
        self.entries = dict(entries)

    @classmethod
    def default(cls) -> "Registry":
        return cls({"x": 0})

    def count(self) -> int:
        return len(self.entries)


def empty_registry() -> Registry:
    return Registry({})


def total(registry: Registry, extra: int) -> int:
    return registry.count() + extra
'''


def test_objects_llmproof_cannot_build_are_made_the_way_your_code_makes_them(make_repo):
    # From unifi-mcp-server: "llmproof cannot make values for ControllerRegistry". Its own tests made one.
    test = "from calc import Registry, total\n\n\ndef test_total():\n    assert total(Registry({'a': 1}), 1) == 2\n"
    repo = make_repo({"calc.py": REGISTRY, "test_calc.py": test},
                     {"calc.py": REGISTRY.replace("registry.count() + extra", "registry.count() + extra * 2")})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    assert not any("cannot make values" in note for note in result.notes), result.notes
    calls = {f.call for f in result.findings if f.kind == "changed"}
    assert calls and all(c.startswith("total(") for c in calls)
    made = " ".join(f.test_source for f in result.findings)
    assert "Registry({'a': 1})" in made or "Registry.default()" in made or "empty_registry()" in made


ERRORS = """def describe(error: Exception) -> str:
    if isinstance(error, KeyError):
        return f"missing key {error}"
    return f"{type(error).__name__}: {error}"
"""


def test_a_function_that_takes_an_exception_is_checked_with_errors_python_makes(make_repo):
    # From tabato/viral-ops: a function that takes an Exception was left unchecked, as llmproof built none.
    repo = make_repo({"errors.py": ERRORS},
                     {"errors.py": ERRORS.replace('f"missing key {error}"', 'f"missing key {error.args}"')})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    calls = {f.call for f in result.findings if f.kind == "changed"}
    assert calls and all(c.startswith("describe(KeyError(") for c in calls), (calls, result.notes)
    assert all("KeyError(" in f.test_source and "import KeyError" not in f.test_source for f in result.findings)


ABSTRACT_SHAPES = """import abc


class Shape(abc.ABC):
    @abc.abstractmethod
    def area(self) -> float: ...


class Square(Shape):
    def __init__(self, side: float):
        self.side = side

    def area(self) -> float:
        return self.side * self.side


def describe(shape: Shape) -> str:
    return f"{type(shape).__name__} of area {shape.area():.2f}"
"""


def test_a_function_that_takes_an_abstract_class_is_checked_with_your_subclasses(make_repo):
    repo = make_repo({"shapes.py": ABSTRACT_SHAPES},
                     {"shapes.py": ABSTRACT_SHAPES.replace("{shape.area():.2f}", "{shape.area():.1f}")})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    calls = {f.call for f in result.findings if f.kind == "changed"}
    assert calls and all(c.startswith("describe(Square(side=") for c in calls), (calls, result.notes)


def test_browse_pages_through_the_last_checks_findings(make_repo):
    from llmproof import browse

    repo = make_repo({"calc.py": "def f(n: int) -> int:\n    return n\n\n\ndef g(n: int) -> int:\n    return n\n"},
                     {"calc.py": "def f(n: int) -> int:\n    return n + 1\n\n\ndef g(n: int) -> int:\n    return n * 2\n"})
    assert len(check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False)).findings) == 2
    shown, answers = [], iter(["n", "t", "r", "p", "q"])
    assert browse.browse(repo, ask=lambda prompt: next(answers), write=shown.append, interactive=True) == 0
    text = "".join(shown)
    assert "[1/2]" in text and "[2/2]" in text and "def test_" in text  # both findings, and a test's source
    assert "fails: what it found is still there" in text  # the test, run again on the code as it is
    shown.clear()
    assert browse.browse(repo, write=shown.append, interactive=False) == 0 and "PROVEN" in "".join(shown)


def test_deep_finds_the_input_a_branch_waits_for(make_repo):
    pytest.importorskip("crosshair")
    old = "def scale(n: int) -> int:\n    return n * 2\n"
    new = "def scale(n: int) -> int:\n    if n * 7 + 3 == 700003:\n        return 0\n    return n * 2\n"
    repo = make_repo({"calc.py": old}, {"calc.py": new})

    def run(deep: bool):
        return check(Options(path=str(repo), python=sys.executable, examples=100, jobs=1, mutants=False, deep=deep,
                             fresh=True))

    assert not run(False).findings  # 100000 is no constant in the code, and no random draw reaches it
    found = run(True)
    assert [f.call for f in found.findings] == ["scale(100000)"]  # CrossHair solved for it; llmproof proved it
    assert any(note.startswith("--deep: CrossHair proposed") for note in found.notes)


def test_deep_keeps_only_the_inputs_crosshair_gives_as_literals_each_once(monkeypatch, tmp_path):
    # G4: CrossHair prints a line per path it covered. llmproof keeps a line only if it is a dict of named literals
    # it can write down: an object, a set or keys that aren't names are passed over, and a repeat is kept once.
    from llmproof import deep, sandbox

    printed = "\n".join(["{'n': 100000}", "{'n': 100000}", "{'n': <object at 0x1>}", "{1: 2}", "{1, 2}",
                         "{'s': {1, 2}, 'b': b'x'}", "{'o': object()}", "{'f': len}", "not a line of inputs"])
    monkeypatch.setattr(sandbox, "run", lambda *args, **kwargs: sandbox.Run(0, printed, 0.1))
    assert deep.inputs(sys.executable, "calc.scale", {}, tmp_path) == [
        {"args": [], "kwargs": {"n": {"v": 100000}}},
        {"args": [], "kwargs": {"s": {"s": [{"v": 1}, {"v": 2}]}, "b": {"b": "78"}}}]


def test_a_planted_bug_is_replayed_on_its_function_and_the_ones_that_call_it(tmp_path):
    # On llmshift every planted bug was replayed on every changed function of its file, and replay
    # took longer than the planted bugs' test runs. Only callers can see a bug's effect.
    import types

    from llmproof.targets import Target

    (tmp_path / "calc.py").write_text(
        "def base(x):\n    return x + 1\n\n\ndef caller(x):\n    return base(x) * 2\n\n\n"
        "def far(x):\n    return caller(x) - 1\n\n\ndef other(x):\n    return x\n\n\n"
        "class Box:\n    def __eq__(self, other):\n        return True\n", encoding="utf-8")
    names = ("base", "caller", "far", "other", "Box.__eq__")
    targets = [Target("calc.py", "calc", "", qualname, 1, 2, changed={1}) for qualname in names]
    run = types.SimpleNamespace(root=tmp_path, targets=targets, current={t.key: {} for t in targets}, mention_cache={})
    run._mentions = lambda rel: engine._Run._mentions(run, rel)

    def watched(qualname):
        bug = types.SimpleNamespace(rel="calc.py", qualname=qualname)
        return [t.qualname for t in engine._Run._observers(run, bug)]

    assert watched("base") == ["base", "caller", "far"]  # far calls caller, which calls base
    assert watched("other") == ["other"]
    assert watched("Box.__eq__") == list(names)  # == runs it without its name being written


def test_old_code_finds_the_built_parts_git_doesnt_keep(make_repo):
    # From the SWE-bench pilot: scikit-learn's and matplotlib's old versions wouldn't import from a copy
    # of the base commit, since their compiled parts aren't in git. A generated module plays that part.
    # Until 23 December the old version ran from that copy first, and where the package is only then, which a note said.
    calc = "from _native import SCALE\n\n\ndef scaled(x: int) -> int:\n    return x * SCALE\n"
    repo = make_repo({".gitignore": "_native.py\n", "calc.py": calc}, {"calc.py": calc.replace("x * SCALE", "x * SCALE + 1")})
    (repo / "_native.py").write_text("SCALE = 3\n", encoding="utf-8")  # built where it's installed, never committed
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.kind for f in result.findings] == ["changed"], result.notes
    assert "passes on" in result.findings[0].checked  # its test ran against the old code, in place
    assert [note for note in result.notes if "secret-looking" not in note] == ["no tests were found"], result.notes


def test_an_outer_runs_controls_never_reach_the_runs_llmproof_starts(make_repo, monkeypatch, tmp_path):
    # Found by checking llmproof with itself: its tests run llmproof, and the outer run's LLMPROOF_SELECT,
    # inherited, deselected every test of the inner runs, so 33 of its tests "already failed".
    select = tmp_path / "select.json"
    select.write_text('["nothing.py::here"]', encoding="utf-8")
    monkeypatch.setenv("LLMPROOF_SELECT", str(select))
    test = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": test},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert result.stats.killed >= 1 and not any("already fail" in note for note in result.notes)


def test_a_command_handler_never_crashes_on_a_namespace_llmproof_made_up(make_repo):
    # From the proof gallery: command handlers "crashed" on Namespace(), which argparse never passes them.
    handler = "import argparse\n\n\ndef count(args: argparse.Namespace) -> int:\n    return len(args.findings)\n"
    repo = make_repo({"handlers.py": "def other() -> int:\n    return 1\n"}, {"handlers.py": handler})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert not [f for f in result.findings if f.kind == "crash"], [f.actual for f in result.findings]


def test_a_planted_bug_is_never_proven_by_a_crash_on_a_namespace_llmproof_made_up(make_repo):
    # From the proof gallery: "no test covers this change" came with a test that pinned
    # pytest.raises(AttributeError) on handler(Namespace()). It caught the planted bug, but no one
    # would keep it. With no other input to show the bug, there is nothing to report.
    handler = "import argparse\n\n\ndef count(args: argparse.Namespace) -> int:\n    return len(args.findings)\n"
    repo = make_repo({"handlers.py": "def other() -> int:\n    return 1\n"}, {"handlers.py": handler})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    assert result.stats.survived >= 1 and result.stats.unproven >= 1  # the bug went unnoticed: no test runs it
    assert not result.findings, [(f.kind, f.call, f.expected) for f in result.findings]


def test_a_method_waiting_for_its_setup_step_never_crashes_on_a_fresh_object(make_repo):
    # From the proof gallery: _publish_connection_status() "crashed" on self.mqtt_client, which __init__
    # leaves as None and the app's setup fills in before the method is ever called.
    base = ("class Client:\n    def is_connected(self) -> bool:\n        return True\n\n\n"
            "class App:\n    def __init__(self) -> None:\n        self.client = None\n\n"
            "    def setup(self) -> None:\n        self.client = Client()\n")
    new = base + "\n    def status(self) -> bool:\n        return self.client.is_connected()\n"
    repo = make_repo({"app.py": base}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert not [f for f in result.findings if f.kind == "crash"], [f.actual for f in result.findings]


def test_a_long_suite_split_across_workers_finds_what_one_run_finds(make_repo, monkeypatch):
    from llmproof import sandbox

    base = "def grade(score: int) -> str:\n    if score >= 90:\n        return 'A'\n    return 'B'\n"
    tests = "from grade import grade\n" + "".join(f"\n\ndef test_g{i}():\n    assert grade({50 + i}) == 'B'\n"
                                                  for i in range(24))
    repo = make_repo({"grade.py": base, "tests/test_grade.py": tests}, {"grade.py": base.replace(">= 90", ">= 80")})
    shares, real = [], sandbox.run

    def counting(cmd, cwd, env, timeout):
        shares.append(env.get("LLMPROOF_SHARD"))
        return real(cmd, cwd, env, timeout)

    monkeypatch.setattr(sandbox, "run", counting)
    seen = []
    for jobs in (1, 2):
        shutil.rmtree(repo / ".llmproof", ignore_errors=True)  # each run cold, with no record of the other
        shares.clear()
        result = check(Options(path=str(repo), python=sys.executable, examples=60, jobs=jobs))
        s = result.stats
        seen.append(((s.mutants, s.killed, s.survived), sorted((f.kind, f.function, f.call) for f in result.findings)))
        assert sum(1 for share in shares if share) == (2 if jobs == 2 else 0)  # 24 tests: split in two
    assert seen[0] == seen[1] and seen[0][0][2] > 0, seen  # the same planted bugs survive, the same proofs


def test_untested_names_the_tests_it_means_when_not_all_of_them_ran(make_repo):
    # From the proof gallery: with only part of a suite run, "no test runs this line" was once false.
    base = "def double(x: int) -> int:\n    return x * 2\n"
    caller = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": base, "tests/test_a.py": "def test_nothing():\n    assert True\n",
                      "tests/test_b.py": caller}, {"calc.py": base.replace("x * 2", "x + x")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, tests=["tests/test_a.py"]))
    untested = [f for f in result.findings if f.kind == "untested"]
    assert untested, [(f.kind, f.call) for f in result.findings]
    assert {dict(f.facts)["your tests"] for f in untested} == {"none of the tests you named (--tests) runs this line"}


def test_a_planted_bug_is_replayed_only_on_the_inputs_that_run_its_line(make_repo, monkeypatch):
    base = "def fee(amount: int, express: bool) -> int:\n    if express:\n        return amount + 10\n    return amount\n"
    tests = "from shop import fee\n\n\ndef test_fee():\n    assert fee(5, False) == 5\n"
    repo = make_repo({"shop.py": base, "test_shop.py": tests}, {"shop.py": base.replace("+ 10", "+ 15")})
    replayed, real = [], engine._Run._harness

    def counting(self, job, replacement=None, file=None):
        if replacement is not None:  # a run with a planted bug in place
            replayed.append(sum(len(spec.get("inputs") or []) for spec in job["targets"]))
        return real(self, job, replacement, file)

    monkeypatch.setattr(engine._Run, "_harness", counting)
    seen = []
    for reach in (True, False):  # the changed line runs only for express orders: about half the inputs
        if not reach:
            monkeypatch.setattr(engine._Run, "_reaching", lambda self, t, m: None)  # replay every input
        shutil.rmtree(repo / ".llmproof", ignore_errors=True)
        replayed.clear()
        result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1))
        s = result.stats
        seen.append(((s.mutants, s.killed, s.survived, s.skipped), sorted((f.kind, f.call) for f in result.findings),
                     sum(replayed)))
    assert seen[0][:2] == seen[1][:2] and seen[0][0][2] > 0, seen  # the same verdicts and the same proofs
    assert 0 < seen[0][2] < seen[1][2], seen  # from fewer replayed inputs


STORE = ("class Store:\n    def __init__(self) -> None:\n        self.data = {}\n        self.cache = {}\n\n"
         "    def get(self, key: str) -> int:\n        if key not in self.cache:\n"
         "            self.cache[key] = self.data.get(key, 0)\n        return self.cache[key]\n\n"
         "    def put(self, key: str, value: int) -> None:\n        self.data[key] = value\n"
         "        self.cache.pop(key, None)\n")


def test_a_change_seen_only_through_the_calls_after_it_is_proven_with_a_sequence(make_repo):
    # put() no longer clears the cache. On a fresh object the cache is empty either way, so put() alone
    # leaves the same object behind, and get() didn't change: only get(); put(); get() shows the stale value.
    new = STORE.replace("        self.cache.pop(key, None)\n", "")
    repo = make_repo({"store.py": STORE}, {"store.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = [f for f in result.findings if f.kind == "changed"]
    assert len(found) == 1 and found[0].function == "store.Store.put", [(f.kind, f.call) for f in result.findings]
    assert found[0].call.startswith("obj = Store(); obj.get("), found[0].call
    assert "; obj.put(" in found[0].call and found[0].call.split("; ")[-1].startswith("obj.get("), found[0].call
    assert "alone" in dict(found[0].facts) and found[0].checked.startswith("fails on your code (2 fresh runs), passes on")


def test_a_rewrite_that_keeps_what_the_object_holds_needs_no_sequence(make_repo):
    new = STORE.replace("        self.cache.pop(key, None)\n", "        if key in self.cache:\n            del self.cache[key]\n")
    repo = make_repo({"store.py": STORE}, {"store.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    assert not result.findings, [(f.kind, f.call) for f in result.findings]
    assert result.stats.phases.get("sequences", 0) > 0  # the sequences ran, and found nothing


def test_a_sequence_never_blames_a_method_for_another_that_changed_alone(make_repo):
    # rate() changed, which one call shows. label() didn't change but calls rate(), so it differs alone
    # too. bump() was only rewritten. A sequence bump(); label() differs, but not because of bump().
    base = ("class Price:\n    def __init__(self) -> None:\n        self.base = 10\n\n"
            "    def rate(self) -> int:\n        return 2\n\n"
            "    def label(self) -> str:\n        return str(self.base * self.rate())\n\n"
            "    def bump(self, n: int) -> None:\n        self.base += n\n")
    new = base.replace("        return 2\n", "        return 3\n").replace("        self.base += n\n",
                                                                       "        self.base = self.base + n\n")
    repo = make_repo({"price.py": base}, {"price.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    assert [(f.kind, f.function, f.call) for f in result.findings] == [("changed", "price.Price.rate", "Price().rate()")]


RETRIES = ("import json\n\nDEFAULTS = '{\"retries\": 3}'\n\n\n"
           "def retries(extra: int) -> int:\n    try:\n        settings = json.loads(DEFAULTS)\n"
           "    except ValueError:\n        settings = {\"retries\": 1}\n    return settings[\"retries\"] + extra\n")


def test_a_dropped_try_except_is_proven_by_making_the_call_fail(make_repo):
    # The JSON is always valid, so no input reaches the fallback: only a failure made to happen shows
    # that the rewrite dropped it.
    new = RETRIES.replace("    try:\n        settings = json.loads(DEFAULTS)\n"
                          "    except ValueError:\n        settings = {\"retries\": 1}\n",
                          "    settings = json.loads(DEFAULTS)\n")
    repo = make_repo({"cfg.py": RETRIES}, {"cfg.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = [f for f in result.findings if f.kind == "changed"]
    assert len(found) == 1 and found[0].function == "cfg.retries", [(f.kind, f.call) for f in result.findings]
    facts = dict(found[0].facts)
    assert facts["when"].startswith("json.loads() fails: the JSON is malformed") and "otherwise" in facts
    assert found[0].expected.startswith("returned ") and "JSONDecodeError" in found[0].actual
    assert "mock.patch('json.loads', side_effect=json.JSONDecodeError(" in found[0].test_source
    assert found[0].checked.startswith("fails on your code (2 fresh runs), passes on")


@pytest.mark.parametrize("before, now, places", [
    (("from json import loads", "loads"), ("from json import loads", "loads"), ["'json.loads'", "'cfg.loads'"]),
    (("import json", "json.loads"), ("from json import loads as read", "read"), ["'json.loads'", "'cfg.read'"]),
    (("import json as j", "j.loads"), ("import json as j", "j.loads"), ["'json.loads'"]),
], ids=["by-name", "two-ways", "renamed-module"])
def test_a_call_is_made_to_fail_however_each_version_imports_it(make_repo, before, now, places):
    # 23 December: `from urllib.request import urlopen` binds the name in the module itself, and llmproof made only
    # urllib.request's own fail, so the call never failed; a name imported any other way wasn't looked for at all.
    def written(source, how):
        return source.replace("import json\n", how[0] + "\n").replace("json.loads(", how[1] + "(")

    dropped = RETRIES.replace("    try:\n        settings = json.loads(DEFAULTS)\n"
                              "    except ValueError:\n        settings = {\"retries\": 1}\n",
                              "    settings = json.loads(DEFAULTS)\n")
    repo = make_repo({"cfg.py": written(RETRIES, before)}, {"cfg.py": written(dropped, now)})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = [f for f in result.findings if f.kind == "changed"]
    assert [f.function for f in found] == ["cfg.retries"], [(f.kind, f.call) for f in result.findings]
    assert dict(found[0].facts)["when"].startswith(f"{now[1]}() fails: the JSON is malformed")
    patched = re.findall(r"mock\.patch\(('[\w.]+')", found[0].test_source)
    assert patched == places, found[0].test_source


# Stand-ins for two libraries this test can't count on, with their own errors for a server that isn't there
REQUESTS = {"requests/__init__.py": "from requests import exceptions\n\n\ndef get(url):\n    return 'page'\n",
            "requests/exceptions.py": "class ConnectionError(IOError):\n    pass\n",
            "httpx.py": "class ConnectError(Exception):\n    pass\n\n\ndef get(url):\n    return 'page'\n"}


@pytest.mark.parametrize("other, proven", [
    ("import httpx\n\n\ndef page(n: int) -> str:\n    try:\n        return httpx.get('/')[:n]\n    except httpx.ConnectError:\n"
     "        return ''\n", []),
    ("import httpx\n\n\ndef page(n: int) -> str:\n    try:\n        return httpx.get('/')[:n]\n    except OSError:\n"
     "        return ''\n", ["app.page"]),
], ids=["kept", "dropped"])
def test_each_librarys_call_fails_with_its_own_error(make_repo, other, proven):
    # requests' error is an OSError and httpx's isn't: a rewrite that swaps one for the other and keeps the except drops it.
    # Made to fail alone, as until 23 December, the new version's call always looked like a net that was dropped
    old = ("import requests\n\n\ndef page(n: int) -> str:\n    try:\n        return requests.get('/')[:n]\n"
           "    except OSError:\n        return ''\n")
    repo = make_repo({"app.py": old, **REQUESTS}, {"app.py": other})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.function for f in result.findings] == proven, [(f.kind, f.call, f.actual) for f in result.findings]
    if proven:
        assert dict(result.findings[0].facts)["when"].startswith("httpx.get() fails: the server can't be reached")
        assert result.findings[0].expected == "returned ''" and "ConnectError" in result.findings[0].actual


def test_a_narrower_except_that_still_catches_the_real_failure_is_no_change(make_repo):
    # json.loads raises JSONDecodeError, so catching it instead of ValueError handles the real failure the
    # same way. llmproof raises what the real call raises, so it reports nothing here.
    new = RETRIES.replace("    except ValueError:\n", "    except json.JSONDecodeError:\n")
    repo = make_repo({"cfg.py": RETRIES}, {"cfg.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    assert not result.findings, [(f.kind, f.call, f.actual) for f in result.findings]
    assert result.stats.phases.get("faults", 0) > 0  # the failures were made to happen, and changed nothing


HANGS_THEN_CHANGES = ("import time\n\n\ndef stuck(x: int) -> int:\n    time.sleep(60)\n    return x\n\n\n"
                      "def later(x: int) -> int:\n    return x + 1\n")


HANGS_BEFORE = HANGS_THEN_CHANGES.replace("x + 1", "x + 2").replace("    return x\n", "    return x - 1\n")


def test_a_function_whose_calls_hang_never_keeps_the_next_one_from_being_checked(make_repo):
    # S0, measuring llmshift: the branch checked 37 functions, not 39. The harness restarts after a call that
    # hangs, four times per module, in the same order: a function that hung each time used them all, and the
    # functions after it were left out, with no note, and counted as checked by the session.
    repo = make_repo({"m.py": HANGS_BEFORE}, {"m.py": HANGS_THEN_CHANGES})
    options = Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False, call_timeout=0.5)
    result = check(options)
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "m.later")], result.notes
    assert any(n.startswith("m.stuck: tried on") for n in result.notes), result.notes  # and says how little
    assert not any("ended llmproof's harness itself" in n for n in result.notes), result.notes  # a hang, not a death


SECOND_IMPORT_ENDS = ("import os\nimport sys\nimport time\n\nif os.path.exists('imported-once'):\n    ENDING\n\n\n"
                      "def later(x: int) -> int:\n    return x + 1\n\n\n"
                      "def stuck(x: int) -> int:\n    time.sleep(60)\n    return x\n")


@pytest.mark.parametrize("ending, said", [("os._exit(0)", "it ended with exit code 0"), ("sys.exit(0)", "SystemExit: 0")])
def test_a_module_that_no_longer_imports_after_a_hang_keeps_what_the_runs_before_found(make_repo, monkeypatch, ending, said):
    # real-repos #20 (usestrix/strix): after calls that hung, the harness started again in the same folder, the
    # module's import ended it there (exit code 0), and every result for the module was dropped as "could not
    # import strix.config.models", though the run before had imported it and checked its functions.
    old = SECOND_IMPORT_ENDS.replace("ENDING", ending)
    new = old.replace("return x + 1", "return 1 + x").replace("    return x\n", "    return x + 0\n")
    repo = make_repo({"m.py": old}, {"m.py": new})
    run, folders = engine.sandbox.run, set()

    def again(cmd, cwd, *rest, **options):  # a second run in the same folder is the harness, started again after a hang
        marker = repo / "imported-once"  # the module can't leave it there itself: what it writes goes to a copy
        marker.unlink(missing_ok=True) if cwd not in folders else marker.touch()
        folders.add(cwd)
        return run(cmd, cwd, *rest, **options)

    monkeypatch.setattr(engine.sandbox, "run", again)
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False,
                           call_timeout=0.5))
    assert not any("could not import" in n for n in result.notes), result.notes
    assert any(n.startswith(f"m: after a call that hung, the module no longer imported when llmproof's harness "
                            f"started again ({said}") for n in result.notes), result.notes
    assert any(n.startswith("m.stuck: tried on 1 of 10 inputs") for n in result.notes), result.notes
    # later is checked, as the runs before had found; stuck isn't, as its one call never ended, before the change or after it
    assert result.stats.functions == 1 and not result.stopped, result.notes
    assert any(n.startswith("skipped m.stuck: each call llmproof made of it ran past its time limit (0.5 s), in the old version too")
               for n in result.notes), result.notes


def test_a_function_the_harness_never_reached_is_said_and_checked_again_next_time(make_repo, monkeypatch):
    repo = make_repo({"m.py": HANGS_BEFORE}, {"m.py": HANGS_THEN_CHANGES})
    options = Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False, call_timeout=0.5)
    monkeypatch.setattr(engine, "HARNESS_RESTARTS", 1)  # so few restarts that `later` is never reached
    result = check(options)
    assert any("m.later" in n and "not checked" in n for n in result.notes), result.notes
    monkeypatch.undo()
    again = check(options)  # the session must not have counted it as checked
    assert [(f.kind, f.function) for f in again.findings] == [("changed", "m.later")], again.notes


def test_the_report_says_what_happened_to_each_planted_bug(make_repo):
    # S1: a benchmark must show the same work in every run, so the report lists each planted bug and its verdict.
    test = "from calc import f\n\n\ndef test_f():\n    assert f(1) == 2\n"
    repo = make_repo({"calc.py": "def f(x: int) -> int:\n    return x\n", "test_calc.py": test},
                     {"calc.py": "def f(x: int) -> int:\n    str(x)\n    return x + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    s, planted = result.stats, result.planted
    assert len(planted) == s.mutants and all(p["file"] == "calc.py" and p["line"] in (2, 3) for p in planted)
    verdicts = [p["verdict"] for p in planted]
    assert (verdicts.count("caught"), verdicts.count("survived"), verdicts.count("changes nothing")) == \
        (s.killed, s.survived, s.skipped)
    assert report.to_json(result)["planted"] == planted


def test_free_workers_are_shared_evenly_by_the_planted_bugs_still_waiting():
    # On llmshift, two surviving bugs reached the end of the queue together: the first got three workers,
    # the second none to spare, and ran its 170 tests alone for two minutes.
    assert engine._parts_for(4, 10) == 1  # a long queue: each bug runs whole
    assert (engine._parts_for(4, 1), engine._parts_for(2, 0), engine._parts_for(3, 0)) == (2, 2, 3)
    assert engine._hang_limits(["a", "b"], {"a": 0.2, "b": 3.0}) == {"a": 5.0, "b": 30.0}


LAW_BASE = {
    "phone.py": "import re\n\n\ndef normalize_phone(text: str) -> str:\n    return '+' + re.sub(r'\\D', '', text)\n",
    "codec.py": ("def encode(text: str) -> str:\n    return text.replace('%', '%25').replace(' ', '%20')\n\n\n"
                 "def decode(text: str) -> str:\n    return text.replace('%20', ' ').replace('%25', '%')\n"),
    "stats.py": "def middle(values: list) -> int:\n    ordered = sorted(values)\n    return len(ordered) // 2\n",
    "tags.py": ("class Tag:\n    def __init__(self, name: str):\n        self.name = name\n\n"
                "    def __eq__(self, other):\n        return isinstance(other, Tag) and self.name.lower() == other.name.lower()\n\n"
                "    def __hash__(self):\n        return hash(self.name.lower())\n"),
    "sizes.py": "def overlap(a: int, b: int) -> int:\n    return min(a, b)\n",
}
LAW_CHANGES = {
    "phone.py": "import re\n\n\ndef normalize_phone(text: str) -> str:\n    return '+1' + re.sub(r'\\D', '', text)\n",
    "codec.py": LAW_BASE["codec.py"].replace(".replace(' ', '%20')\n", ".replace(' ', '%20').replace('+', '%2B')\n"),
    "stats.py": "def middle(values: list) -> int:\n    values.sort()\n    return len(values) // 2\n",
    "tags.py": LAW_BASE["tags.py"].replace("self.name.lower() == other.name.lower()",
                                           "self.name.strip().lower() == other.name.strip().lower()"),
    "sizes.py": "def overlap(a: int, b: int) -> int:\n    return min(a, b) if a >= 0 else 0\n",
}
LAW_TASK = ("normalize_phone should add the US country code. encode should escape plus signs too. Tag should ignore "
            "spaces around names. middle should not copy the list first. overlap should treat negative sizes as zero.")


def test_a_law_the_old_code_kept_is_proven_broken_even_where_the_change_was_asked_for(make_repo):
    # The intent names every function, so none of these behaviour changes counts: each was asked for. But each change
    # breaks a law its old version kept on every input: a phone number normalized twice gets two country codes, decode
    # no longer undoes encode, middle sorts the caller's list, two equal tags hash apart, and overlap treats a negative
    # first size as zero but not a negative second one (so applying it again changes its answer too). Each is a
    # failing test, with no word of what the code should do.
    repo = make_repo(LAW_BASE, LAW_CHANGES)
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1, mutants=False, intent=LAW_TASK))
    found = sorted((f.function, f.test_file.rsplit("/", 1)[1]) for f in result.findings)
    assert found == [("codec.encode", "test_encode_round_trips.py"),
                     ("phone.normalize_phone", "test_normalize_phone_stays_idempotent.py"),
                     ("sizes.overlap", "test_overlap_ignores_argument_order.py"),
                     ("sizes.overlap", "test_overlap_stays_idempotent.py"),  # overlap(overlap(1, -5), -5) is 0 now
                     ("stats.middle", "test_middle_leaves_arguments_alone.py"),
                     ("tags.Tag.__eq__", "test_tag___eq_equal_means_equal_hash.py")], [
        (f.kind, f.function, f.call) for f in result.findings]
    assert all(f.kind == "law" and f.checked.startswith("fails on your code (2 fresh runs), passes on")
               for f in result.findings)
    assert {i["function"] for i in result.intended} >= {"phone.normalize_phone", "codec.encode", "stats.middle"}


def test_a_law_the_change_keeps_or_is_asked_to_break_is_not_reported(make_repo):
    base = {"text.py": "def squeeze(text: str) -> str:\n    return ' '.join(text.split())\n",
            "lists.py": "def ordered(items: list) -> list:\n    return sorted(items)\n"}
    changes = {"text.py": "def squeeze(text: str) -> str:\n    return '-'.join(text.split())\n",
               "lists.py": "def ordered(items: list) -> list:\n    items.sort()\n    return items\n"}
    repo = make_repo(base, changes)
    task = "squeeze should join words with dashes. ordered should sort the list in place."
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1, mutants=False, intent=task))
    assert not result.findings, [(f.kind, f.function, f.call) for f in result.findings]  # still idempotent; asked for
    assert {i["function"] for i in result.intended} == {"text.squeeze", "lists.ordered"}
