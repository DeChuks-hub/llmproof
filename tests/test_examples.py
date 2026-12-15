"""--task-examples: the example the intent shows, run on both versions (src/llmproof/examples.py)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import git
from llmproof import cli, examples, redact, report, sandbox
from llmproof.engine import Options, Result, check
from llmproof.intent import gather
from llmproof.taskchecks import Rejected

ISSUE = """total should add 10% tax.

```python
>>> from prices import total
>>> total([10.0])
11.0
>>> for p in [1, 2]:
...     print(p)
1
2
```

In IPython:

    In [1]: from prices import total

    In [2]: total([1.0,
       ...:        2.0])
    Out[2]: 3.3

    In [3]: %timeit total([1.0])
"""


def test_each_prompt_line_is_one_step_with_the_output_shown_under_it():
    steps = examples.transcripts(ISSUE)
    assert [(s.source, s.want, s.line) for s in steps] == [
        ("from prices import total", "", 4), ("total([10.0])", "11.0", 5),
        ("for p in [1, 2]:\n    print(p)", "1\n2", 7),  # the fence ends the output
        ("from prices import total", "", 15), ("total([1.0,\n       2.0])", "3.3", 17)]  # %timeit: not Python


def test_a_pull_requests_example_is_read_from_its_own_text_without_its_release_notes(make_repo, tmp_path,
                                                                                     monkeypatch):
    repo = make_repo({"a.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    body = ("Fixes the type.\n<details><summary>Release notes</summary>\n\n>>> upstream()\n1\n</details>\n"
            ">>> type(total([1]))\n<class 'float'>\n>>> url('https://example.com/a')\n'https://example.com/a'\n")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"title": "Totals are floats", "body": body}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    where, text = gather(repo, head).parts[-1]
    steps = examples.transcripts(text, where)
    assert [(s.source, s.want, s.place) for s in steps] == [  # the title is line 1, as on the page
        ("type(total([1]))", "<class 'float'>", "line 8 of the pull request"),
        ("url('https://example.com/a')", "'https://example.com/a'", "line 10 of the pull request")]


REJECTED = [
    (">>> import os", "line 1: import os"),
    (">>> from prices import total\n>>> open('x')", "line 2: the name open, which an example may not use"),
    (">>> (1).__class__", "the attribute .__class__"),
    (">>> from prices import _rate", "prices._rate"),
    (">>> from prices import total\n>>> total.cache = 1", "setting or deleting an attribute (.cache)"),
    (">>> __builtins__", "the name __builtins__"),
    (">>> _llmproof_seen", "the name _llmproof_seen"),
    (">>> type('A', (), {})", "line 1: type with other than one argument, which makes a class"),
    (">>> getattr(1, 'real')", "the name getattr"),
    (">>> import json\n>>> json.decoder", "line 2: json.decoder"),  # imported in one line, used in another
    (">>> import io\n>>> m = io\n>>> m.FileIO('x')", "line 2: io used other than as io.NAME"),
    (">>> from json import *", "from json import *"),
    (">>> from json import decoder", "json.decoder"),
    (">>> from . import x", "a relative import"),
    (">>> x = 1\n>>> del x", "Delete is not allowed"),
    (">>> import functools\n>>> @functools.cache\n... def f():\n...     pass", "a decorator"),
    (">>> class A:\n...     pass", "ClassDef is not allowed"),
    (">>> exit()", "the name exit"),
    # Python unbinds an except block's name as the block ends: here, the stand-in that refuses open, or makes no class
    (">>> try:\n...     1 / 0\n... except ZeroDivisionError as open:\n...     pass\n>>> open('prices.py')",
     "line 1: an exception caught as open, a builtin's name, which Python unbinds when the except block ends"),
    (">>> try:\n...     1 / 0\n... except ZeroDivisionError as type:\n...     pass\n>>> type('A', (), {})",
     "an exception caught as type"),
    (">>> x = '" + "a" * 20001 + "'", "it is longer than 20000 characters"),
    ("".join(f">>> x{n} = {n}\n" for n in range(81)), "at most 80 are run"),
]


@pytest.mark.parametrize("text, said", REJECTED)
def test_an_example_that_uses_anything_it_may_not_runs_none_of_it(text, said):
    with pytest.raises(Rejected, match=re.escape(said)):
        examples.allowed(examples.transcripts(text), {"prices"})


def test_doctests_blank_lines_skipped_lines_ipythons_outputs_and_lines_that_arent_python_3():
    text = ("    >>> print('a\\n\\nb')\n    a\n    <BLANKLINE>\n    b\n    >>> slow()  # doctest: +SKIP\n    1\n"
            "In [4]: grid(2)\nOut[4]:\narray([[0, 0],\n       [0, 0]])\n\n>>> print 'hi'\nhi\n>>> 1 + 1\n2\n")
    steps = examples.transcripts(text)
    assert [(s.source, s.want) for s in steps] == [
        ("print('a\\n\\nb')", "a\n<BLANKLINE>\nb"), ("grid(2)", "array([[0, 0],\n       [0, 0]])"),
        ("print 'hi'", "hi"), ("1 + 1", "2")]
    assert examples.folded(steps[0].want) == examples.folded("a\n\nb\n") == "a b"
    session = examples.allowed(steps, set())
    assert [s.source for s in session.steps] == ["print('a\\n\\nb')", "grid(2)", "1 + 1"]
    assert session.left_out == ["line 12"]  # Python 2's print: left out, and the rest still runs


def test_an_example_may_import_your_packages_numpy_and_safe_modules_and_use_names_it_binds():
    text = (">>> from sympy import *\n>>> x = Symbol('x')\n>>> type(x)\n>>> input = [2, 1]\n>>> sorted(input)\n"
            ">>> import numpy as np\n>>> import math\n>>> math.sqrt(4)")
    assert examples.allowed(examples.transcripts(text), {"sympy"}).modules == {"sympy", "numpy", "math"}


PRICES = '''import subprocess
import sys


class PriceError(Exception):
    pass


def total(prices: list) -> float:
    if isinstance(prices, str):
        raise PriceError("no prices")
    return sum(prices)


def label(price: float) -> str:
    return f"{price} EUR"


def tool_version() -> str:
    return subprocess.run([sys.executable, "--version"], capture_output=True, text=True).stdout
'''


def _shown(tmp_path: Path, text: str, packages: tuple = ("prices",)) -> list[str]:
    """What each line of an example showed, run as llmproof writes it (here without pytest or the guard)."""
    (tmp_path / "prices.py").write_text(PRICES, encoding="utf-8")
    session = examples.allowed(examples.transcripts(text), set(packages))
    (tmp_path / "example_run.py").write_text(examples.render(session), encoding="utf-8")
    (tmp_path / "show.py").write_text("import json\n\nimport example_run\n\nprint(json.dumps(example_run._llmproof_seen))\n",
                                      encoding="utf-8")
    run = subprocess.run([sys.executable, "show.py"], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                         check=True)
    return json.loads(run.stdout)


def test_each_line_shows_what_pythons_prompt_shows(tmp_path):
    text = (">>> from prices import total, PriceError\n>>> total([10.0])\n>>> for p in [1, 2]:\n...     p\n"
            "...     print('x', p)\n>>> 1; 2\n>>> total('a')\n>>> nothing\n>>> def f():\n...     5\n>>> f()\n>>> _\n"
            ">>> try:\n...     1 / 0\n... except ZeroDivisionError as e:\n...     e\n>>> (lambda x: x + 1)(1)\n")
    assert _shown(tmp_path, text) == [
        "", "10.0\n", "1\nx 1\n2\nx 2\n", "1\n2\n",  # a loop's values show too, and each of 1; 2
        "Traceback (most recent call last):\nprices.PriceError: no prices",
        "Traceback (most recent call last):\nNameError: name 'nothing' is not defined",
        "", "", "2\n",  # a function's own lines show nothing, None shows nothing, and _ is the last value shown
        "ZeroDivisionError('division by zero')\n", "2\n"]  # a value in an except block shows, and a lambda's


def test_a_builtin_an_example_may_not_use_refuses_however_the_example_reaches_it(tmp_path):
    text = (">>> [open for open in [1]]\n>>> open('prices.py')\n>>> input = [2, 1]\n>>> sorted(input)\n"
            ">>> type(1)\n>>> [type for type in [1]]\n>>> type('A', (), {})\n")
    shown = _shown(tmp_path, text)
    assert shown[1] == "Traceback (most recent call last):\nPermissionError: blocked by llmproof: calling open in a " \
                       "task example"  # the comprehension's open was its own; this one is Python's
    assert shown[3] == "[1, 2]\n" and shown[4] == "<class 'int'>\n"  # a name the example binds is the example's
    assert shown[6] == "Traceback (most recent call last):\nPermissionError: blocked by llmproof: making a class " \
                       "in a task example"


def test_a_step_reaches_only_your_packages_the_libraries_and_the_safe_modules_as_it_runs(tmp_path):
    (tmp_path / "tools.py").write_text("import io\nimport os\nfrom importlib import import_module\n"
                                       "from os import environ\n\nopener = open\n", encoding="utf-8")
    text = (">>> import prices, tools\n"
            ">>> prices.sys.modules['builtins'].getattr\n"  # what the allowlist can't see: prices imports sys
            ">>> from prices import sys\n>>> sys\n"  # refused, and never bound
            ">>> tools.opener('prices.py')\n>>> from tools import import_module\n"
            ">>> tools.io.StringIO('a').read()\n>>> tools.io.FileIO\n"  # io only as task checks may use it
            ">>> from tools import *\n>>> io.StringIO('b').read()\n>>> os\n>>> opener\n"  # left out of *
            ">>> prices.total([1.0, 2.0])\n>>> 'a,b'.split(',')\n")
    blocked = "Traceback (most recent call last):\nPermissionError: blocked by llmproof: reaching {} in a task example"
    assert _shown(tmp_path, text, ("prices", "tools")) == [
        "", blocked.format("the module sys"), blocked.format("the module sys"),
        "Traceback (most recent call last):\nNameError: name 'sys' is not defined",
        blocked.format("open"), blocked.format("import_module"), "'a'\n", blocked.format("io.FileIO"),
        "", "'b'\n", "Traceback (most recent call last):\nNameError: name 'os' is not defined",
        "Traceback (most recent call last):\nNameError: name 'opener' is not defined",
        "3.0\n", "['a', 'b']\n"]


def test_an_example_that_names_its_own_str_or_exception_still_shows_each_line(tmp_path):
    text = (">>> str, len, enumerate, Exception, PermissionError = 1, 2, 3, 4, 5\n>>> isinstance(int, type)\n"
            ">>> issubclass(bool, int)\n>>> 1 / 0\n>>> [0] * 600\n>>> object()\n")
    shown = _shown(tmp_path, text)
    assert shown[:4] == ["", "True\n", "True\n", "Traceback (most recent call last):\nZeroDivisionError: division by zero"]
    assert len(shown[4]) > 1800 and examples.folded(shown[5]).startswith("<object object at 0x...")

def _steps(*wants: str) -> list:
    return [examples.Step(f"f({n})", want, n) for n, want in enumerate(wants, 1)]


def _runs(*shown: str) -> list:
    return [{str(n): s for n, s in enumerate(shown, 1)}] * 2  # the same twice


def test_a_line_is_judged_by_what_it_shows_and_what_each_version_gave():
    found = examples.judge(_steps("11.0", "2", "'x'", "5", "0x7f12ab34cd56", "[1, ...]", ""),
                           _runs("10.0\n", "1\n", "'x'\n", "5\n", "1\n", "1\n", "1\n"),
                           _runs("11.0\n", "3\n", "'y'\n", "5\n", "2\n", "2\n", "2\n"))
    assert [i["line"] for i in found["confirmed"]] == [1]  # gives what it shows, where the old code didn't
    assert [(i["line"], i["old"], i["new"]) for i in found["differs"]] == [(2, "1", "3")]
    assert found["as_shown"] == 2 and not found["unchanged"]  # 'x' and 5: what the old code gives
    assert found["changed"] and not found["leaves_it"]  # an address, a "...", or no output: not compared


def test_an_example_left_as_it_was_is_said_only_when_nothing_in_it_changed():
    left = examples.judge(_steps("11.0", ""), _runs("10.0", "1"), _runs("10.0", "1"))
    assert [i["line"] for i in left["unchanged"]] == [1] and left["leaves_it"] and not left["changed"]
    moved = examples.judge(_steps("11.0", ""), _runs("10.0", "1"), _runs("10.0", "2"))
    assert moved["unchanged"] and not moved["leaves_it"]  # something changed: the example may show another version


def test_a_line_that_isnt_steady_or_names_what_neither_version_has_isnt_judged():
    unsteady = examples.judge(_steps("2", "3"), [{"1": "1", "2": "1"}, {"1": "5", "2": "1"}], [None, None])
    assert unsteady["unsteady"] == 2 and not unsteady["changed"]  # a run that didn't finish judges nothing either
    missing = "Traceback (most recent call last):\nNameError: name 'g' is not defined"
    unfit = examples.judge(_steps("3"), _runs(missing), _runs(missing))
    assert unfit["unfit"] == 1 and not unfit["unchanged"] and not unfit["leaves_it"]


def test_an_output_too_long_to_keep_is_told_apart_by_its_digest(tmp_path):
    (tmp_path / "test_long.py").write_text(examples.render(examples.Session(steps=[
        examples.Step("'a' * 2500 + 'b'", "", 1), examples.Step("'c' * 2500 + 'b'", "", 2)])), encoding="utf-8")
    ws = sandbox.Workspace()  # the plugin, recording as llmproof's runs record, with the guard on
    record = ws.file("outcomes")
    try:
        run = sandbox.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                           "-c", str(ws.dir / "pytest.ini"), "--rootdir", str(tmp_path), str(tmp_path / "test_long.py")],
                          ws.scratch(), ws.env({"LLMPROOF_GUARD": "1", "LLMPROOF_OUTCOMES": str(record)}), 120)
        assert record.is_file(), run.output[-3000:]
        said = json.loads(record.read_text(encoding="utf-8"))["tests"]["test_long.py::test_task_example"]["properties"]
    finally:
        ws.cleanup()
    assert said["1"].startswith("[") and said["1"].endswith("ab'\n") and said["1"] != said["2"]
    assert said["1"][-2000:] == said["2"][-2000:].replace("c", "a")


def test_an_error_is_compared_by_its_last_line_without_its_module():
    shown = ('Traceback (most recent call last):\n  File "<stdin>", line 1, in <module>\n'
             "sympy.core.sympify.SympifyError: SympifyError: 'x'")
    found = examples.judge(_steps(shown), _runs("1"),
                           _runs("Traceback (most recent call last):\nsympy.core.sympify.SympifyError: "
                                 "SympifyError: 'x'"))
    assert [i["line"] for i in found["confirmed"]] == [1]
    assert examples.folded("Traceback (most recent call last):\nmod.NotAnError: x") == "NotAnError: x"


def test_a_blocked_line_stops_the_judging():
    found = examples.judge(_steps("1", "2"), _runs("1", "PermissionError: blocked by llmproof: writing a file in a "
                                                       "task check"), _runs("2", "3"))
    assert found["blocked"] == {"line": 2, "where": "", "why": "writing a file"} and not found["confirmed"]


def test_what_task_examples_say_is_redacted_like_the_rest_of_a_report():
    result = Result(base="HEAD")
    secret = "ghp_" + "a1" * 18
    result.task_examples = {"state": "ran", "confirmed": [{"line": 1, "source": "key()", "new": secret}]}
    result.task_checks = {"state": "ran", "failing": [{"failure": f"assert '{secret}' == 'x'"}]}
    assert redact.result(result) == 2
    assert secret not in json.dumps(report.to_json(result))


TAXED = PRICES.replace("return sum(prices)", "return round(sum(prices) * 1.1, 2)")
EXAMPLE = """total should add 10% tax.

```python
>>> from prices import total, label
>>> total([10.0])
11.0
>>> label(2.5)
'2.5 EUR'
>>> total([])
0
```
"""


def test_task_examples_run_on_both_versions_and_say_what_the_change_did(make_repo):
    repo = make_repo({"prices.py": PRICES}, {"prices.py": TAXED})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                           intent=EXAMPLE, session=False))
    found = result.task_examples
    assert found["state"] == "ran" and (found["lines"], found["stated"]) == (4, 3), found
    assert [(i["line"], i["old"], i["new"]) for i in found["confirmed"]] == [(5, "10.0", "11.0")]
    assert found["as_shown"] == 2 and found["changed"] and not found["leaves_it"] and not found["stopped"]
    assert result.verdict == "held"  # reported, never counted
    text = report.text(result)
    assert "Task examples: llmproof ran the example in --intent (4 lines; 3 show an output) twice on each version." \
        in text
    assert "line 5, total([10.0]): gives 11.0, as the intent shows; the old code gave 10.0" in text
    # The JSON a pull-request comment is made from, read back as untrusted: the same lines, in code spans
    markdown = report.markdown(report.from_json(json.loads(json.dumps(report.to_json(result)))))
    assert "- line 5, `total([10.0])`: gives `11.0`, as the intent shows; the old code gave `10.0`" in markdown


def test_a_change_that_leaves_the_tasks_example_as_it_was_is_said_plainly(make_repo):
    negative = PRICES.replace("    return sum(prices)", "    if any(p < 0 for p in prices):\n"
                                                         "        raise PriceError('a negative price')\n"
                                                         "    return sum(prices)")
    repo = make_repo({"prices.py": PRICES}, {"prices.py": negative})
    found = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                          intent=EXAMPLE, session=False))
    assert found.task_examples["leaves_it"] and [i["line"] for i in found.task_examples["unchanged"]] == [5]
    text = report.text(found)
    assert "line 5, total([10.0]): still gives 10.0; the intent shows 11.0" in text
    assert "the change may not do what the task asks" in text and found.verdict == "held"


def test_an_example_that_takes_a_blocked_step_or_uses_what_it_may_not_is_not_judged(make_repo):
    repo = make_repo({"prices.py": PRICES}, {"prices.py": TAXED})
    blocked = ">>> from prices import tool_version, total\n>>> tool_version()\n'Python 3'\n>>> total([10.0])\n11.0\n"
    found = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                          intent=blocked, session=False))
    assert found.task_examples["blocked"] == {"line": 2, "where": "--intent", "why": "starting a process"}, \
        found.task_examples
    assert not found.task_examples["confirmed"]  # what came after it ran without what it would have done
    assert "blocked: line 2 tried starting a process, which an example may not do" in report.text(found)
    hostile = ">>> import os\n>>> os.remove('prices.py')\n"
    found = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                          intent=hostile, session=False))
    assert found.task_examples["state"] == "rejected" and (repo / "prices.py").exists()
    assert "Task examples: the intent's example didn't run: line 1 of --intent: import os" in report.text(found)
    plain = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                          intent="total adds 10% tax.", session=False))
    assert plain.task_examples["state"] == "none"


def test_an_example_cant_turn_the_guard_off_through_a_module_of_yours(make_repo):
    repo = make_repo({"prices.py": PRICES}, {"prices.py": TAXED})
    reach = (">>> import prices\n"  # prices imports sys: from there, the guard's own switch (found 15 December)
             ">>> prices.sys.modules['builtins'].getattr(prices.sys.modules['llmproof_plugin'], '_guarding')[0] = False\n"
             ">>> prices.tool_version()\n'Python 3'\n")
    found = check(Options(path=str(repo), python=sys.executable, examples=10, mutants=False, task_examples=True,
                          intent=reach, session=False))
    assert found.task_examples["blocked"] == {"line": 2, "where": "--intent", "why": "reaching the module sys"}, \
        found.task_examples
    assert "blocked: line 2 tried reaching the module sys, which an example may not do" in report.text(found)


def test_task_examples_is_a_flag_of_check_and_review():
    for command in ("check", "review"):
        args = cli._parser().parse_args([command, "--task-examples"])
        assert cli._options(args).task_examples


def test_the_report_says_when_nothing_changed_and_names_the_part_of_the_intent_when_there_are_several():
    result = Result(base="HEAD", changed=["prices.total"])
    result.task_examples = {"state": "ran", "lines": 2, "stated": 1, "sources": ["--intent"], "as_shown": 1,
                            "changed": False, "leaves_it": False, "stopped": [], "unsteady": 0, "left_out": 1}
    text = report.text(result)
    assert "ran the example in --intent (2 lines; 1 shows an output)" in text and "1 line shows what the old" in text
    assert "nothing in the example gives a different output on your code" in text
    assert "may not do what the task asks" not in text and "1 line is not Python 3, so it was left out" in text
    result.task_examples = {"state": "ran", "lines": 3, "stated": 2, "sources": ["pull request", "commit messages"],
                            "changed": True, "stopped": ["it didn't finish in 60 s on the old code"], "unsteady": 1,
                            "left_out": 2,
                            "differs": [{"line": 3, "where": "commit messages", "source": "f(1,\n  2)", "shown": "2",
                                         "old": "1", "new": "5" * 90}]}
    text = report.text(result)
    assert "ran the examples in the pull request and the commit messages (3 lines; 2 show an output)" in text
    assert f"line 3 of the commit messages, f(1, ...: gives {'5' * 80} ..., not what the intent shows (2); " \
           "the old code gave 1" in text
    assert "it didn't finish in 60 s on the old code" in text and "1 line didn't give the same output twice" in text
    assert "nothing in the example gives a different output" not in text
    assert "2 lines are not Python 3, so they were left out" in text
