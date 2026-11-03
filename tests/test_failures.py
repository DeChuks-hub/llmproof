"""C5: when a check can't run, or runs somewhere unusual, it says why in a line, with the documented exit code,
no traceback, and nothing left behind."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from conftest import git, write
from llmproof import cli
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


def test_a_python_that_isnt_there_stops_the_check_with_a_reason(make_repo, capsys):
    repo = make_repo({"calc.py": CALC}, {"calc.py": CALC_CHANGED})
    code = cli.main(["check", str(repo), "--python", str(repo / "no-such-python"), "--no-mutants", "--quiet"])
    _stopped_cleanly(capsys, code, "no-such-python")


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
