"""Changed files that aren't code your functions are in: data your code reads, templates, and what sets up your tests.

Found on 23 December 2026: a JSON file that lost a key broke a test of the project's, and llmproof said there was
nothing to check. With a change to the code as well, it said the test "already fails", as the old code reads the new
file too.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from llmproof import beside, report
from llmproof.engine import Options, check


def _check(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, **{"examples": 20, "jobs": 1, "mutants": False, **options}))


def _broken(result) -> list:
    return [(f.call, f.function, f.file) for f in result.findings if f.kind == "breaks"]


RATES = '{\n  "USD": 1.0,\n  "EUR": 1.1\n}\n'
FX = ("import json\nfrom pathlib import Path\n\n\ndef rate(currency: str) -> float:\n"
      "    return json.loads((Path(__file__).parent / 'rates.json').read_text())[currency]\n")
FX_TEST = "from fx import rate\n\n\ndef test_eur():\n    assert rate('EUR') == 1.1\n"
LESS = '{\n  "USD": 1.0\n}\n'
SHOP = {"rates.json": RATES, "fx.py": FX, "test_fx.py": FX_TEST}
BROKEN = {
    "data": (SHOP, {"rates.json": LESS}, ("test_fx.py::test_eur", "rates.json", "rates.json")),
    "deleted": (SHOP, {"rates.json": None}, ("test_fx.py::test_eur", "rates.json", "rates.json")),
    # the change edits the function too, and the old code reads the new file: only a copy of each tells
    "with-code": (SHOP, {"rates.json": LESS, "fx.py": FX.replace("currency", "code")},
                  ("test_fx.py::test_eur", "rates.json", "rates.json")),
    "src-layout": ({"src/shop/__init__.py": "", "src/shop/rates.json": RATES, "src/shop/fx.py": FX,
                    "tests/test_fx.py": FX_TEST.replace("from fx", "from shop.fx"),
                    "pyproject.toml": "[tool.pytest.ini_options]\npythonpath = ['src']\n"},
                   {"src/shop/rates.json": LESS},
                   ("tests/test_fx.py::test_eur", "src/shop/rates.json", "src/shop/rates.json")),
    # named by its folder and its kind, as code that reads every file of one does
    "by-its-folder": ({"queries/users.sql": "select 1\n", "db.py": "from pathlib import Path\n\n\ndef names() -> list:\n"
                                                                    "    folder = Path(__file__).parent / 'queries'\n"
                                                                    "    return sorted(p.stem for p in folder.glob('*.sql'))\n",
                       "test_db.py": "from db import names\n\n\ndef test_names():\n    assert names() == ['users']\n"},
                      {"queries/users.sql": None}, ("test_db.py::test_names", "queries/users.sql", "queries/users.sql")),
    # what sets up your tests: the test that fails is not the change's own
    "conftest": ({"calc.py": "def double(x: int) -> int:\n    return x * 2\n",
                  "conftest.py": "import pytest\n\n\n@pytest.fixture\ndef two():\n    return 2\n",
                  "test_calc.py": "from calc import double\n\n\ndef test_double(two):\n    assert double(two) == 4\n"},
                 {"conftest.py": "import pytest\n\n\n@pytest.fixture\ndef two():\n    return '2'\n"},
                 ("test_calc.py::test_double", "conftest.py", "conftest.py")),
    # a fixture of the file the test is in: the change edited the file, and never the test
    "fixture": ({"calc.py": "def double(x: int) -> int:\n    return x * 2\n",
                 "test_calc.py": "import pytest\n\nfrom calc import double\n\n\n@pytest.fixture\ndef two():\n    return 2\n\n\n"
                                 "def test_double(two):\n    assert double(two) == 4\n"},
                {"test_calc.py": "import pytest\n\nfrom calc import double\n\n\n@pytest.fixture\ndef two():\n    return '2'\n\n\n"
                                 "def test_double(two):\n    assert double(two) == 4\n"},
                ("test_calc.py::test_double", "test_calc.py", "test_calc.py")),
    "settings": ({"old.py": "import warnings\n\n\ndef old() -> int:\n    warnings.warn('use new', DeprecationWarning)\n    return 1\n",
                  "test_old.py": "from old import old\n\n\ndef test_old():\n    assert old() == 1\n",
                  "pyproject.toml": "[project]\nname = 'old'\n\n[tool.pytest.ini_options]\naddopts = '-ra'\n"},
                 {"pyproject.toml": "[project]\nname = 'old'\n\n[tool.pytest.ini_options]\naddopts = '-ra'\n"
                                    "filterwarnings = ['error']\n"},
                 ("test_old.py::test_old", "pyproject.toml", "pyproject.toml")),
}


@pytest.mark.parametrize("case", BROKEN)
def test_a_file_beside_your_code_that_breaks_a_test_is_proven(make_repo, case):
    files, changes, broken = BROKEN[case]
    result = _check(make_repo(files, changes))
    assert _broken(result) == [broken], (result.stopped, result.notes, result.stats.left_out)
    found = next(f for f in result.findings if f.kind == "breaks")
    short = result.base.split("(")[1][:7]
    assert dict(found.facts)["on the old code"] == f"it passes in a copy of {short}, and fails there with this change alone"
    assert found.checked == f"fails on your code (2 fresh runs), passes in a copy of {short} (2 fresh runs)"
    assert result.files == [broken[2]] and "1 changed file" in report.text(result)


def test_it_is_proven_where_the_temporary_folder_is_reached_through_a_link_too(make_repo, linked_temp):
    # As macOS's is. llmproof went by the link's name, and Python and pytest by the folder's own: no test in a copy of the old
    # commit had the name asked for, and your code looked like a package's where it asked for a variable (CI, 24 December 2026).
    files, changes, broken = BROKEN["with-code"]
    label = "import os\n\n\ndef label(name: str) -> str:\n    return name\n"
    asks = label.replace("return name", "return name + str(os.environ.get('LLMPROOF_NOT_SET'))")
    result = _check(make_repo({**files, "label.py": label}, {**changes, "label.py": asks}))
    assert _broken(result) == [broken], (result.stopped, result.notes, result.stats.left_out)
    others = [(f.kind, f.call, f.expected, f.actual) for f in result.findings if f.kind != "breaks"]
    assert others == [("changed", "rate('EUR')", "returned 1.1", "raised KeyError: 'EUR'")], others  # the parameter's new name hides nothing
    assert any("LLMPROOF_NOT_SET" in note for note in result.notes), result.notes


READS = "import json\nfrom pathlib import Path\n\nRATES = json.loads((Path(__file__).parent / 'rates.json').read_text())\n"
UNLOADED = {
    "data-read-as-it-loads": ({"rates.json": RATES, "test_rates.py": READS + "EUR = RATES['EUR']\n\n\ndef test_eur():\n    assert EUR > 1\n"},
                              {"rates.json": LESS}, "rates.json"),
    "a-test-file-the-change-edits": ({"test_it.py": "LIMIT = 3\n\n\ndef test_it():\n    assert LIMIT == 3\n"},
                                     {"test_it.py": "LIMIT = = 3\n\n\ndef test_it():\n    assert LIMIT == 3\n"}, "test_it.py"),
}


@pytest.mark.parametrize("case", UNLOADED)
def test_a_test_file_such_a_change_stops_from_loading_is_proven(make_repo, case):
    files, changes, aside = UNLOADED[case]
    test_file = next(rel for rel in files if rel.startswith("test_"))
    result = _check(make_repo(files, changes))
    assert _broken(result) == [(test_file, aside, aside)], (result.stopped, result.notes, result.stats.left_out)
    found = result.findings[0]
    assert found.checked.startswith("can't be loaded on your code (2 fresh runs), loads in a copy of ")
    assert not result.stats.left_out


SCRIPT = "import sys\n\nfrom greet import greeting\n\nif __name__ == '__main__':\n    print(greeting(sys.argv[1]))\n"
SCRIPT_TEST = ("import subprocess\nimport sys\nfrom pathlib import Path\n\n\ndef test_the_script_greets():\n"
               "    ran = subprocess.run([sys.executable, str(Path(__file__).parent / 'hello.py'), 'Ada'], capture_output=True, "
               "text=True)\n    assert ran.stdout == 'Hello, Ada!\\n'\n")


def test_a_test_that_starts_your_code_in_a_process_of_its_own_is_proven_too(make_repo):
    # that process loads the code on disk, the change's, so the test failed with the old code in place as well: it was
    # said to already fail
    greet = "def greeting(name: str) -> str:\n    return f'Hello, {name}!'\n"
    result = _check(make_repo({"greet.py": greet, "hello.py": SCRIPT, "test_hello.py": SCRIPT_TEST},
                              {"greet.py": greet.replace("Hello, {name}!", "Hello {name}!")}))
    assert _broken(result) == [("test_hello.py::test_the_script_greets", "greet.greeting", "greet.py")], result.notes
    assert not any("already fail" in note for note in result.notes), result.notes


def test_the_changed_file_that_breaks_a_test_is_the_one_named(make_repo):
    # each changed file is laid over the copy alone: the failure, KeyError: 'EUR', names none
    files = {**SHOP, "names.json": '{"USD": "dollar"}\n', "names.py": FX.replace("rates", "names").replace("rate(", "name("),
             "aaa.txt": "one\n", "test_names.py": "from names import name\n\n\ndef test_name():\n    assert name('USD')\n",
             "test_aaa.py": "def test_aaa():\n    assert open('aaa.txt').read()\n"}
    result = _check(make_repo(files, {"rates.json": LESS, "names.json": '{"USD": "US dollar"}\n', "aaa.txt": "two\n"}))
    assert _broken(result) == [("test_fx.py::test_eur", "rates.json", "rates.json")]
    assert result.files == ["aaa.txt", "names.json", "rates.json"]


def test_a_test_that_failed_before_the_change_is_not_proven_with_such_a_file(make_repo):
    files = {**SHOP, "test_fx.py": FX_TEST + "\n\ndef test_gbp():\n    assert rate('GBP') == 1.3\n"}
    result = _check(make_repo(files, {"rates.json": RATES.replace("1.0", "1.5")}))
    assert result.verdict == "held" and result.stats.left_out == {"test_fx.py::test_gbp": "fails in a copy of the old commit too"}
    assert any("1 of your tests already fails" in note for note in result.notes), result.notes


def test_a_test_a_file_git_ignores_breaks_is_not_proven(make_repo):
    # it fails in your folder and passes in both copies: what git leaves out is why, not the change
    code = FX + "\n\ndef local() -> bool:\n    return (Path(__file__).parent / 'local.json').exists()\n"
    test = "from fx import local\n\n\ndef test_local():\n    assert not local()\n"
    repo = make_repo({**SHOP, "fx.py": code, "test_fx.py": test, ".gitignore": "local.json\n"},
                     {"rates.json": LESS, "local.json": "{}\n"})
    result = _check(repo)
    assert result.verdict == "held" and list(result.stats.left_out) == ["test_fx.py::test_local"], result.findings


def test_a_test_the_change_adds_with_an_import_is_no_change_to_what_yours_share(make_repo):
    # the reach of each test is kept from check to check, and an agent adds tests, and their imports, in most of them
    before = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    after = "import math\n\n" + before + "\n\ndef test_zero():\n    assert double(0) == math.floor(0.5)\n"
    result = _check(make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": before},
                              {"test_calc.py": after}))
    assert not result.files and "nothing to check" in report.summary(result)


def test_a_conftest_the_change_itself_breaks_is_proven(make_repo):
    # pytest starts on neither version with the new conftest.py in place, so only the copies tell
    files = {"conftest.py": "import pytest\n", "test_it.py": "def test_it():\n    assert True\n"}
    result = _check(make_repo(files, {"conftest.py": "import pytest\n\nLIMIT = = 3\n"}))
    assert [(call, file) for call, _, file in _broken(result)] == [("conftest.py", "conftest.py")], (result.stopped, result.notes)


def test_a_file_none_of_your_python_names_is_nothing_to_check(make_repo):
    files = {**SHOP, "README.md": "# shop\n", "docs/notes.json": "{}\n"}
    result = _check(make_repo(files, {"README.md": "# the shop\n", "docs/notes.json": "[]\n"}))
    assert result.verdict == "held" and not result.files and "nothing to check" in report.summary(result)
    assert not result.stats.tests


def test_a_file_your_tests_pass_with_is_held_and_the_verdict_says_what_ran(make_repo):
    result = _check(make_repo(SHOP, {"rates.json": RATES.replace("1.0", "1.5")}))
    assert result.verdict == "held" and result.files == ["rates.json"] and result.stats.tests == 1
    assert report.summary(result).startswith("HELD: the change is outside functions, in rates.json, so llmproof couldn't call "
                                             "it. Your 1 test ran, and none shows that the change broke it.")


def test_a_file_changed_after_a_clean_check_is_checked_again(make_repo):
    # the last check's session answered for the code alone, and a file your code reads can change without it
    code = FX.replace("currency", "code")
    repo = make_repo(SHOP, {"fx.py": code})
    assert _check(repo).verdict == "held"
    (repo / "rates.json").write_text(LESS, encoding="utf-8")
    assert _broken(_check(repo)) == [("test_fx.py::test_eur", "rates.json", "rates.json")]


def test_an_uncommitted_change_to_such_a_file_alone_is_the_change_compared(make_repo):
    # without --base, a tree whose code is all committed was compared with where it left main, or the last commit
    repo = make_repo(SHOP, {"fx.py": FX.replace("currency", "code")})
    for command in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "rename"]):
        subprocess.run(["git", "-C", str(repo), *command], check=True, capture_output=True)
    (repo / "rates.json").write_text(LESS, encoding="utf-8")
    result = _check(repo)
    assert result.base.startswith("HEAD (") and _broken(result) == [("test_fx.py::test_eur", "rates.json", "rates.json")]
    assert not result.changed  # the commit before it is no part of this change


def test_which_files_your_python_uses_is_read_from_the_names_it_writes(make_repo):
    repo = make_repo({"app.py": "PAGE = 'index.html'\nROWS = open_fixture('users')\nEXT = '.csv'\n", "templates/index.html": "a\n",
                      "templates/base.html": "b\n", "data/users.csv": "c\n", "data/orders.csv": "d\n", "logo.png": "e\n"},
                     {"templates/index.html": "a {% extends 'base.html' %}\n"})
    changed = {"templates/index.html", "templates/base.html", "data/users.csv", "data/orders.csv", "logo.png", "app.py"}
    # base.html is named by a template, and users.csv by its name and its kind apart
    assert sorted(beside.used(repo, changed)) == ["data/users.csv", "templates/base.html", "templates/index.html"]
