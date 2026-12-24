"""What this machine lacks: a program, a package, a file, an environment variable, an answer at the keyboard. A result that came
of one is compared only with a version that asked for the same (the family of false alarms is a project of its own in
tests/false_alarms/what-this-machine-lacks)."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from llmproof import lacks, sandbox
from llmproof import outcomes as oc
from llmproof.engine import Options, check

CORPUS = Path(__file__).parent / "false_alarms" / "what-this-machine-lacks"


def _ran(project: Path, files: dict, calls: dict, old: dict | None = None, repeat: int = 0) -> dict:
    """What each call did, run as a check runs it: the harness in a process of its own, which finds your project's files.
    old: what the old commit had where the change touched it (None for a file it hadn't), for a run of the old version.
    repeat: how many of a function's calls to make twice."""
    ws = sandbox.Workspace()
    try:
        home = ws.home(project, ["."], [])
        if old is not None:
            home.update(base=str(ws.base), touched=sorted(old))
        for folder, held in ((project, files), (ws.base, old or {})):
            for rel, text in held.items():
                if text is not None:
                    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                    (folder / rel).write_text(text, encoding="utf-8")
        box, out = ws.scratch(), ws.file("out")
        job = {"module": "app", "paths": [str(project)], "sandbox": str(box), "out": str(out), "home": home,
               "targets": [{"qualname": name, "inputs": rows, "call_timeout": 10.0, "budget": 60.0, "repeat": repeat}
                           for name, rows in calls.items()]}
        run = sandbox.run([sys.executable, str(ws.harness), str(ws.file("job", job))], box, ws.env(), 120)
        assert out.is_file(), run.output[-3000:]
        found = json.loads(out.read_text(encoding="utf-8"))
        assert found["error"] is None and found.get("done"), (found["error"], run.output[-2000:])
        return {**{name: entry["outcomes"] for name, entry in found["targets"].items()}, "unset": found.get("unset"),
                "unsaid": found.get("unsaid"), "output": run.output[-3000:]}
    finally:
        ws.cleanup()


MACHINE = '''import json
import locale
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path


def variable():
    return os.environ["LLMPROOF_NOT_SET"]


def program():
    return subprocess.run(["llmproof-not-here", "x"])


def failed():
    return subprocess.run([sys.executable, "-m", "llmproof_not_here"], capture_output=True).returncode


def refused():
    return subprocess.run(["git", "-C", ".", "rev-parse", "HEAD"], capture_output=True).returncode


def which():
    return shutil.which("llmproof-not-here")


def typed():
    return input("sure? ")


def piped():
    return sys.stdin.read()


def package():
    import llmproof_not_here


def relative():
    return open("limits.json").read()


def outside():
    return (Path.home() / ".llmproof-not-here" / "token").read_text()


def beside():
    return (Path(__file__).parent / "limits.json").read_text()


def table():
    with sqlite3.connect("app.db") as db:
        return db.execute("SELECT count(*) FROM users").fetchone()


def service():
    socket.create_connection(("127.0.0.1", 1), timeout=0.2)


def argument():
    return sys.argv[1]


def its_own():
    Path("made.txt").write_text("x")
    os.remove("made.txt")
    return Path("made.txt").read_text()


def coped():
    try:
        return open("limits.json").read()
    except FileNotFoundError:
        return "none"


def reworded():
    try:
        return open("limits.json").read()
    except FileNotFoundError as error:
        raise RuntimeError("no limits") from error


def nothing():
    return [][0]
'''


def test_what_a_call_asked_this_machine_for_and_went_without_is_recorded_with_what_it_did(tmp_path):
    names = [line[4:-3] for line in MACHINE.splitlines() if line.startswith("def ")]
    ran = _ran(tmp_path / "project", {"app.py": MACHINE}, {name: [[]] for name in names})
    lacks = {name: [lack[:2] for lack in ran[name][0].get("lacks") or []] for name in names}
    assert lacks == {
        "variable": [["variable", "LLMPROOF_NOT_SET"]], "program": [],  # no program starts, here or not (_programs.py)
        "failed": [], "refused": [["program", "git"]],  # this Python itself is no program the machine may lack
        "which": [["program", "llmproof-not-here"]], "typed": [["keyboard", ""]], "piped": [["keyboard", ""]],
        "package": [["package", "llmproof_not_here"]], "relative": [["file", "limits.json"]],
        "outside": [["file", "~/.llmproof-not-here/token"]], "beside": [["project file", "limits.json"]],
        "table": [["database", "app.db"]], "service": [["service", "localhost:1"]], "argument": [["arguments", ""]],
        "its_own": [], "coped": [], "reworded": [["file", "limits.json"]], "nothing": [],
    }, lacks
    asked = {name: ran[name][0].get("asked") for name in ("coped", "nothing")}
    assert asked == {"coped": [["file", "limits.json"]], "nothing": None}  # asked for, and handled


def test_a_file_your_code_names_by_a_relative_path_is_your_projects_own(tmp_path):
    # Run for real, the code runs from your project's folder, and finds the file there.
    source = ('import json\nimport os\nimport sqlite3\nfrom pathlib import Path\n\n\ndef limit(name: str) -> int:\n'
              '    with open("conf/limits.json") as f:\n        return json.load(f)[name]\n\n\ndef names() -> list:\n'
              '    return sorted(os.listdir("conf"))\n\n\ndef users() -> int:\n    with sqlite3.connect("app.db") as db:\n'
              '        return db.execute("SELECT count(*) FROM users").fetchone()[0]\n\n\ndef secret() -> str:\n'
              '    return Path(".env").read_text()\n\n\ndef keep() -> int:\n    Path("out/kept.txt").write_text("x")\n'
              '    return len(os.listdir("out"))\n')
    project = tmp_path / "project"
    project.mkdir()
    with sqlite3.connect(project / "app.db") as db:
        db.execute("CREATE TABLE users (id INTEGER)")
        db.execute("INSERT INTO users VALUES (1)")
    db.close()
    files = {"app.py": source, "conf/limits.json": '{"a": 7}', "conf/other.json": "{}", ".env": "TOKEN=abc", "out/old.txt": "y"}
    ran = _ran(project, files, {"limit": [[{"v": "a"}]], "names": [[]], "users": [[]], "secret": [[]], "keep": [[]]})
    assert ran["limit"][0]["r"] == {"v": 7} and "lacks" not in ran["limit"][0], ran["limit"]
    assert ran["names"][0]["r"] == {"l": [{"v": "limits.json"}, {"v": "other.json"}]}, ran["names"]
    assert ran["users"][0]["r"] == {"v": 1}, ran["users"]
    assert ran["secret"][0]["k"] == "raise" and "abc" not in str(ran["secret"])  # a file of secrets stays yours alone
    assert ran["keep"][0]["r"] == {"v": 2}, ran["keep"]  # what it writes joins what is there, for that call
    assert [path.name for path in (project / "out").iterdir()] == ["old.txt"]  # and never in your project


@pytest.mark.parametrize("path", ["Path('limits.json').resolve()", "os.path.realpath('limits.json')", "os.path.abspath('limits.json')",
                                  "os.path.join(os.getcwd(), 'limits.json')"])
def test_a_file_whose_full_path_starts_from_the_folder_the_code_runs_in_is_named_from_there(tmp_path, path):
    source = f"import os\nfrom pathlib import Path\n\n\ndef read():\n    return open({path}).read()\n"
    assert _ran(tmp_path / "project", {"app.py": source}, {"read": [[]]})["read"][0]["lacks"][0][:2] == ["file", "limits.json"]


def test_code_that_shares_its_work_out_to_other_processes_runs_as_it_does_for_you(tmp_path):
    # Python hands each of them this one's sys.argv, which here notes that your code looks for a command-line argument.
    source = ("import sys\nfrom concurrent.futures import ProcessPoolExecutor\n\n\ndef size(text: str) -> int:\n    return len(text)\n"
              "\n\ndef total(texts: list) -> int:\n    with ProcessPoolExecutor(2) as pool:\n        return sum(pool.map(size, texts))\n"
              "\n\ndef named() -> list:\n    with ProcessPoolExecutor(1) as pool:\n        return [len(pool.submit(given).result()), len(sys.argv)]\n"
              "\n\ndef given() -> list:\n    return sys.argv\n")
    texts = {"l": [{"v": "a"}, {"v": "bcd"}]}
    ran = _ran(tmp_path / "project", {"app.py": source}, {"total": [[texts]], "named": [[]]})
    assert ran["total"][0]["r"] == {"v": 4} and "asked" not in ran["total"][0], ran["total"]
    assert ran["named"][0]["r"] == {"l": [{"v": 1}, {"v": 1}]}, ran["named"]
    assert ran["named"][0]["asked"] == [["arguments", ""]], ran["named"]


def test_the_old_version_finds_its_own_files_and_those_git_doesnt_keep(tmp_path):
    source = ('from pathlib import Path\n\n\ndef read(name: str) -> str:\n    return open(name).read()\n\n\ndef beside(name: str) -> str:\n'
              '    return (Path(__file__).parent / name).read_text()\n')
    now = {"app.py": source + "\n# changed\n", "kept.txt": "new", "ignored.txt": "a build made this", "added.txt": "the change added this"}
    old = {"app.py": source, "kept.txt": "old", "added.txt": None, "deleted.txt": "the change deleted this"}
    rows = [[{"v": name}] for name in ("kept.txt", "ignored.txt", "deleted.txt", "added.txt")]
    ran = _ran(tmp_path / "project", now, {"read": rows, "beside": rows}, old)
    for name in ("read", "beside"):
        assert [o.get("r") for o in ran[name][:3]] == [
            {"v": "old"}, {"v": "a build made this"}, {"v": "the change deleted this"}], ran[name]
        assert ran[name][3]["x"][1] == "FileNotFoundError", ran[name][3]


def test_two_results_are_compared_unless_only_one_went_without_something():
    done, crashed = {"k": "ok", "r": {"v": 1}}, {"k": "raise", "x": ["builtins", "FileNotFoundError"], "msg": ""}
    lack = ["file", "limits.json"]
    assert oc.same_outcome(done, crashed) is False
    assert oc.same_outcome(done, dict(crashed, lacks=[lack])) is None  # the old version never asked for it
    assert oc.same_outcome(dict(done, asked=[lack]), dict(crashed, lacks=[lack])) is False  # it did, and coped
    assert oc.same_outcome(dict(crashed, lacks=[lack]), dict(done, asked=[lack])) is False
    assert oc.same_outcome(dict(crashed, lacks=[lack]), done) is None
    assert oc.same_outcome(dict(crashed, lacks=[lack]), dict(crashed, lacks=[lack], asked=[lack])) is None
    assert oc.same_outcome(dict(crashed, lacks=[lack], asked=[lack]), dict(crashed, lacks=[lack], asked=[lack])) is True


def _ok(value) -> dict:
    return {"k": "ok", "r": {"v": value}}


@pytest.mark.parametrize("bare, first, second, rests", [
    ({"k": "raise", "x": ["builtins", "TypeError"], "msg": "int() argument"}, _ok(41300), None, {"PORT"}),  # the error goes away
    ({"k": "raise", "x": ["builtins", "IndexError"], "msg": ""}, {"k": "raise", "x": ["builtins", "IndexError"], "msg": ""}, None, set()),
    (_ok("ada:None"), _ok("ada:41300"), None, {"PORT"}),  # the number stands where None did
    (_ok(None), _ok("41300"), None, {"PORT"}),
    (_ok("Bearer "), _ok("Bearer 41300"), None, {"PORT"}),
    (_ok("app.log"), _ok("41300/app.log"), None, {"PORT"}),  # os.path.join("", "app.log")
    (_ok("eu"), _ok("41300"), None, set()),  # os.environ.get("REGION") or "eu": what your code means to do without one
    (_ok(6), _ok(4), None, None),  # only another number tells
    (_ok(6), _ok(4), _ok(4), set()),  # a flag: any value does the same
    (_ok("a1"), _ok("b2"), _ok("c3"), {"PORT"}),  # a hash of it
    (_ok(None), {"k": "skip", "away": "api.example.com"}, None, set()),  # if not key: return None
    (_ok("same"), _ok("same"), None, set()),
])
def test_which_variables_a_result_rests_on_shows_once_each_has_a_number(bare, first, second, rests):
    assert lacks.rests_on(bare, first, second, {"41300": "PORT"}, {}, {"PORT"}) == rests


def test_a_variable_your_code_cant_do_without_counts_where_it_caught_the_error():
    # try: requests.get(url, headers={"key": os.environ["KEY"]}) ... except Exception: return None
    assert lacks.rests_on(_ok(None), {"k": "skip", "away": "api.example.com"}, None, {"41300": "KEY"}, {"KEY"}, {"KEY"}) == {"KEY"}


def test_a_note_names_the_two_things_most_calls_went_without():
    said = lacks.named([[["program", "ffprobe"], ["variable", "A"]], [["program", "ffprobe"]], [["variable", "B"]], [["file", "x.csv"]]])
    assert said == ("the program ffprobe, which isn't on this machine or failed, or the environment variables A and B, which "
                    "aren't set here")
    assert lacks.variables(["TOKEN", "HOME_DIR"], ["TOKEN"]) == (
        "the environment variable TOKEN, which llmproof hides from your code as it looks like a secret (--keep-env TOKEN lets it through)")
    assert lacks.named([[["kept file", ".env"], ["shared file", "out"]]]) == (
        "the file .env, which llmproof keeps from your code, as it may hold secrets or is too big to copy, or the file out, "
        "which another process your code started may have changed")


BEFORE = '''import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent


def timeout(n: int) -> int:
    return int(os.environ.get("LLMPROOF_NOT_SET_TIMEOUT", "30")) + n


def limit(name: str) -> int:
    try:
        with open("limits.json") as f:
            return json.load(f).get(name, 10)
    except FileNotFoundError:
        return 10


def load(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path) as f:
        return f.read()


def setting(name: str) -> str:
    return os.environ.get(name, "")


def version(n: int) -> int:
    return subprocess.run(["git", "--version"], capture_output=True).returncode + n


def fast(n: int) -> int:
    return n * 2


def rate(name: str) -> int:
    return 5


def parse(text: str) -> int:
    return len(text)
'''
AFTER = '''import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent


def timeout(n: int) -> int:
    return int(os.environ.get("LLMPROOF_NOT_SET_TIMEOUT", "60")) + n


def limit(name: str) -> int:
    with open("limits.json") as f:
        return json.load(f).get(name, 10)


def load(path: str) -> str:
    with open(path) as f:
        return f.read()


def setting(name: str) -> str:
    return os.environ[name]


def version(n: int) -> int:
    return subprocess.run(["git", "--versoin"], capture_output=True).returncode + n


def fast(n: int) -> int:
    return n * 2 if os.environ.get("LLMPROOF_NOT_SET_FAST") else n * 3


def rate(name: str) -> int:
    return json.loads((HERE / "rates.json").read_text())[name]


def parse(text: str) -> int:
    import fastmathx_not_here

    return fastmathx_not_here.size(text)


def first(values: list[int]) -> int:
    if os.environ.get("LLMPROOF_NOT_SET_DEBUG"):
        print(values)
    return values[0]
'''


def test_what_your_code_does_without_it_is_still_proven_where_the_change_is_why(make_repo):
    # A changed default; a missing file, variable or program the old version coped with; a path or a name the caller gave; a
    # flag; a file of the project's own that isn't in it; a package nothing asks for; a crash that has nothing to do with it.
    repo = make_repo({"app.py": BEFORE, "requirements.txt": "six\n"}, {"app.py": AFTER})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    found = sorted((f.function.rsplit(".", 1)[1], f.kind) for f in result.findings)
    assert found == [("fast", "changed"), ("first", "crash"), ("limit", "changed"), ("load", "changed"), ("parse", "changed"),
                     ("rate", "changed"), ("setting", "changed"), ("timeout", "changed"), ("version", "changed")], (
        found, result.notes, [(f.call, f.expected, f.actual) for f in result.findings])


def test_the_notes_name_what_was_missing_and_nothing_left_out_counts_as_checked(make_repo):
    texts = [(CORPUS / side / "app.py").read_text(encoding="utf-8") for side in ("base", "new")]
    result = check(Options(path=str(make_repo({"app.py": texts[0]}, {"app.py": texts[1]})), python=sys.executable, examples=20,
                           jobs=1, mutants=False))
    assert not result.findings, [(f.kind, f.call, f.actual) for f in result.findings]
    notes = "\n".join(result.notes)
    for said in ("app.headers: each input llmproof tried needs the environment variable LLMPROOF_NOT_SET_STRIPE, which isn't set here",
                 "app.length: each input llmproof tried needs an answer from the program ffprobe-not-here, which llmproof doesn't start",
                 "app.rows: each input llmproof tried needs the package polars_not_here, which isn't installed here",
                 "app.confirm: each input llmproof tried needs an answer at the keyboard, which a check can't give",
                 "app.limit: each input llmproof tried needs the file limits.json, which isn't in your project",
                 "app.token: each input llmproof tried needs the file ~/.llmproof-not-here/token, which isn't on this machine",
                 "app.count: each input llmproof tried needs the database app.db, which has no tables here",
                 "app.cached: each input llmproof tried needs the service at localhost:1, which llmproof doesn't let your code reach",
                 "app.main: each input llmproof tried needs a command-line argument, which a call isn't given"):
        assert said in notes, (said, result.notes)
    assert result.stats.functions == 0, result.notes


def test_a_test_that_fails_for_a_variable_llmproof_hides_is_never_called_broken(make_repo, monkeypatch):
    # llmproof hides what looks like a secret from your code. A test that needs one passes for you, and fails only here.
    monkeypatch.setenv("TRIAL_BILLING_API_KEY", "abc")
    old = "def key() -> str:\n    return 'test'\n\n\ndef double(n):\n    return n * 2\n"
    new = "import os\n\n\ndef key() -> str:\n    return os.environ['TRIAL_BILLING_API_KEY']\n\n\ndef double(n):\n    return n * 3\n"
    tests = "import app\n\n\ndef test_key():\n    assert app.key()\n\n\ndef test_double():\n    assert app.double(2) == 4\n"
    repo = make_repo({"app.py": old, "test_app.py": tests}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_app.py::test_double"], result.findings
    left = result.stats.left_out
    assert "--keep-env TRIAL_BILLING_API_KEY" in left["test_app.py::test_key"], left


def test_a_file_git_ignores_is_the_machines_and_one_it_keeps_the_changes_own(make_repo):
    # Both are named by where the code is. One git ignores is made or put there on each machine; the other should be in the commit.
    old = "def model(name: str) -> str:\n    return name\n\n\ndef table(name: str) -> str:\n    return name\n"
    new = ("from pathlib import Path\n\nHERE = Path(__file__).parent\n\n\ndef model(name: str) -> str:\n"
           "    return (HERE / 'cache' / 'model.txt').read_text() + name\n\n\ndef table(name: str) -> str:\n"
           "    return (HERE / 'table.txt').read_text() + name\n")
    repo = make_repo({"app.py": old, ".gitignore": "cache/\n"}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.function for f in result.findings] == ["app.table"], [(f.call, f.actual) for f in result.findings]
    assert any("app.model: each input llmproof tried needs the file cache/model.txt, which git ignores" in note
               for note in result.notes), result.notes


def test_what_the_change_should_have_brought_is_proven_and_what_a_module_needs_to_load_is_not(make_repo, monkeypatch):
    monkeypatch.setenv("TRIAL_BILLING_API_KEY", "abc")  # which llmproof hides
    files = """import json


def rate(name: str) -> int:
    with open("data/rates.json") as f:
        return json.load(f).get(name, 0)


def limit(name: str) -> int:
    with open("limits.json") as f:
        return json.load(f).get(name, 0)
"""
    double = "def double(n: int) -> int:\n    return n * 2\n"
    old = {"files.py": files, "data/rates.json": "{}", "limits.json": "{}", "key.py": double, "size.py": double,
           "region.py": "import os\n\nREGION = os.environ.get('LLMPROOF_NOT_SET_REGION', 'eu')\n\n\n" + double,
           "sign.py": "def signature(user: str) -> str:\n    return user\n\n\ndef level(n: int) -> int:\n    return n\n"}
    new = {"files.py": files.replace("data/rates.json", "data/rate.json").replace("limits.json", "limit.json"),
           "key.py": "import os\n\nKEY = os.environ['LLMPROOF_NOT_SET_KEY']\n\n\n" + double.replace("n * 2", "n + n"),
           "size.py": "import os\n\nSIZE = int(os.getenv('LLMPROOF_NOT_SET_SIZE'))\n\n\n" + double.replace("n * 2", "n + n"),
           "region.py": "import os\n\nREGION = os.environ['LLMPROOF_NOT_SET_REGION']\n\n\n" + double.replace("n * 2", "n + n"),
           "sign.py": "import os\n\n\ndef signature(user: str) -> str:\n    return f\"{user}:{os.environ.get('LLMPROOF_NOT_SET_SIGNING')}\"\n\n\n"
                      "def level(n: int) -> int:\n    return n + int(os.environ.get('TRIAL_BILLING_API_KEY', '1'))\n"}
    result = check(Options(path=str(make_repo(old, new)), python=sys.executable, examples=10, jobs=1))
    # A path into a folder of the project's, and a name beside one your code reads the same way: the change made both up. Its
    # default for REGION is gone. What KEY and SIZE need is this machine's to have. No test is written that pins "ada:None".
    assert sorted((f.function, f.kind) for f in result.findings) == [
        ("files.limit", "changed"), ("files.rate", "changed"), ("region", "changed")], [(f.function, f.kind, f.actual) for f in result.findings]
    notes = "\n".join(result.notes)
    assert "could not import key: KeyError: 'LLMPROOF_NOT_SET_KEY'" in notes, result.notes
    assert "It needs the environment variable LLMPROOF_NOT_SET_KEY, which isn't set here" in notes, result.notes
    assert "It needs the environment variable LLMPROOF_NOT_SET_SIZE, which isn't set here" in notes, result.notes
    assert "skipped sign.level: each input llmproof tried needs the environment variable TRIAL_BILLING_API_KEY, which llmproof hides" in notes


@pytest.mark.skipif(sys.platform == "win32", reason="Windows takes 2 s to refuse a local connection")
def test_a_refused_connection_made_through_asyncio_is_recorded(tmp_path):
    source = ("import asyncio\n\n\nasync def ping() -> bool:\n    try:\n        await asyncio.open_connection('127.0.0.1', 1)\n"
              "        return True\n    except OSError:\n        return False\n")
    assert _ran(tmp_path, {"app.py": source}, {"ping": [[]]})["ping"][0]["lacks"][0][:2] == ["service", "localhost:1"]
