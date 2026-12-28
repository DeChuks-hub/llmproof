"""A call that never ends costs little: all other inputs of its function are tried, on both versions, and a check takes seconds.

Found on 27 December 2026. Of ``def total(n: int)``, which loops over ``range(n)``, a check tried 13 of 179 inputs and took a minute. A loop up to
2147483647 runs for minutes, and each such call ends the process it is in. After four of them, two of which only a law had made, llmproof
left out all the other inputs, and then did the same for the old version.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from llmproof import _harness as h
from llmproof import engine, report, sandbox
from llmproof.engine import Options, check

HUGE, LARGER = 2 ** 31 - 1, 10 ** 18


def recipe(value) -> dict:
    if isinstance(value, list):
        return {"l": [recipe(one) for one in value]}
    return {"f": repr(value)} if isinstance(value, float) else {"v": value}


def rows(*calls) -> list:
    return [[recipe(value) for value in call] for call in calls]


# ---------------------------------------------------------------- which inputs come last

@pytest.mark.parametrize("calls, hung, ended, order, safe", [
    ([(3,), (0,), (HUGE,), (5,), (LARGER,), (-7,), (2 ** 40,)], [2], [0, 1], [3, 5, 4, 6], 2),  # a number as big
    ([(3,), (0,), (-5,), (-9,), (7,), (-2,)], [2], [0, 1], [4, 5, 3], 2),  # as far below zero
    ([(3, 1), (9, 1), (3, 0), (8, 0), (4, 2), (7, 5)], [2], [0, 1], [4, 5, 3], 2),  # the second argument is why, for its value: a step of 0
    ([(3, 2), (100, 2), (HUGE, 2), (5, 9), (2 ** 40, 1)], [2], [0, 1], [3, 4], 1),  # the first is, for its size
    ([(3, 2), (100, 2), (HUGE, 2), (3, 0), (5, 0), (4, 1), (LARGER, 1)], [2, 3], [0, 1], [5, 4, 6], 1),  # each for a reason of its own
    ([("abc",), ("a" * 30 + "!",), ("hello",), ("b" * 40,)], [1], [0], [2, 3], 1),  # a text as long
    ([([1, 2],), ([HUGE],), ([3],), ([5, LARGER],), ([1.5, float("inf")],)], [1], [0], [2, 3, 4], 1),  # a number in a list
    ([([1],), ([1] * 50,), ([2] * 3,), ([0] * 60,)], [1], [0], [2, 3], 1),  # a list as long
    ([(3, 3), (0, 3), (0, 0), (9, 9)], [0], [], [2, 1, 3], 1),  # nothing ended yet: the least like it first
    ([(3, 0), (0, 3), (0, 0), (0, 5), (4, 0)], [2], [0, 1], [3, 4], 2),  # both of them together are why: that says nothing of the others
])
def test_inputs_like_the_one_that_never_ended_come_last(calls, hung, ended, order, safe):
    spec = {"skip": hung, "ended": ended}
    assert h.to_try(spec, rows(*calls)) == order
    assert h.to_try({**spec, "cautious": True}, rows(*calls)) == order[:safe]


@pytest.mark.parametrize("held, sizes", [
    ({"v": -7}, [0, 7, 0]),
    ({"f": "2.5"}, [2.5, 0, 0]),
    ({"f": "-inf"}, [0, float("inf"), 0]),
    ({"f": "nan"}, [0, 0, 0]),
    ({"v": "abc"}, [0, 0, 3]),
    ({"l": [{"v": 1}, {"v": "ab"}]}, [1, 0, 4]),
    ({"e": ["shop.models", "Size", "EXTRA_LARGE"]}, [0, 0, 0]),  # the names a recipe begins with aren't the input's
    ({"new": ["shop.models", "Cart", {"new": {"v": 5}, "f": {"v": 12}, "e": {"v": "xy"}}]}, [12, 0, 3]),  # a field may have any name
])
def test_how_big_an_input_is_goes_by_what_it_holds(held, sizes):
    assert h._sizes(held) == sizes


def test_all_are_tried_in_turn_where_none_hung_but_those_that_are_known():
    calls = rows((3,), (HUGE,), (5,), (LARGER,))
    assert h.to_try({}, calls) == [0, 1, 2, 3] and h.to_try({"ended": [0], "leave": [1]}, calls) == [2, 3]


# ---------------------------------------------------------------- one run of the harness

LOOPS = """import os
import time


def total(n: int) -> int:
    found = 0
    for i in range(n):
        found += i * i
    return found


def slow_sum(n: int) -> int:
    time.sleep(0.3)
    return sum(range(n))


def leap(n: int) -> int:
    for _ in range(n):
        pass
    return n + 1 if n < 1000 else 10 ** 12


def late(path: str) -> list:
    while path and not os.path.exists(path):
        time.sleep(0.001)
    return list(range(3000))
"""


def ran(folder: Path, inputs, **spec) -> tuple[dict, dict]:
    """What one run of the harness says of a function of LOOPS, and all that it saved. inputs: or what makes them of the file for that."""
    (folder / "app.py").write_text(LOOPS, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        out = ws.file("out")
        target = {"call_timeout": 0.5, "budget": 20.0, "repeat": 0, "inputs": inputs(out) if callable(inputs) else inputs, **spec}
        job = {"module": "app", "paths": [str(folder)], "sandbox": str(ws.scratch()), "out": str(out), "home": ws.home(folder, ["."], []), "targets": [target]}
        run = sandbox.run([sys.executable, str(ws.harness), str(ws.file("job", job))], folder, ws.env(), 60)
        assert out.is_file(), run.output[-2000:]
        found = json.loads(out.read_text(encoding="utf-8"))
        assert found["error"] is None, found["error"]
        return found["targets"][target["qualname"]], found
    finally:
        ws.cleanup()


def ends(entry: dict) -> list:
    return [outcome and outcome["k"] for outcome in entry["outcomes"]]


def test_a_run_that_goes_on_after_a_hang_calls_what_is_left_and_the_like_of_it_last(tmp_path):
    entry, found = ran(tmp_path, qualname="total", inputs=rows((3,), (HUGE,), (LARGER,), (5,)), skip=[1], ended=[0])
    assert ends(entry) == [None, "timeout", "timeout", "ok"] and entry["stopped_at"] == 2 and found["stopped"]
    assert entry["spent"] >= 0.5  # of its budget, which the next run goes on with
    entry, found = ran(tmp_path, qualname="total", inputs=rows((3,), (HUGE,), (LARGER,), (5,)), skip=[1], ended=[0], cautious=True)
    assert ends(entry) == [None, "timeout", None, "ok"] and found["done"]


def test_what_was_found_before_a_call_that_holds_the_interpreter_is_saved(tmp_path):
    # faulthandler ends such a run and writes nothing, so all the inputs before that call had to run again after each hang
    entry, found = ran(tmp_path, qualname="slow_sum", inputs=rows(*((n,) for n in range(9)), (10 ** 12,)))
    assert ends(entry)[:6] == ["ok"] * 6 and not found.get("done") and not found.get("stopped"), ends(entry)


# ---------------------------------------------------------------- a run that is being ended

def script(folder: Path, text: str, *args) -> tuple[int | None, str]:
    """How a script that has the harness as ``h`` ends, and what it prints."""
    path = folder / "script.py"
    path.write_text(f"import os, sys, threading, time\n\nsys.path.insert(0, sys.argv[1])\nimport llmproof_harness as h\n\n{text}", encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        run = sandbox.run([sys.executable, str(path), str(ws.bin), *(str(arg) for arg in args)], folder, ws.env(), 60)
        return run.code, run.output
    finally:
        ws.cleanup()


def test_a_call_that_ends_as_its_run_is_being_ended_waits_for_that(tmp_path):
    # From a run on Linux (CI, 28 December 2026): 'hello' * 2147483647 held the interpreter for a few seconds and ended by itself. The
    # watchdog was saving what the run had found, and so was the code that went on after the call, into the same file: the engine
    # could read none of it, and said that the module couldn't be imported.
    code, said = script(tmp_path, """
begun = threading.Event()

def on_timeout():
    print("saving", flush=True)
    begun.set()
    time.sleep(0.5)
    print("saved", flush=True)

dog = h.Watchdog(on_timeout)
dog.start()
dog.deadline = time.monotonic() + 0.1
begun.wait(30)  # the call
dog.deadline = None
print("went on", flush=True)
""")
    assert (code, said.split()) == (0, ["saving", "saved"])


def test_what_a_run_found_is_whole_though_its_last_call_ends_as_it_is_saved(tmp_path):
    # the last call ends as soon as the file is there that what the run found goes to first
    entry, found = ran(tmp_path, qualname="late", inputs=lambda out: rows(*[("",)] * 60, (f"{out}.tmp",)))
    assert found["stopped"] and entry["stopped_at"] == 60 and ends(entry) == ["ok"] * 60 + ["timeout"]


def test_a_save_that_fails_or_takes_long_costs_nothing(tmp_path):
    # Windows refuses to put a file in the place of one that another program reads at that moment, a virus scanner say; and the timer that
    # ends a call which holds the interpreter ran on while the results were saved
    (tmp_path / "app.py").write_text(LOOPS, encoding="utf-8")
    job, out = tmp_path / "job.json", tmp_path / "out"
    target = {"qualname": "slow_sum", "call_timeout": 0.5, "budget": 20.0, "inputs": rows(*((n,) for n in range(10)))}
    job.write_text(json.dumps({"module": "app", "paths": [str(tmp_path)], "sandbox": str(tmp_path / "own"), "out": str(out), "targets": [target],
                               "stuck": str(tmp_path / "stuck"), "at": str(tmp_path / "at")}), encoding="utf-8")
    (tmp_path / "own").mkdir()
    code, said = script(tmp_path, """
h.HARD_STOP = 1.0
real, times = os.replace, []

def replace(was, now):
    times.append(now)
    if len(times) == 2:  # the first while the calls go on
        time.sleep(2.5)
        raise PermissionError(13, "Access is denied")
    return real(was, now)

os.replace = replace
h.main(sys.argv[2])
print("saved", len(times), "times")
""", job)
    found = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0 and found.get("done") and ends(found["targets"]["slow_sum"]) == ["ok"] * 10, (code, said, found)


def test_a_run_whose_record_is_lost_goes_on_after_the_call_it_was_on(make_repo, monkeypatch):
    # It was on a call: so the module had imported, whatever became of the record
    run, lost = engine.sandbox.run, []

    def spoil(cmd, *more, **named):
        ended, path = run(cmd, *more, **named), Path(str(cmd[-1]))
        if "harness-job" in path.name and len(lost) < 2:
            job = json.loads(path.read_text(encoding="utf-8"))
            if bool(job["home"].get("base")) == bool(lost):  # the new version's first run, then the old one's
                Path(job["out"]).write_text('{"targets": {"added": ', encoding="utf-8")
                lost.append(job)
        return ended

    monkeypatch.setattr(engine.sandbox, "run", spoil)
    result = checked(make_repo, "def added(n: int) -> int:\n    return n + 1\n", "def added(n: int) -> int:\n    return n + 2\n")
    assert len(lost) == 2 and [(f.kind, f.call) for f in result.findings] == [("changed", "added(3)")], report.text(result)
    assert not any("import" in note for note in result.notes), result.notes


# ---------------------------------------------------------------- laws

def idem(entry: dict) -> list:
    """What each call says of the law that a second call changes nothing."""
    return [(outcome.get("law") or {}).get("idem") for outcome in entry["outcomes"]]


def test_a_law_that_broke_a_few_times_is_asked_no_more_once_its_calls_are_slow(tmp_path):
    entry, found = ran(tmp_path, qualname="slow_sum", inputs=rows((4,), (5,), (6,), (7,), (8,)), laws=True)
    assert found.get("done") and idem(entry) == ["broke"] * 3 + [None] * 2, (idem(entry), ends(entry))


@pytest.mark.parametrize("name, numbers, said", [
    ("total", (3, 4, 5, 100, 101, 102, 1000, 1001), ["broke"] * 3 + [None] * 5),  # total(total(1000)) loops 332,833,500 times
    ("leap", (3, 1000, 4), ["broke", None, "broke"]),  # quick up to there: no machine sees by the clock what comes next
])
def test_a_law_that_broke_is_not_asked_of_a_big_result(tmp_path, name, numbers, said):
    # A quick machine did total(total(100)) in less than LAW_QUICK, and then ran out of time on total(total(1000)) (CI, 28 December 2026)
    entry, found = ran(tmp_path, qualname=name, inputs=rows(*((n,) for n in numbers)), laws=True)
    assert found.get("done") and ends(entry) == ["ok"] * len(numbers), (ends(entry), found.get("stopped"))
    assert idem(entry) == said


def test_of_the_old_version_a_law_is_asked_until_it_first_breaks(tmp_path):
    entry, _ = ran(tmp_path, qualname="total", inputs=rows((0,), (3,), (4,), (5,)), laws=["idem"], first_break=True)
    assert [(outcome.get("law") or {}).get("idem") for outcome in entry["outcomes"]] == ["trivial", "broke", None, None]


# ---------------------------------------------------------------- what the old version is called with

def test_of_what_the_new_version_never_ended_on_the_old_one_is_called_with_two_small_inputs():
    # that it ends on those says it is the change that doesn't; a number in the billions says nothing
    calls = rows((3,), (HUGE,), (7,), (5,), (LARGER,), (9,), (4,), (-HUGE,))
    ended, hung = {"k": "ok", "v": {"v": 1}}, {"k": "timeout"}
    assert engine._not_worth({"inputs": calls, "outcomes": [ended, hung, hung, hung, None, hung, ended, hung]}) == [1, 4, 5, 7]
    assert engine._not_worth({"inputs": calls, "outcomes": [ended] * 8}) == []


@pytest.mark.parametrize("value, big", [(3, False), (10_000, False), (10_001, True), (-20_000, True), (2.5, False), (float("inf"), True), ("abc", False),
                                        ("a1000000", False), ("a" * 11_000, True), ([1, 2, 3], False), ([1, LARGER], True), ([0] * 2_000, True)])
def test_an_input_is_big_for_a_number_or_for_how_much_it_holds(value, big):
    assert engine._is_big([recipe(value)]) is big


# ---------------------------------------------------------------- whole checks

def jobs(monkeypatch) -> list[dict]:
    """The functions each run of the harness is asked for as a check goes on, with "old" for the old version's."""
    run, seen = engine.sandbox.run, []

    def spy(cmd, *more, **named):
        path = Path(str(cmd[-1]))
        if "harness-job" in path.name:
            job = json.loads(path.read_text(encoding="utf-8"))
            seen.extend(dict(spec, old=bool(job["home"].get("base")), planted="override" in job) for spec in job["targets"] if "watch" not in spec)
        return run(cmd, *more, **named)

    monkeypatch.setattr(engine.sandbox, "run", spy)
    return seen


def checked(make_repo, before: str, after: str, **options):
    repo = make_repo({"shop.py": before}, {"shop.py": after})
    return check(Options(path=str(repo), python=sys.executable, **{"jobs": 2, "mutants": False, "call_timeout": 0.5, **options}))


def tried(result) -> tuple[int, int]:
    """On how many inputs, and of how many, as a note says it."""
    (note,) = [note for note in result.notes if ": tried on " in note]
    done, _, of = note.partition(": tried on ")[2].split()[:3]
    return int(done), int(of)


TOTAL = "def total(n: int) -> int:\n    found = 0\n    for i in range(n):\n        found += i * i\n    return found\n"
STEPS = "def steps(n: int, by: int) -> list[int]:\n    found, at = [], 0\n    while at < n:\n        found.append(at)\n        at += by\n    return found\n"
ADDED = "def added(n: int) -> int:\n    return sum(range(n))\n"


def test_a_change_in_a_loop_is_proven_with_no_more_than_two_calls_that_hang(make_repo, monkeypatch):
    seen = jobs(monkeypatch)
    result = checked(make_repo, TOTAL, TOTAL.replace("i * i", "i * i * i"))
    assert [(f.kind, f.call) for f in result.findings] == [("changed", "total(3)")], report.text(result)
    done, of = tried(result)
    assert of > 100 and done > 0.8 * of, result.notes  # all but numbers in the billions
    whole = [spec for spec in seen if len(spec.get("inputs") or [None] * 200) > 20]
    assert len([spec for spec in whole if not spec["old"]]) <= 3 and len([spec for spec in whole if spec["old"]]) == 1, [
        (spec["old"], len(spec.get("inputs") or []), spec.get("skip")) for spec in whole]


def test_the_old_version_is_not_called_with_what_hung_nor_asked_for_a_law_that_held(make_repo, monkeypatch):
    seen = jobs(monkeypatch)
    result = checked(make_repo, TOTAL, TOTAL.replace("found += i * i", "found = found + i ** 2"))
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)
    (old,) = [spec for spec in seen if spec["old"]]
    asked = [old["inputs"][i][0]["v"] for i in range(len(old["inputs"])) if i not in old["leave"]]
    assert max(asked) < 2 ** 31 - 1 and len(asked) > 100, sorted(asked)[-5:]
    assert old["first_break"] and set(old["laws"]) <= {"idem"}, old["laws"]


def test_each_reason_for_a_hang_is_found_and_the_rest_is_tried(make_repo):
    # a step of 0, one below 0, and an end that is far off
    result = checked(make_repo, STEPS, STEPS.replace("found.append(at)\n        at += by", "found += [at]\n        at = at + by"))
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)
    done, of = tried(result)
    assert of > 100 and done > 0.4 * of, result.notes  # half the steps are below 0


def test_so_it_is_where_the_call_holds_the_interpreter(make_repo):
    result = checked(make_repo, ADDED, ADDED.replace("range(n)", "range(n + 1)"), examples=60)
    assert [(f.kind, f.call) for f in result.findings] == [("changed", "added(3)")], report.text(result)
    done, of = tried(result)
    assert done > 0.7 * of, result.notes


def test_a_function_with_slow_calls_says_on_how_many_inputs_it_was_tried(make_repo):
    # the time a function has was up, and nothing said that most inputs were left out
    slow = "import time\n\n\ndef waits(n: int) -> int:\n    time.sleep(0.2)\n    return n * 2\n"
    result = checked(make_repo, slow, slow.replace("n * 2", "2 * n"), function_budget=2.0, examples=60)
    assert result.verdict == "held", report.text(result)
    done, of = tried(result)
    assert 2 <= done <= 10 and of > 40, result.notes
    assert any("its calls are slow" in note for note in result.notes), result.notes


def test_a_planted_bug_that_loops_for_ever_costs_one_call_that_hangs_or_two(make_repo, monkeypatch):
    seen = jobs(monkeypatch)
    before = "def steps(n: int) -> int:\n    at = found = 0\n    while at < n:\n        found += at\n        at += 1\n    return found\n"
    result = checked(make_repo, before, before.replace("found += at", "found = found + at"), mutants=True, examples=40)
    planted = [spec for spec in seen if spec["planted"]]
    hangs = [sum(1 for spec in planted if spec.get("key") == key and spec.get("skip")) for key in {spec.get("key") for spec in planted}]
    assert planted and max(hangs) <= 1, (hangs, report.text(result))
