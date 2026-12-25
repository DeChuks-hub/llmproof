"""C5: when a check can't run, or runs somewhere unusual, it says why in a line, with the documented exit code,
no traceback, and nothing left behind."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import git, write
from llmproof import cli, report
from llmproof.engine import Options, check
from llmproof.errors import EXIT_PROOF, EXIT_STOPPED

CALC = "def double(x: int) -> int:\n    return x * 2\n"
CALC_CHANGED = "def double(x: int) -> int:\n    return x * 2 + (x == 7)\n"


def _two_commits(folder: Path) -> Path:
    folder.mkdir(parents=True)
    write(folder, {"calc.py": CALC})
    git(folder, "init", "-q")
    git(folder, "add", ".")
    git(folder, "commit", "-q", "-m", "base")
    write(folder, {"calc.py": CALC_CHANGED})
    git(folder, "commit", "-qam", "change")
    return folder


def _stopped_cleanly(capsys, code: int, words: str) -> None:
    said = capsys.readouterr()
    assert code == EXIT_STOPPED, said.out + said.err
    assert words in said.out + said.err and "Traceback" not in said.out + said.err, said.out + said.err


@pytest.mark.parametrize("command", [["check"], ["review"], ["stats"], ["keep"], ["badge", "--stats"], ["browse"],
                                     ["watch"], ["replay", "--path"]])
def test_a_folder_that_is_not_there_is_said_in_a_line_by_every_command(tmp_path, capsys, command):
    # Found while testing the commands (G4): git can't start in a folder that isn't there. On Windows six commands
    # ended in a traceback and check said "The directory name is invalid"; on Linux, that git wasn't installed.
    extra = ["--no-mutants"] if command[0] in ("check", "review") else []
    code = cli.main([*command, str(tmp_path / "no-such-folder"), *extra])
    _stopped_cleanly(capsys, code, "there is no folder")


def test_a_file_given_as_the_project_is_said_to_be_one(tmp_path, capsys):
    (tmp_path / "calc.py").write_text(CALC, encoding="utf-8")
    _stopped_cleanly(capsys, cli.main(["stats", str(tmp_path / "calc.py")]), "calc.py is not a folder")


def test_a_python_that_isnt_there_stops_the_check_with_a_reason(make_repo, capsys):
    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    code = cli.main(["check", str(repo), "--python", str(repo / "no-such-python"), "--no-mutants", "--quiet"])
    _stopped_cleanly(capsys, code, "no-such-python")


def test_a_python_without_pytest_says_so_and_how_to_fix_it(make_repo, tmp_path, capsys):
    # The note said "pytest exit code 1" though pytest never ran, and not what to do. The behaviour of the changed
    # code is still compared (the harness needs no pytest), so the verdict stands, with what was left out.
    import subprocess
    import venv

    bare = tmp_path / "bare"
    venv.create(bare, with_pip=False)  # a Python with no pytest, and nothing downloaded
    python = bare / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    assert subprocess.run([str(python), "--version"], capture_output=True).returncode == 0
    tests = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": CALC, "test_calc.py": tests}, {"calc.py": CALC_CHANGED})
    code = cli.main(["check", str(repo), "--python", str(python), "--examples", "5"])
    said = capsys.readouterr()
    text = said.out + said.err
    assert code in (0, 1) and "Traceback" not in text and "exit code" not in text, text
    assert "pytest isn't installed in" in text and "pip install pytest" in text, text


def test_a_project_whose_tests_already_fail_is_checked_with_the_others_and_says_so(make_repo):
    # C5: tests failing on the base. A failing test would "catch" every planted bug; it is left out, and said.
    tests = ("from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n\n\n"
             "def test_wrong():\n    assert double(2) == 5\n")
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": tests},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert not result.stopped and "1 of your tests already fails; llmproof left it out (test_calc.py::test_wrong)" \
        in result.notes
    assert result.stats.mutants and result.stats.killed >= 1  # test_double still catches what it can


def test_a_project_with_no_tests_is_checked_and_says_what_that_means(make_repo):
    # C5: no tests. The check still compares the versions and says why no planted bug was caught.
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n"},
                     {"calc.py": "def double(x: int) -> int:\n    return x * 2 + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert not result.stopped and any(f.kind == "changed" for f in result.findings)
    assert any(note.startswith("no tests were found, so every planted bug goes unnoticed") for note in result.notes)


def test_a_shallow_clone_without_the_base_stops_the_check_with_a_reason(tmp_path, capsys):
    origin = _two_commits(tmp_path / "origin")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", origin.as_uri(), str(clone))
    code = cli.main(["check", str(clone), "--base", "HEAD~1", "--no-mutants", "--quiet"])
    _stopped_cleanly(capsys, code, "HEAD~1")


def test_a_detached_head_is_checked_like_a_branch(tmp_path):
    repo = _two_commits(tmp_path / "repo")
    git(repo, "checkout", "-q", "--detach", "HEAD")
    result = check(Options(path=str(repo), base="HEAD~1", python=sys.executable, examples=20, mutants=False))
    assert result.verdict == "proven" and [f.kind for f in result.findings] == ["changed"], result.stopped


def test_a_project_whose_path_has_spaces_and_letters_beyond_ascii(tmp_path, capsys):
    repo = _two_commits(tmp_path / "my project ü ñ 名前")
    code = cli.main(["check", str(repo), "--base", "HEAD~1", "--examples", "20", "--no-mutants", "--quiet"])
    assert code == EXIT_PROOF, capsys.readouterr()


def test_a_second_check_of_a_project_waits_for_the_first(make_repo):
    # Two checks at once shared .llmproof/findings, and each clears it before writing its own tests: one could
    # delete the other's test while it was being checked, and drop that finding (CI, Linux).
    from llmproof import sandbox

    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    held = sandbox.take_lock(sandbox.own_folder(repo, ".llmproof") / ".check")
    said, done = [], []
    worker = threading.Thread(target=lambda: done.append(
        check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False), say=said.append)))
    worker.start()
    deadline = time.monotonic() + 60
    while worker.is_alive() and not any("another check" in s for s in said) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert any("another check" in s for s in said) and not done, said
    held.close()
    worker.join(timeout=600)
    assert done and done[0].verdict == "proven", done


def test_a_check_started_by_one_of_llmproofs_own_runs_never_waits_for_it(make_repo, monkeypatch):
    # A project whose tests run llmproof on itself (llmproof's do, on small projects): the outer check holds the
    # lock while it runs those tests, and an inner check that waited for it would wait forever.
    from llmproof import sandbox

    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    held = sandbox.take_lock(sandbox.own_folder(repo, ".llmproof") / ".check")
    monkeypatch.setenv("LLMPROOF_RUN", "an-outer-run")  # what every process llmproof starts carries
    said, done = [], []
    worker = threading.Thread(target=lambda: done.append(
        check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False), say=said.append)))
    worker.start()
    worker.join(timeout=120)
    held.close()
    assert done and not any("another check" in s for s in said), said


def test_two_checks_of_one_project_at_once_both_finish_and_agree(make_repo):
    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    results, errors = [], []

    def one():
        try:
            results.append(check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False)))
        except Exception as exc:  # the test's point: none may happen
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=600)
    assert not errors and len(results) == 2, errors
    assert [(f.kind, f.call) for f in results[0].findings] == [(f.kind, f.call) for f in results[1].findings]


def test_a_check_that_loses_the_race_to_make_llmproofs_folder_still_takes_the_projects_lock(make_repo, monkeypatch):
    # Two checks started at the same moment both make .llmproof/.gitignore. On Windows the second replace can be
    # refused (Access is denied) while the first one's file is still open, by its writer or by a virus scanner,
    # and that check went on without the project's lock, at the same time as the other: the test above failed so
    # on Windows in CI on 14 December 2026 (d173762). The file the other check wrote is as good as its own.
    from llmproof import engine, sandbox

    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    real = sandbox.write_own

    def loses_the_race(path, data):
        real(path, data)  # the other check's file, written first
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(sandbox, "write_own", loses_the_race)
    lock = engine._project_lock(Options(path=str(repo)), lambda _msg: None)
    assert lock is not None
    lock.close()
    assert (repo / ".llmproof" / ".gitignore").read_text(encoding="utf-8").endswith("*\n")


def test_a_gitignore_llmproof_cannot_write_stops_the_check_and_says_why(make_repo, monkeypatch):
    # The other side of the race above: when no other check wrote the file either, the refusal stands.
    from llmproof import sandbox

    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})

    def refused(path, data):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(sandbox, "write_own", refused)
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    assert result.stopped and "Access is denied" in result.stopped and not result.findings


@pytest.mark.parametrize("before", ["import os\n\nos._exit(3)\n\n\n", ""], ids=["in both versions", "since the change"])
def test_a_module_that_ends_the_process_as_it_loads_stops_the_check_with_why(make_repo, before):
    """The run ends with nothing said, as one that runs out of memory does: that came out as a KeyError of llmproof's own."""
    total = "def total(n: int) -> int:\n    return n + {}\n"
    repo = make_repo({"shop.py": before + total.format(1)}, {"shop.py": "import os\n\nos._exit(3)\n\n\n" + total.format(2)})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    assert result.stopped == ("could not import the changed code: shop: the harness ended before the module had imported: it ended with exit code 3."
                              " llmproof can't tell whether the change or this machine is why.") and not result.findings


def test_an_input_the_old_version_never_answered_says_nothing_of_how_it_copes_with_a_failure(make_repo):
    """Found on 26 December 2026 by a change that gives a slow recursion a cache: the old version ran out of time, which left no outcome
    for the inputs after it, and the comparison of what both do when something goes wrong ended the whole check with an AttributeError."""
    old = "def settled(n: int) -> int:\n    while n > 2:\n        pass\n    return n\n"
    repo = make_repo({"shop.py": old}, {"shop.py": "def settled(n: int) -> int:\n    return min(n, 2)\n"})
    result = check(Options(path=str(repo), python=sys.executable, jobs=1, mutants=False, call_timeout=0.3))
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)
