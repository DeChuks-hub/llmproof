"""Your tests are proof whatever changed: a test that passes on the old code and fails on the change is a finding
("breaks"), whether or not llmproof could call what changed.

Found on 23 December 2026 by trying 13 changes that break a small project in a blatant way, each with a test of the
project's that shows it: llmproof ran the tests only when it could call a changed function itself, so 12 of the 13 were
HELD, a syntax error and a deleted module among them.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import report
from llmproof.engine import Options, check


def _check(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, **options))


def _broken(result) -> list:
    return [(f.call, f.function) for f in result.findings if f.kind == "breaks"]


TOKEN = """import random


def token(n: int) -> str:
    return "".join(random.choice("abc") for _ in range(min(n, 9)))
"""
TOKEN_TEST = "from tokens_ import token\n\n\ndef test_length():\n    assert len(token(5)) == 5\n"


def test_your_tests_run_when_llmproof_can_run_none_of_the_changed_functions(make_repo):
    # Its results are random, so llmproof can compare none of them; your test can tell that they are too short.
    files = {"tokens_.py": TOKEN, "test_tokens.py": TOKEN_TEST}
    result = _check(make_repo(files, {"tokens_.py": TOKEN.replace("min(n, 9)", "min(n, 9) - 1")}))
    assert _broken(result) == [("test_tokens.py::test_length", "tokens_.token")], result.notes
    assert any(n.startswith("skipped tokens_.token: it gives different results") for n in result.notes), result.notes
    # and a change your tests find nothing wrong with is no finding: the summary says what ran, and what didn't
    held = _check(make_repo(files, {"tokens_.py": TOKEN.replace('"abc"', '"abcd"')}, "held"))
    assert held.verdict == "held" and (held.stats.functions, held.stats.tests, held.stats.covering) == (0, 1, 1)
    assert report.summary(held) == ("HELD: llmproof could not run the changed function itself; the notes say why. Your 1 "
                                    "test ran, 1 of them through it, and none shows that the change broke it.")
    assert not any("planted" in n for n in held.notes), held.notes


SETTINGS = "RETRIES = 3\nTIMEOUT = 10\n"
CLIENT = "import settings\n\n\ndef waits() -> list:\n    return [2 ** n for n in range(settings.RETRIES)]\n"
CLIENT_TEST = "from client import waits\n\n\ndef test_waits():\n    assert waits() == [1, 2, 4]\n"
TREE = ("class Tree:\n    class Node:\n        def __init__(self, v):\n            self.v = v\n\n"
        "        def twice(self):\n            return self.v * 2\n")
CART = ("class Cart:\n    def __init__(self):\n        self._n = 0\n\n    @property\n    def n(self):\n        return self._n\n\n"
        "    @n.setter\n    def n(self, v):\n        self._n = max(0, v)\n")
SLUG = "def slug(s: str) -> str:\n    return s.lower().replace(' ', '-')\n"
POSTS = "def url(title: str) -> str:\n    from helpers import slug\n    return '/p/' + slug(title)\n"
POSTS_TEST = "from posts import url\n\n\ndef test_url():\n    assert url('A B') == '/p/a-b'\n"
OUTSIDE = {
    # a constant another module's function uses
    "constant": ({"settings.py": SETTINGS, "client.py": CLIENT, "test_client.py": CLIENT_TEST},
                 {"settings.py": SETTINGS.replace("RETRIES = 3", "RETRIES = 0")},
                 "test_client.py::test_waits", "settings", "settings.py", 1),
    # code llmproof can't call: a lambda with no name of its own, a nested class's method, a setter
    "lambda": ({"ops.py": "OPS = {'double': lambda x: x * 2}\n",
                "test_ops.py": "from ops import OPS\n\n\ndef test_double():\n    assert OPS['double'](2) == 4\n"},
               {"ops.py": "OPS = {'double': lambda x: x * 3}\n"}, "test_ops.py::test_double", "ops", "ops.py", 1),
    "nested-class": ({"tree.py": TREE, "test_tree.py": "from tree import Tree\n\n\ndef test_twice():\n"
                                                      "    assert Tree.Node(2).twice() == 4\n"},
                     {"tree.py": TREE.replace("self.v * 2", "self.v * 3")},
                     "test_tree.py::test_twice", "tree", "tree.py", 7),
    "setter": ({"cart.py": CART, "test_cart.py": "from cart import Cart\n\n\ndef test_n():\n    c = Cart()\n    c.n = -5\n"
                                                 "    assert c.n == 0\n"},
               {"cart.py": CART.replace("max(0, v)", "v")}, "test_cart.py::test_n", "cart", "cart.py", 11),
    # a module the change deleted, or renamed, which another still imports as it runs
    "deleted-module": ({"helpers.py": SLUG, "posts.py": POSTS, "test_posts.py": POSTS_TEST}, {"helpers.py": None},
                       "test_posts.py::test_url", "helpers", "helpers.py", 1),
    "renamed-module": ({"helpers.py": SLUG, "posts.py": POSTS, "test_posts.py": POSTS_TEST},
                       {"helpers.py": None, "slugs.py": SLUG}, "test_posts.py::test_url", "helpers", "helpers.py", 1),
    "deleted-package": ({"text/__init__.py": "from .slugs import slug\n", "text/slugs.py": SLUG,
                         "posts.py": POSTS.replace("helpers", "text"), "test_posts.py": POSTS_TEST},
                        {"text/__init__.py": None, "text/slugs.py": None},
                        "test_posts.py::test_url", "text", "text/__init__.py", 1),
}


@pytest.mark.parametrize("case", OUTSIDE)
def test_a_test_broken_by_code_outside_functions_is_proven(make_repo, case):
    files, changes, test, module, rel, line = OUTSIDE[case]
    result = _check(make_repo(files, changes))
    assert _broken(result) == [(test, module)], result.notes
    assert [(f.file, f.line) for f in result.findings if f.kind == "breaks"] == [(rel, line)]
    assert module in result.modules and module not in result.changed


def test_a_test_broken_by_a_lambda_that_has_a_name_is_proven_by_that_name(make_repo):
    # it was "ops", a change outside functions, until such a lambda was called as a function is (27 December 2026)
    files = {"ops.py": "double = lambda x: x * 2\n", "test_ops.py": "from ops import double\n\n\ndef test_double():\n    assert double(2) == 4\n"}
    result = _check(make_repo(files, {"ops.py": "double = lambda x: x * 3\n"}))
    assert _broken(result) == [("test_ops.py::test_double", "ops.double")], result.notes
    assert {(f.file, f.line) for f in result.findings} == {("ops.py", 1)}
    assert result.changed == ["ops.double"] and not result.modules


def test_a_change_outside_functions_your_tests_find_nothing_wrong_with_is_held_and_says_what_ran(make_repo):
    files = {"settings.py": SETTINGS, "client.py": CLIENT, "test_client.py": CLIENT_TEST}
    held = _check(make_repo(files, {"settings.py": SETTINGS.replace("TIMEOUT = 10", "TIMEOUT = 20")}))
    assert held.verdict == "held" and not held.findings and held.stats.tests == 1, held.notes
    assert report.summary(held).startswith("HELD: the change is outside functions, in settings, so llmproof couldn't "
                                           "call it. Your 1 test ran, and none shows that the change broke it.")
    assert "1 changed module, compared with" in report.text(held)
    assert report.from_json(report.to_json(held)).modules == ["settings"]
    # a comment, or a docstring, changes nothing to check, and neither does a new module: no test of yours runs for them
    for name, change in (("comment", {"settings.py": "# how often\n" + SETTINGS}),
                         ("new", {"limits.py": "LIMIT = 3\n"})):
        nothing = _check(make_repo(files, change, name))
        assert nothing.modules == [] and nothing.stats.tests == 0
        assert report.summary(nothing).startswith("HELD: nothing to check"), report.summary(nothing)


@pytest.mark.parametrize("broken, error", [
    ("RETRIES = 3\nTIMEOUT = = 10\n", "SyntaxError: invalid syntax"),
    ("RETRIES = 3\nTIMEOUT = ten\n", "NameError: name 'ten' is not defined"),
], ids=["syntax", "name"])
def test_a_module_the_change_stops_from_importing_is_proven_with_no_function_changed(make_repo, broken, error):
    # The change is the module's own code, or leaves it with no code at all that parses: nothing of it can be called
    repo = make_repo({"settings.py": SETTINGS, "client.py": CLIENT}, {"settings.py": broken})
    for _ in range(2):  # the second run picks the finding up from the first one's session
        result = _check(repo)
        assert [(f.kind, f.function, f.file, f.line) for f in result.findings] == [
            ("changed", "settings", "settings.py", 2)], (result.stopped, result.notes)
        assert result.findings[0].actual.startswith(f"raised {error}")
        assert "import settings" in result.findings[0].test_source


# A package outside the project, and one that needs a driver to load
SHELF = """class Full(Exception):
    pass


def table(**columns):
    if "id" not in columns:
        raise TypeError("a table needs an id")
    return columns


def connect():
    raise RuntimeError("the server isn't running")


def room():
    raise Full("no room left")


def fast():
    raise AssertionError("shelf wasn't built with CUDA")
"""
DRIVER = "def start():\n    raise RuntimeError('no driver on this machine')\n\n\nstart()\n"
# Module -> its text before the change and after it, the error, and the lines a finding may name (a decorator's, or its class's).
# Python's own library raises the error, or a package does, for how your code uses it: no line of yours.
NO_LONGER_LOADS = {
    "item": ("from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str\n    price: int = 0\n",
             "from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str = ''\n    price: int = 0\n    sku: str\n",
             "TypeError: non-default argument 'sku' follows default argument", {4, 5}),
    "colour": ("import enum\n\n\n@enum.unique\nclass Colour(enum.Enum):\n    RED = 1\n    BLUE = 2\n",
               "import enum\n\n\n@enum.unique\nclass Colour(enum.Enum):\n    RED = 1\n    BLUE = 1\n",
               "ValueError: duplicate values found in <enum 'Colour'>: BLUE -> RED", {4, 5}),
    "word": ("import re\n\nWORD = re.compile(r'(\\w+)')\n", "import re\n\nWORD = re.compile(r'(\\w+')\n",
             "missing ), unterminated subpattern at position 0", {3}),
    "limits": ("import json\n\nLIMITS = json.loads('{\"a\": 1}')\n", "import json\n\nLIMITS = json.loads(\"{'a': 1}\")\n",
               "json.decoder.JSONDecodeError: Expecting property name enclosed in double quotes", {3}),
    "options": ("import argparse\n\nOPTIONS = argparse.ArgumentParser()\nOPTIONS.add_argument('-v')\n",
                "import argparse\n\nOPTIONS = argparse.ArgumentParser()\nOPTIONS.add_argument('-v')\nOPTIONS.add_argument('-v')\n",
                "argparse.ArgumentError: argument -v: conflicting option string: -v", {5}),
    "stock": ("import shelf\n\nSTOCK = shelf.table(id=1, name='')\n", "import shelf\n\nSTOCK = shelf.table(name='')\n",
              "TypeError: a table needs an id", {3}),
}
# Module -> what it is changed to: this machine may be why it doesn't load, or is
NOT_HERE = {
    "drives": "import driver\n\nNAME = driver.__name__\n",
    "serves": "import shelf\n\nNAME = shelf.connect()\n",
    "holds": "import shelf\n\nNAME = shelf.room()\n",
    "learns": "import shelf\n\nNAME = shelf.fast()\n",
    "rates": "from urllib.request import urlopen\n\nNAME = urlopen('http://rates.example.com/latest').read()\n",
    "config": "import configparser\n\nCONFIG = configparser.ConfigParser()\nCONFIG.read('settings.ini')\nNAME = CONFIG['app']['name']\n",
}


@pytest.fixture
def packages(tmp_path, monkeypatch):
    """Installed packages, as far as llmproof can tell: outside the project."""
    folder = tmp_path / "lib" / "site-packages"
    folder.mkdir(parents=True)
    (folder / "shelf.py").write_text(SHELF, encoding="utf-8")
    (folder / "driver.py").write_text(DRIVER, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(folder))


def test_a_module_that_no_longer_loads_is_proven_wherever_the_error_was_raised(make_repo, packages):
    # Nothing imports the first ones, and each only defines things, as it did before the change: loading one runs nothing else.
    # Found on 23 December 2026: of seven changes like these, llmproof had proven none.
    uses = "".join(f"import {name}\n" for name in ("stock", *NOT_HERE))
    old = {"uses.py": uses, **{f"{name}.py": case[0] for name, case in NO_LONGER_LOADS.items()},
           **{f"{name}.py": "NAME = 'x'\n" for name in NOT_HERE}}
    new = {**{f"{name}.py": case[1] for name, case in NO_LONGER_LOADS.items()}, **{f"{name}.py": text for name, text in NOT_HERE.items()}}
    result = _check(make_repo(old, new), mutants=False)
    found = {f.function: f for f in result.findings}
    assert sorted(found) == sorted(NO_LONGER_LOADS), (result.stopped, result.notes)
    for name, (_, _, error, lines) in NO_LONGER_LOADS.items():
        assert (found[name].kind, found[name].file) == ("changed", f"{name}.py")
        assert error in found[name].actual and found[name].line in lines, (found[name].actual, found[name].line)
    notes = "\n".join(result.notes)
    # A package that can't load here, or whose own error your code meets, may be this machine's doing
    assert "could not import drives: RuntimeError: no driver on this machine (raised at drives.py:1)" in notes, notes
    assert "could not import serves: RuntimeError: the server isn't running (raised at serves.py:3)" in notes, notes
    assert "could not import holds: shelf.Full: no room left (raised at holds.py:3)" in notes, notes
    # and these are: a graphics card, another machine, which llmproof doesn't let your code reach, and a file
    assert "(raised at learns.py:3). It needs a graphics card, which this machine lacks or which isn't set up here" in notes, notes
    assert "It needs an answer from rates.example.com, which llmproof doesn't let your code reach" in notes, notes
    assert "could not import config: KeyError: 'app' (raised at config.py:5). It needs the file settings.ini" in notes, notes


def test_a_check_that_stops_says_when_it_cant_tell_whose_error_it_was(make_repo, packages):
    double = "def double(n: int) -> int:\n    return n * 2\n"
    serves = "import shelf\n\nSERVER = shelf.connect()\n\n\n" + double.replace("n * 2", "n + n")
    result = _check(make_repo({"app.py": double}, {"app.py": serves}))
    assert not result.findings and result.stopped, result.findings
    assert result.stopped.endswith("app: RuntimeError: the server isn't running (raised at app.py:3). The error was raised "
                                   "outside your code, so llmproof can't tell whether the change or this machine is why."), result.stopped


ADD = "\n\n\ndef add(items: list, item: str) -> list:\n    return items + [item]\n"
ITEM = "from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str = ''\n    sku: str\n"


def test_a_new_file_that_cannot_load_is_proven(make_repo, packages):
    # Found on 23 December 2026: a new file with no function in it was "nothing to check", and one with functions was at most
    # named in a note, beside a change that is fine. Neither has an old version to be compared with.
    app = "import argparse\n\nOPTIONS = argparse.ArgumentParser()\n\n\ndef price(n: int) -> int:\n    return n * 2\n"
    twice = "OPTIONS = argparse.ArgumentParser()\nOPTIONS.add_argument('-v')\nOPTIONS.add_argument('-v')\n"
    new = {"schemas.py": ITEM,  # no function in it
           "cart.py": "from collections import namedtuple\n\nLine = namedtuple('Line', 'item item')" + ADD,
           "words.py": "from pathlib import Path\n\nWORDS = (Path(__file__).parent / 'words.txt').read_text()" + ADD,  # not in the change
           "app.py": app.replace("OPTIONS = argparse.ArgumentParser()\n", twice) + ADD,  # an old file, with a new function only
           "limits.py": "LIMITS = {'a': 1}\n",
           # This machine may be why these can't load: a variable, a package, and what your own code says it needs
           "key.py": "import os\n\nKEY = os.environ['LLMPROOF_NOT_SET_KEY']" + ADD,
           "drives.py": "import driver" + ADD,
           "ready.py": "import os\n\nif not os.environ.get('LLMPROOF_NOT_SET_URL'):\n    raise ValueError('set LLMPROOF_NOT_SET_URL first')" + ADD,
           # Nothing imports this one, which does something as it loads: it is never run
           "tool.py": "import shelf\n\nshelf.table()\n"}
    result = _check(make_repo({"app.py": app}, new), mutants=False)
    assert sorted((f.kind, f.function, f.file) for f in result.findings) == [
        ("changed", "app", "app.py"), ("crash", "cart", "cart.py"), ("crash", "schemas", "schemas.py"),
        ("crash", "words", "words.py")], (result.stopped, result.notes, [f.actual for f in result.findings])
    found = {f.function: f for f in result.findings}
    assert [found[name].line for name in ("app", "cart", "words")] == [5, 3, 3] and found["schemas"].line in (4, 5)
    assert "TypeError: non-default argument 'sku' follows default argument" in found["schemas"].actual
    assert ("before", "not there: the change adds this file") in found["schemas"].facts
    assert "import schemas" in found["schemas"].test_source and result.modules == ["schemas"]
    notes = "\n".join(result.notes)
    assert "could not import key: KeyError: 'LLMPROOF_NOT_SET_KEY' (raised at key.py:3). It needs the environment variable" in notes, notes
    assert "could not import drives: RuntimeError: no driver on this machine" in notes, notes
    assert "could not import ready: ValueError: set LLMPROOF_NOT_SET_URL first" in notes and "tool" not in notes, notes


def test_a_change_of_one_new_file_with_no_function_is_checked_by_loading_it(make_repo):
    repo = make_repo({"app.py": "NAME = 'x'\n"}, {"schemas.py": ITEM})
    for _ in range(2):  # the second run picks the finding up from the first one's session
        broken = _check(repo)
        assert [(f.kind, f.function) for f in broken.findings] == [("crash", "schemas")], (broken.stopped, broken.notes)
        assert report.summary(broken).startswith("PROVEN: 1 proof") and broken.modules == ["schemas"], report.summary(broken)
    fine = _check(make_repo({"app.py": "NAME = 'x'\n"}, {"schemas.py": ITEM.replace(" = ''", "")}, "fine"))
    assert not fine.findings and not fine.stopped and report.summary(fine).startswith("HELD: nothing to check"), fine.notes


HELPERS = SLUG + "\n\ndef keep(x: int) -> int:\n    return x\n"
KEPT = "def keep(x: int) -> int:\n    return x\n"  # slug deleted
EARLY = "from helpers import slug\n\n\ndef url(title: str) -> str:\n    return '/p/' + slug(title)\n"


def test_a_test_file_the_change_stops_from_loading_is_proven_once_for_each_cause(make_repo):
    # posts.py still imports the function the change deleted: neither test file that imports posts can be loaded, and
    # nothing of llmproof's own ran, as posts.py does something as it loads and only your tests import it (callers.py).
    # A test file that can't be loaded on either version proves nothing.
    files = {"helpers.py": HELPERS, "posts.py": EARLY + "\n\nprint('loaded')\n", "test_posts.py": POSTS_TEST,
             "test_urls.py": POSTS_TEST.replace("test_url", "test_again"),
             "test_missing.py": "import not_installed_anywhere\n\n\ndef test_it():\n    assert True\n"}
    result = _check(make_repo(files, {"helpers.py": KEPT}))
    assert _broken(result) == [("test_posts.py", "helpers")], result.notes
    found = result.findings[0]
    facts = dict(found.facts)
    assert len(result.findings) == 1 and found.command == "python -m pytest test_posts.py"
    assert found.actual.startswith("ImportError: cannot import name 'slug' from 'helpers'")
    assert facts["your tests"] == "test_posts.py can't be loaded, so none of its tests can run"
    assert facts["on the old code"].startswith("it loads, and 1 test in it passes (")
    assert facts["where"] == "posts.py, line 1" and facts["stops too"] == "1 more test file: test_urls.py"
    assert facts["deleted"] == "this change removed slug from helpers.py, but the import still needs it"
    assert result.stats.left_out == {"test_missing.py": "fails on the old code too"}
    assert any(n.startswith("1 test file could not be imported here, so its tests were left out (test_missing.py: ")
               for n in result.notes), result.notes


def test_a_module_that_no_longer_imports_names_the_test_files_it_stops(make_repo):
    # one cause, one finding: the module's own
    files = {"calc.py": "def double(x: int) -> int:\n    return x * 2\n",
             "test_calc.py": "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"}
    result = _check(make_repo(files, {"calc.py": "def double(x: int) -> int:\n    return x *\n"}))
    assert [(f.kind, f.function, f.line) for f in result.findings] == [("changed", "calc", 2)], result.notes
    assert ("your tests", "test_calc.py can't be loaded, so none of its tests can run") in result.findings[0].facts


def test_an_untouched_module_the_change_breaks_names_the_test_files_it_stops(make_repo):
    # posts.py is in no diff: its finding is that it still imports what the change deleted (callers.py)
    files = {"helpers.py": HELPERS, "posts.py": EARLY, "test_posts.py": POSTS_TEST}
    result = _check(make_repo(files, {"helpers.py": KEPT}))
    assert [(f.kind, f.function, f.file, f.line) for f in result.findings] == [("caller", "posts", "posts.py", 1)], result.notes
    assert ("your tests", "test_posts.py can't be loaded, so none of its tests can run") in result.findings[0].facts


def test_a_conftest_the_change_stops_from_loading_is_proven(make_repo):
    # pytest stops before any test, as it loads conftest.py
    app = "def create_app() -> dict:\n    return {}\n\n\ndef version() -> int:\n    return 1\n"
    files = {"app.py": app, "tests/test_app.py": "def test_app(app):\n    assert app == {}\n",
             "tests/conftest.py": "import pytest\n\nfrom app import create_app\n\n\n@pytest.fixture\ndef app():\n"
                                  "    return create_app()\n"}
    result = _check(make_repo(files, {"app.py": app.replace("create_app", "make_app")}))
    assert ("tests/conftest.py", "app.make_app") in _broken(result), (result.notes, result.stopped)
    found = next(f for f in result.findings if f.kind == "breaks")
    assert found.command == "python -m pytest" and "cannot import name 'create_app' from 'app'" in found.actual
    assert dict(found.facts)["your tests"] == "none can run: pytest stops as it loads tests/conftest.py"


def test_your_tests_run_once_with_planted_bugs_off(make_repo):
    # `llmproof install aider` writes --no-mutants, and MCP's mutants: false is the same: a change that breaks a test of
    # yours was HELD there without a word, as only the tests the change added ran.
    files = {"settings.py": SETTINGS, "client.py": CLIENT, "test_client.py": CLIENT_TEST}
    result = _check(make_repo(files, {"settings.py": SETTINGS.replace("RETRIES = 3", "RETRIES = 0")}), mutants=False)
    assert _broken(result) == [("test_client.py::test_waits", "settings")], result.notes
    assert (result.stats.tests, result.stats.mutants) == (1, 0)
    # a change they find nothing wrong with: the verdict says that they ran
    client = CLIENT.replace("2 ** n", "1 << n")
    held = _check(make_repo(files, {"client.py": client}, "held"), mutants=False)
    assert held.verdict == "held" and " and your 1 test in " in report.summary(held), report.summary(held)
    # and with none to run, nothing speaks of planted bugs
    none = _check(make_repo({"client.py": CLIENT, "settings.py": SETTINGS}, {"client.py": client}, "none"), mutants=False)
    assert none.verdict == "held" and "no tests were found" in none.notes, none.notes


def test_watch_leaves_your_tests_to_a_check_and_says_so(make_repo):
    import io

    from llmproof.watch import watch

    files = {"settings.py": SETTINGS, "client.py": CLIENT, "test_client.py": CLIENT_TEST}
    repo = make_repo(files, {"settings.py": SETTINGS.replace("RETRIES = 3", "RETRIES = 0")})
    out = io.StringIO()
    quick = Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False, own_tests=False)
    assert watch(quick, runs=1, out=out) == 0
    assert "It doesn't run your tests: llmproof check does." in out.getvalue() and "HELD" in out.getvalue(), out.getvalue()
    # what it left out is no part of what a check of the same code picks up
    assert _broken(_check(repo, mutants=False)) == [("test_client.py::test_waits", "settings")]


SCRIPT = "import sys\n\nsys.exit('the script ran')\n"


def test_a_script_that_no_longer_parses_is_proven_without_running_it(make_repo):
    # No file of yours imports it, so importing it would run it: its old version ends the process as it is imported
    result = _check(make_repo({"deploy.py": SCRIPT}, {"deploy.py": SCRIPT + "if True\n    pass\n"}))
    assert [(f.kind, f.function, f.line) for f in result.findings] == [("changed", "deploy", 4)], (result.stopped, result.notes)
    found = result.findings[0]
    assert found.call == "python -m py_compile deploy.py" and found.expected == "compiles without an error"
    assert "SyntaxError" in found.actual and "find_spec('deploy')" in found.test_source
    # one that still parses is left alone: only your tests run, and there are none
    held = _check(make_repo({"deploy.py": SCRIPT}, {"deploy.py": SCRIPT.replace("the script ran", "it ran")}, "held"))
    assert held.verdict == "held" and held.modules == ["deploy"], held.stopped
    assert "and no test of yours ran on it" in report.summary(held)


def test_a_new_file_that_does_not_parse_is_proven(make_repo):
    result = _check(make_repo({"settings.py": SETTINGS}, {"limits.py": "LIMIT = 3\nMOST = = 9\n"}))
    assert [(f.kind, f.function, f.file, f.line) for f in result.findings] == [("crash", "limits", "limits.py", 2)], \
        (result.stopped, result.notes)
    assert ("before", "not there: the change adds this file") in result.findings[0].facts


def test_a_constant_your_tests_use_without_running_its_file_is_checked_on_the_next_run_too(make_repo):
    # The next run starts from the tests that ran code of a changed file last time (cache/reach.json): test_waits reads
    # settings.RETRIES and runs none of settings.py
    settings = SETTINGS + "\n\ndef most() -> int:\n    return 10\n"
    files = {"settings.py": settings, "client.py": CLIENT, "test_client.py": CLIENT_TEST,
             "test_settings.py": "from settings import most\n\n\ndef test_most():\n    assert most() == 10\n"}
    repo = make_repo(files, {"settings.py": settings.replace("return 10", "return 5 + 5")})
    assert _check(repo).verdict == "held" and (repo / ".llmproof" / "cache" / "reach.json").is_file()
    (repo / "settings.py").write_text(settings.replace("return 10", "return 5 + 5").replace("RETRIES = 3", "RETRIES = 0"),
                                      encoding="utf-8")
    result = _check(repo)
    assert [call for call, _ in _broken(result)] == ["test_client.py::test_waits"], result.notes
