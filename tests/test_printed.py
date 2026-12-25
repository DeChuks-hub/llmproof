"""What a function prints is what it does, where it does nothing else that shows.

Found on 24 December 2026: llmproof looked at what a call returned, raised, changed and asked for, and never at what it printed. So a
report with a wrong total, a line that is gone, or a program's ``main`` that says something else was "held". It still is where the
function does something else that shows, since a line printed on the way is for whoever watches it run: then a note says what is
printed otherwise.
"""

from __future__ import annotations

import ast
import asyncio
import sys
import threading
from pathlib import Path
from typing import Iterator, List

import pytest

from llmproof import _harness as h
from llmproof import outcomes as oc
from llmproof import engine, render, report
from llmproof.engine import Options, check

# --------------------------------------------------------- what a call printed


def show(prices: List[float]) -> None:
    for price in prices:
        print(f"  {price:.2f}")
    print(f"Total: {sum(prices):.2f}")


def quiet(prices: List[float]) -> None:
    sum(prices)


def refuses(prices: List[float]) -> None:
    print("checking")
    raise ValueError("no prices")


def rows(prices: List[float]) -> Iterator[float]:
    for price in prices:
        print("row", price)
        yield price


async def later(prices: List[float]) -> None:
    print("starting")
    await asyncio.sleep(0)
    print("done")


def address(prices: List[float]) -> None:
    print("made", object())


def from_a_thread(prices: List[float]) -> None:
    thread = threading.Thread(target=lambda: print("from a thread"))
    thread.start()
    thread.join()


def without_end(prices: List[float]) -> None:
    for _ in range(3000):
        print("x" * 1000)


def as_bytes(prices: List[float]) -> None:
    sys.stdout.reconfigure(line_buffering=True)
    print("a ", end="")
    sys.stdout.buffer.write("\u2713\n".encode())


def lets_go_of_it(prices: List[float]) -> None:
    print("before")
    sys.stdout.detach()


def closes_it(prices: List[float]) -> None:
    print("before")
    sys.stdout.close()


def swaps_it(prices: List[float]) -> None:
    print("before")
    sys.stdout = sys.stderr


def its_number(prices: List[float]) -> None:
    print(sys.stdout.fileno() == sys.__stdout__.fileno(), sys.stdout.isatty(), sys.stdout.encoding)


def printed(function, *values, again: int = 1) -> dict:
    """The outcome of a call, as the harness records it in a run that looks at what is printed."""
    params, _ = h._params_of(function, skip_first=False)
    target = h.Target("function", function, params, None)
    target.prints = False
    for _ in range(again):
        outcome = h.call_with(target, list(values), h.Watchdog(lambda: None), 5.0)
    return outcome


@pytest.mark.parametrize("function, text", [
    (show, "  3.50\nTotal: 3.50\n"),
    (rows, "row 3.5\n"),
    (later, "starting\ndone\n"),
    (refuses, "checking\n"),
    (as_bytes, "a \u2713\n"),
    (lets_go_of_it, "before\n"),
    (closes_it, "before\n"),
    (swaps_it, "before\n"),
])
def test_what_a_call_prints_is_recorded_with_its_outcome(function, text):
    real = sys.stdout
    assert printed(function, [3.5])["out"] == text
    assert sys.stdout is real
    assert printed(function, [3.5], again=2)["out"] == text  # and nothing of the call before


def test_of_a_call_that_prints_nothing_nothing_is_recorded(capsys):
    assert "out" not in printed(quiet, [3.5])
    assert capsys.readouterr() == ("", "")


def test_a_run_that_does_not_ask_for_it_records_nothing_and_leaves_the_output_alone(capsys):
    params, _ = h._params_of(show, skip_first=False)
    target = h.Target("function", show, params, None)
    assert "out" not in h.call_with(target, [[3.5]], h.Watchdog(lambda: None), 5.0)
    assert capsys.readouterr().out == "  3.50\nTotal: 3.50\n"


@pytest.mark.parametrize("function", [address, from_a_thread, without_end])
def test_what_no_two_calls_print_alike_is_marked_so(function):
    """An object's address, lines of a thread, which come when they come, and output that never ends."""
    assert printed(function, [3.5])["out"] is None


def test_output_without_end_fills_no_memory():
    printed(without_end, [3.5])
    assert len(h.OUTPUT.kept) <= h.OUTPUT.LIMIT


def test_it_has_the_number_of_the_real_output(capfd):
    with capfd.disabled():
        assert printed(its_number, [3.5])["out"] == "True False utf-8\n"


class Till:
    def __init__(self, total: int = 0):
        self.total = total

    def add(self, amount: int) -> None:
        self.total += amount
        print("added", amount)

    def say(self) -> None:
        print("total", self.total)


def add(prices: List[float], price: float) -> None:
    prices.append(price)
    print("added", price)


@pytest.mark.parametrize("name, values, side", [
    ("add", lambda: [Till(), 5], True),
    ("say", lambda: [Till(3)], False),
])
def test_a_method_that_changes_its_object_does_more_than_print(name, values, side):
    params, _ = h._params_of(getattr(Till, name), skip_first=True)
    target = h.Target("method", None, [h.Param("self", "SELF", ("any",), True, None, ""), *params], None, attr=name)
    target.prints = False
    h.call_with(target, values(), h.Watchdog(lambda: None), 5.0)  # known to print from here on
    assert h.call_with(target, values(), h.Watchdog(lambda: None), 5.0).get("side", False) is side


def test_so_does_a_function_that_changes_what_it_is_handed():
    assert "side" not in printed(show, [3.5], again=2)
    params, _ = h._params_of(add, skip_first=False)
    target = h.Target("function", add, params, None)
    target.prints = False
    h.call_with(target, [[1.0], 2.0], h.Watchdog(lambda: None), 5.0)
    assert h.call_with(target, [[1.0], 2.0], h.Watchdog(lambda: None), 5.0)["side"] is True


# --------------------------------------------------------- whether two calls printed the same


@pytest.mark.parametrize("one, other, alike", [
    ("Total: 3.50\n", "Total: 3.50\n", True),
    ("Total: 3.50\n", "Total: 3.5\n", False),
    ("Total: 3\n", "total: 3\n", False),
    ("a\nb\n", "b\na\n", False),
    ("a\n", "", False),
    ("a \nb\n", "a\nb\n", True),  # nobody sees a blank at the end of a line
    ("  a\n", "a\n", False),
    ("mean 0.30000000000000004\n", "mean 0.3\n", True),  # the sum was made in another order
    ("mean 0.1234567890123 of 2\n", "mean 0.1234567890124 of 2\n", True),
    ("mean 0.1234567890123 of 2\n", "mean 0.1234567890123 of 3\n", False),
    ("mean 0.30000000000000004\n", "mean 0.4\n", False),
    ("3.0\n", "3\n", False),
    ("{'b', 'a'}\n", "{'a', 'b'}\n", True),  # a set, or a dict, in another order
    ("{'n': 1, 'of': {'b', 'a'}}\n", "{'of': {'a', 'b'}, 'n': 1}\n", True),
    ("{'n': 1}\n", "{'n': 2}\n", False),
    ("['b', 'a']\n", "['a', 'b']\n", False),
    ("a } b {\n", "a { b }\n", False),
    (None, "a\n", True),  # what no two calls print alike says nothing
    ("a\n", None, True),
])
def test_two_texts_say_the_same(one, other, alike):
    assert oc.same_printed(one, other) is alike
    assert oc.same_printed(other, one) is alike


def test_two_calls_that_print_otherwise_did_otherwise():
    then, now = {"k": "ok", "r": {"v": None}, "out": "3.50\n"}, {"k": "ok", "r": {"v": None}, "out": "3.5\n"}
    assert oc.same_outcome(then, dict(then)) is True
    assert oc.same_outcome(then, now) is False
    assert oc.same_outcome(then, {"k": "ok", "r": {"v": None}}) is False
    gave_up = {"k": "raise", "x": ["builtins", "SystemExit"], "msg": "2", "out": "usage: a\n"}
    assert oc.same_outcome(gave_up, dict(gave_up, out="usage: b\n")) is False
    assert oc.same_outcome(gave_up, dict(gave_up)) is True


# --------------------------------------------------------- the test that shows it

META = {"module": "shop", "qualname": "show", "kind": "function",
        "params": [{"name": "prices", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]}


def body(expect: dict, out: str) -> list:
    return render.body(META, [{"l": [{"v": 1}]}], expect, render.Imports(), {"out": out})[0]


NONE = {"k": "ok", "r": {"v": None}}


def test_a_proof_reads_what_the_call_printed():
    assert body(NONE, "Total: 1\n") == ["show([1])", "assert capsys.readouterr().out == 'Total: 1\\n'"]
    assert body({"k": "ok", "r": {"v": 0}}, "hi\n") == ["assert show([1]) == 0", "assert capsys.readouterr().out == 'hi\\n'"]
    assert body({"k": "raise", "x": ["builtins", "SystemExit"], "msg": "2"}, "usage\n") == [
        "with pytest.raises(SystemExit):", "    show([1])", "assert capsys.readouterr().out == 'usage\\n'"]
    assert body(NONE, "") == ["show([1])", "assert capsys.readouterr().out == ''"]


def test_more_than_a_line_is_written_as_it_looks():
    lines = body(NONE, "Name  Qty\nnut   3\n\nend")
    assert lines == ["show([1])", "assert capsys.readouterr().out == (", "    'Name  Qty\\n'", "    'nut   3\\n'", "    '\\n'", "    'end'", ")"]
    assert ast.literal_eval("".join(lines[1:]).partition("==")[2].strip()) == "Name  Qty\nnut   3\n\nend"


def test_what_fills_pages_is_not_written():
    with pytest.raises(render.NotRenderable):
        body(NONE, "a line\n" * 500)


def test_the_test_is_handed_what_reads_it_beside_the_rest():
    imports = render.Imports()
    lines, _ = render.body(META, [{"l": []}], NONE, imports, {"out": "a\n"})
    source = render.module_text(["it"], "test_show", lines, imports)
    assert "def test_show(capsys):" in source
    assert "def test_show(programs, capsys):" in render.module_text(["it"], "test_show", lines, imports, programs=True)
    imports.name("shop", "capsys")
    with pytest.raises(render.NotRenderable):
        render.module_text(["it"], "test_show", lines, imports)


# --------------------------------------------------------- a whole check

BASE = '''"""The till."""


def show(prices: list) -> None:
    for price in prices:
        print(f"  {price:.2f}")
    print(f"Total: {sum(prices):.2f}")


def main(names: list) -> int:
    for name in names:
        print("Hello,", name)
    return 0


class Till:
    def __init__(self, total: int = 0):
        self.total = total

    def say(self, currency: str = "EUR") -> None:
        print("total", self.total, currency)

    def add(self, amount: int) -> None:
        self.total += amount
        print("added", amount)


def biggest(prices: list) -> float:
    print("looking at", len(prices))
    return max(prices, default=0)


def store(prices: list, price: float) -> None:
    prices.append(price)
    print("stored", price)


def total(prices: list) -> None:
    sum(prices)
'''


def _check(make_repo, old: str, new: str, base: str = BASE, **options):
    assert base.count(old) == 1
    repo = make_repo({"shop.py": base}, {"shop.py": base.replace(old, new)})
    return check(Options(path=str(repo), python=sys.executable, jobs=2, **{"mutants": False, **options}))


@pytest.mark.parametrize("old, new, call, before, now", [
    ("Total: {sum(prices):.2f}", "Total: {sum(prices)}", "show([1.5, 2.5, 4.0])", "printed '  1.50\\n  2.50\\n  4.00\\nTotal: 8.00\\n'",
     "printed '  1.50\\n  2.50\\n  4.00\\nTotal: 8.0\\n'"),
    ('        print(f"  {price:.2f}")\n', "        pass\n", "show([", "printed '  ", "printed 'Total: "),
    ('"Hello,"', '"Hi,"', "main([", "returned 0 and printed 'Hello, ", "returned 0 and printed 'Hi, "),
    ('print("total", self.total', 'print("sum", self.total', "Till().say()", "printed 'total 0 EUR\\n'", "printed 'sum 0 EUR\\n'"),
    ('    print(f"Total: {sum(prices):.2f}")\n', "    return None\n", "show([1.5, 2.5, 4.0])", "printed '  1.50\\n  2.50\\n  4.00\\nTotal: 8.00\\n'",
     "printed '  1.50\\n  2.50\\n  4.00\\n'"),
    ('    for name in names:\n        print("Hello,", name)\n', "", "main([", "returned 0 and printed 'Hello, ", "returned 0 and printed nothing"),
    ('    print(f"Total: {sum(prices):.2f}")\n', '    print(f"Total: {len(sum(prices))}")\n', "show([1.5, 2.5, 4.0])",
     "printed '  1.50\\n  2.50\\n  4.00\\nTotal: 8.00\\n'", "raised TypeError"),
])
def test_a_change_of_what_a_function_prints_is_proven(make_repo, old, new, call, before, now):
    result = _check(make_repo, old, new)
    finding, = result.findings
    facts = dict((name, said) for name, said in finding.facts)
    assert facts["input"].startswith(call)
    assert facts["before"].startswith(before) and facts["now"].startswith(now)
    text = report.text(result)
    assert finding.checked and "PROVEN" in text
    test = finding.test_source
    if "raised" not in now:
        assert "(capsys):" in test and "capsys.readouterr().out ==" in test


def test_one_test_for_two_planted_bugs_says_once_what_should_be_printed():
    def bug(printed: str) -> engine._Survivor:
        outcomes = [{"k": "ok", "r": {"v": None}, "out": text} for text in ("that rate\n", printed)]
        return engine._Survivor(None, "", [], None, {0: tuple(outcomes)})

    assert engine._Run._args_for([bug("what rate\n"), bug("at that\n")], 0) == {"out": "that rate\n"}


@pytest.mark.parametrize("old, new, name, said", [
    ('"looking at"', '"checking"', "biggest", "prints `checking 3` where the old code printed `looking at 3`"),
    ('"added"', '"plus"', "Till.add", "where the old code printed `added "),
    ('"stored"', '"kept"', "store", "where the old code printed `stored "),
    ("    sum(prices)\n", "    sum(prices)\n    print('summed')\n", "total", "prints `summed` where the old code printed nothing"),
])
def test_of_a_function_that_does_more_it_is_said_and_not_counted(make_repo, old, new, name, said):
    result = _check(make_repo, old, new)
    assert result.findings == []
    note, = [note for note in result.notes if "print" in note]
    assert f"{name}: " in note and said in note and "not counted as a change" in note
    assert result.stats.functions == 1


def test_a_line_that_goes_to_a_log_now_is_said_and_not_counted(make_repo):
    base = "import logging\n\nlog = logging.getLogger(__name__)\n\n\n" + BASE
    result = _check(make_repo, '    print(f"Total: {sum(prices):.2f}")\n', '    log.info("Total: %.2f", sum(prices))\n', base)
    assert result.findings == []
    note, = [note for note in result.notes if "print" in note]
    assert "logs" in note and "`Total: 0.00`" in note and "not counted as a change" in note


def test_the_lines_that_are_left_are_those_that_were_there_in_their_order():
    was = "  1.50\n  2.50\nTotal: 4.00\n"
    assert all(engine._lines_gone(was, now) for now in ("", "  1.50\n  2.50\n", "Total: 4.00\n", was))
    assert not any(engine._lines_gone(was, now) for now in ("Total: 4.0\n", "  2.50\n  1.50\n", was + "Total: 4.00\n"))


@pytest.mark.parametrize("old, new", [
    ('    print(f"Total:', '    print("", end="")\n    print(f"Total:'),
    ('    print(f"Total: {sum(prices):.2f}")\n', '    whole = sum(prices)\n    print("Total:", format(whole, ".2f"))\n'),
])
def test_the_same_text_printed_another_way_is_no_change(make_repo, old, new):
    result = _check(make_repo, old, new)
    assert result.findings == [] and not [note for note in result.notes if "print" in note]
    assert result.stats.functions == 1


def test_what_differs_from_one_like_call_to_the_next_is_not_compared(make_repo):
    base = "import uuid\n\n\ndef start(name: str) -> None:\n    print('run', uuid.uuid4(), name)\n"
    result = _check(make_repo, "'run'", "'job'", base)
    assert result.findings == []
    note, = [note for note in result.notes if "print" in note]
    assert "differs from one call to the next" in note


def test_a_planted_bug_in_what_it_prints_that_your_tests_let_pass_is_shown(make_repo):
    base = BASE + "\n\ndef bill(count: int) -> None:\n    print('to pay:', count * 2)\n"
    new = base.replace("    print('to pay:', count * 2)\n", "    due = count * 2\n    print('to pay:', due)\n")
    repo = make_repo({"shop.py": base, "test_shop.py": "import shop\n\n\ndef test_bill():\n    shop.bill(3)\n"}, {"shop.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2))
    assert result.findings and all(finding.kind in ("weak-tests", "untested") for finding in result.findings)
    assert "capsys.readouterr().out ==" in result.findings[0].test_source
    assert Path(repo, "shop.py").read_text(encoding="utf-8") == new
