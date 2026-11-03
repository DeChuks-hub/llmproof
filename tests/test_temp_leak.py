"""Known bug K1: llmproof's temporary folders must never pile up.

On 29 October, test and benchmark runs had left 114,046 `llmproof-*` folders in %TEMP%. A workspace
was made with mkdtemp in the system's temporary folder, its processes put their own temporary files
there too, and it was removed only by the parent's `finally`, with errors ignored. A run that was
killed, or a read-only file, left everything behind, silently.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from llmproof import sandbox
from llmproof.engine import Options, check

ROOT = Path(__file__).resolve().parents[1]
DAY = 24 * 3600


def _ours(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.name.startswith("llmproof-"))


def _inside(path: str | Path, folder: Path) -> bool:
    return os.path.normcase(str(Path(path).resolve())).startswith(os.path.normcase(str(folder.resolve())) + os.sep)


def test_processes_a_check_starts_keep_their_temporary_files_inside_its_workspace():
    ws = sandbox.Workspace()
    try:
        env = ws.env()
        for name in ("TEMP", "TMP", "TMPDIR"):
            assert _inside(env[name], ws.dir), name
        seen = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
                              env=env, capture_output=True, text=True, check=True).stdout.strip()
        assert _inside(seen, ws.dir)  # so a nested run's folders go when this one does
    finally:
        assert ws.cleanup() == []
    assert not ws.dir.exists()


def test_cleanup_removes_read_only_files_and_folders():
    ws = sandbox.Workspace()
    stuck = ws.dir / "run-1" / "readonly.txt"
    stuck.parent.mkdir()
    stuck.write_text("x", encoding="utf-8")
    os.chmod(stuck, stat.S_IREAD)  # on Windows this alone stopped rmtree(ignore_errors=True)
    os.chmod(stuck.parent, stat.S_IREAD | stat.S_IEXEC)
    assert ws.cleanup() == []
    assert not ws.dir.exists()


def test_a_cleanup_that_fails_says_so(monkeypatch):
    ws = sandbox.Workspace()
    (ws.dir / "held.txt").write_text("x", encoding="utf-8")
    real = os.unlink

    def refuse(path, *args, **kwargs):  # as an antivirus scanner holding the file would
        if str(path).endswith("held.txt"):
            raise PermissionError(13, "in use", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse)
    monkeypatch.setattr(os, "remove", refuse)
    problems = ws.cleanup()
    monkeypatch.undo()
    assert problems and "held.txt" in problems[0]
    ws.cleanup()


def test_a_check_says_when_its_folder_could_not_be_removed(make_repo, monkeypatch):
    monkeypatch.setattr(sandbox.Workspace, "cleanup", lambda self: [f"{self.dir}{os.sep}held.txt: in use"])
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n"},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, mutants=False))
    assert any("could not remove" in note and "held.txt" in note for note in result.notes), result.notes


def _stale(folder: Path, name: str, hours: float) -> Path:
    path = folder / name
    (path / "run-1").mkdir(parents=True)
    (path / "run-1" / "x.json").write_text("{}", encoding="utf-8")
    when = time.time() - hours * 3600
    for p in (path / "run-1" / "x.json", path / "run-1", path):
        os.utime(p, (when, when))
    return path


def test_the_sweep_removes_only_old_abandoned_llmproof_folders(tmp_path):
    old = _stale(tmp_path, "llmproof-abandoned", 48)
    fresh = _stale(tmp_path, "llmproof-recent", 2)
    other = _stale(tmp_path, "someone-elses", 48)
    busy = sandbox.Workspace(parent=tmp_path)  # a run going on now, made long ago
    try:
        when = time.time() - 48 * 3600
        os.utime(busy.dir, (when, when))
        removed = sandbox.sweep(tmp_path, older_than=DAY)
        assert removed == [old] and not old.exists()
        assert fresh.exists() and other.exists() and busy.dir.exists()
    finally:
        busy.cleanup()


def test_the_sweep_never_follows_a_link_out_of_a_folder_it_removes(tmp_path):
    precious = tmp_path / "node_modules"  # as a killed JavaScript run leaves a junction to yours
    (precious / "pkg").mkdir(parents=True)
    (precious / "pkg" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    old = _stale(temp, "llmproof-killed-js-run", 48)
    link = old / "base" / "node_modules"
    link.parent.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(precious), str(link))
    else:
        os.symlink(precious, link, target_is_directory=True)
    when = time.time() - 48 * 3600
    os.utime(old, (when, when))
    assert sandbox.sweep(temp, older_than=DAY) == [old] and not old.exists()
    assert (precious / "pkg" / "index.js").read_text(encoding="utf-8") == "module.exports = 1\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX owners; on Windows only the user's own temporary folder is swept")
def test_the_sweep_leaves_another_users_folders_alone(tmp_path, monkeypatch):
    old = _stale(tmp_path, "llmproof-not-mine", 48)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(old).st_uid + 1)
    assert sandbox.sweep(tmp_path, older_than=DAY) == [] and old.exists()


NESTING_TEST = '''import subprocess, sys

from calc import double


def test_double_and_check_it_again():
    assert double(2) == 4
    # A project whose own tests run llmproof (as llmproof's do): a nested run makes folders of its own.
    subprocess.run([sys.executable, "-m", "llmproof", "check", ".", "--examples", "3", "--quiet"],
                   capture_output=True, timeout=600)
'''


@pytest.mark.parametrize("marker", ["Checking 1 changed function", "Planting", "Checking each"])
def test_a_check_killed_in_any_phase_leaves_at_most_its_own_folder(make_repo, tmp_path, marker):
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "test_calc.py": NESTING_TEST},
                     {"calc.py": "def double(x: int) -> int:\n    return x * 2 + (x > 100)\n"})
    temp = tmp_path / "temp"
    temp.mkdir()
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), PYTHONUTF8="1",
               PYTHONPATH=os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]))
    proc = subprocess.Popen([sys.executable, "-m", "llmproof", "check", str(repo), "--examples", "20", "--jobs", "1"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    try:
        for line in proc.stderr:
            if marker in line:
                time.sleep(1.5)  # well into the phase, with its processes running
                break
    finally:
        proc.kill()
        proc.wait(timeout=60)
    time.sleep(3)  # anything it started has had time to do more harm
    assert len(_ours(temp)) <= 1, [p.name for p in _ours(temp)]


def test_many_quick_checks_leave_nothing_behind(make_repo, tmp_path, monkeypatch):
    runs = int(os.environ.get("LLMPROOF_LEAK_RUNS", "20"))  # 500 for the full evidence run (TESTING.md)
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n"},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    for _ in range(runs):
        check(Options(path=str(repo), python=sys.executable, examples=2, jobs=1, mutants=False))
    assert _ours(temp) == []


def test_llmproof_clean_removes_what_killed_runs_left_and_nothing_else(tmp_path, monkeypatch, capsys):
    from llmproof import cli

    old = _stale(tmp_path, "llmproof-left-by-a-killed-run", 30)
    young = _stale(tmp_path, "llmproof-from-this-morning", 3)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    assert cli.main(["clean"]) == 0
    assert not old.exists() and young.exists()
    assert "removed 1 folder that earlier runs left behind" in capsys.readouterr().out
    assert cli.main(["clean", "--older-than", "1"]) == 0 and not young.exists()
