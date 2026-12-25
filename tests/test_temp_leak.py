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


def test_processes_a_check_starts_keep_their_temporary_files_inside_its_workspace(tmp_path):
    shows = tmp_path / "shows_temp.py"
    shows.write_text("import tempfile\n\nprint(tempfile.gettempdir())\n", encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        env = ws.env()
        for name in ("TEMP", "TMP", "TMPDIR"):
            assert _inside(env[name], ws.dir), name
        seen = subprocess.run([sys.executable, str(shows)], env=env, capture_output=True, text=True,
                              check=True).stdout.strip()
        assert _inside(seen, ws.dir)  # so a nested run's folders go when this one does
    finally:
        assert ws.cleanup() == []
    assert not ws.dir.exists()


def test_a_runs_temporary_files_go_as_soon_as_it_ends():
    # On llmshift, cleaning up took a minute: every run's pytest folders piled up in the workspace until the
    # end. Now each run's go when it ends, in the worker that ran it, while the others keep working.
    ws = sandbox.Workspace()
    try:
        script = ws.dir / "many.py"
        script.write_text("import pathlib, tempfile\nfor i in range(200):\n    pathlib.Path(tempfile.mkdtemp(), 'f')"
                          ".write_text('x')\nprint(tempfile.gettempdir())\n", encoding="utf-8")
        run = sandbox.run([sys.executable, str(script)], ws.dir, ws.env(), 60)
        used = Path(run.output.strip().splitlines()[-1])
        assert _inside(used, ws.tmp) and not used.exists(), used
        assert not list(ws.tmp.iterdir())
    finally:
        assert ws.cleanup() == []


def test_a_run_goes_on_where_a_cleaner_removed_the_empty_temporary_folder():
    # On 25 December 2026 a check on a laptop short of disk space ended in a FileNotFoundError: between two of its runs
    # something had removed the workspace's tmp folder. Programs that clean the temporary folder take empty ones.
    ws = sandbox.Workspace()
    try:
        script = ws.dir / "where.py"
        script.write_text("import tempfile\nprint(tempfile.gettempdir())\n", encoding="utf-8")
        ws.tmp.rmdir()
        run = sandbox.run([sys.executable, str(script)], ws.dir, ws.env(), 60)
        assert run.code == 0 and _inside(run.output.strip(), ws.tmp), run.output
    finally:
        assert ws.cleanup() == []


def test_cleanup_removes_paths_longer_than_windows_allows():
    # llmshift has a test that makes paths past 260 characters. With each run's own temporary folder, 17
    # characters deeper, its files were left behind: only the top folder got Windows' long-path form.
    ws = sandbox.Workspace()
    top = "\\\\?\\" + str(ws.tmp) if os.name == "nt" else str(ws.tmp)  # the long-path form, to make it at all
    deep = os.path.join(top, *["a_fairly_long_directory_name_x"] * 12)
    os.makedirs(deep)
    with open(os.path.join(deep, "app.py"), "w", encoding="utf-8") as fh:
        fh.write("x = 1\n")
    assert len(deep) > 300
    assert ws.cleanup() == [] and not ws.dir.exists()


def test_cleanup_removes_read_only_files_and_folders():
    ws = sandbox.Workspace()
    stuck = ws.dir / "run-1" / "readonly.txt"
    stuck.parent.mkdir()
    stuck.write_text("x", encoding="utf-8")
    os.chmod(stuck, stat.S_IREAD)  # on Windows this alone stopped rmtree(ignore_errors=True)
    os.chmod(stuck.parent, stat.S_IREAD | stat.S_IEXEC)
    assert ws.cleanup() == []
    assert not ws.dir.exists()


def test_read_only_files_are_removed_without_waiting(tmp_path):
    # git makes the files of its object store read-only. On Windows each one refused the first try, and the
    # second came 0.1 s later: a run of llmshift's tests left 1,536 files (750 of them git's), and removing them
    # took 38 s, while the next planted bug waited. A read-only flag needs no waiting, only clearing.
    folder = tmp_path / "llmproof-for_test" / "run"  # named as llmproof's own: it removes nothing else
    objects = folder / "repo" / ".git" / "objects" / "ab"
    objects.mkdir(parents=True)
    for i in range(40):
        (objects / f"{i:038x}").write_bytes(b"blob")
        os.chmod(objects / f"{i:038x}", stat.S_IREAD)
    started = time.monotonic()
    assert sandbox.remove_tree(folder) == []
    assert not folder.exists() and time.monotonic() - started < 1.0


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


def test_a_workspace_that_could_not_all_be_removed_is_still_swept_later(tmp_path, monkeypatch):
    # A cleanup that failed on one file had already removed the lock file and the harness: what was left no
    # longer looked like a workspace, so no sweep would ever finish it. Six such folders sat in %TEMP%.
    ws = sandbox.Workspace(parent=tmp_path)
    (ws.dir / "zz-held.txt").write_text("x", encoding="utf-8")
    real = os.unlink

    def refuse(path, *args, **kwargs):  # as an antivirus scanner holding the file would
        if str(path).endswith("zz-held.txt"):
            raise PermissionError(13, "in use", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse)
    monkeypatch.setattr(os, "remove", refuse)
    assert ws.cleanup()
    monkeypatch.undo()
    assert sandbox._workspace(ws.dir)  # it still says what it is
    _age(ws.dir, 48)
    assert sandbox.sweep(tmp_path, older_than=DAY) == [ws.dir] and not ws.dir.exists()


def test_a_check_says_when_its_folder_could_not_be_removed(make_repo, monkeypatch):
    real = sandbox.Workspace.cleanup  # still removes the folder: this test once left one behind on every run
    monkeypatch.setattr(sandbox.Workspace, "cleanup", lambda self: real(self) + [f"{self.dir}{os.sep}held.txt: in use"])
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n"},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, mutants=False))
    assert any("could not remove" in note and "held.txt" in note for note in result.notes), result.notes


def _age(path: Path, hours: float) -> Path:
    when = time.time() - hours * 3600
    for p in sorted(path.rglob("*"), reverse=True) + [path]:
        os.utime(p, (when, when))
    return path


def _abandoned(folder: Path, hours: float) -> Path:
    """What a killed run leaves: its workspace, with the lock and the proxy gone with the process."""
    ws = sandbox.Workspace(parent=folder)
    ws._lock.close()
    ws.proxy.close()  # left open, its listener and thread outlived the test, to the end of the session
    (ws.dir / "run-1").mkdir()
    (ws.dir / "run-1" / "x.json").write_text("{}", encoding="utf-8")
    return _age(ws.dir, hours)


def test_the_sweep_removes_only_old_abandoned_llmproof_folders(tmp_path):
    old = _abandoned(tmp_path, 48)
    fresh = _abandoned(tmp_path, 2)
    other = tmp_path / "someone-elses"
    other.mkdir()
    _age(other, 48)
    first = tmp_path / "a-folder-of-yours"  # its name comes before every workspace's
    first.mkdir()
    _age(first, 48)
    busy = sandbox.Workspace(parent=tmp_path)  # a run going on now, made long ago
    try:
        when = time.time() - 48 * 3600
        os.utime(busy.dir, (when, when))
        removed = sandbox.sweep(tmp_path, older_than=DAY)
        assert removed == [old] and not old.exists()
        assert fresh.exists() and other.exists() and busy.dir.exists() and first.exists()
    finally:
        busy.cleanup()


def test_the_sweep_never_follows_a_link_out_of_a_folder_it_removes(tmp_path):
    precious = tmp_path / "node_modules"  # as a killed JavaScript run leaves a junction to yours
    (precious / "pkg").mkdir(parents=True)
    (precious / "pkg" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    old = _abandoned(temp, 48)  # a killed JavaScript run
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


@pytest.mark.parametrize("kind", ["symlink", "junction"])
def test_the_sweep_never_follows_a_link_named_as_a_workspace_to_one_somewhere_else(tmp_path, kind):
    # mutmut #13 (run 50888882923): a sweep that looked through such a link, and removed what it found there,
    # went unseen. Looking through a junction takes more than that: a symbolic link shows it.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    old = _abandoned(elsewhere, 48)
    temp = tmp_path / "temp"
    temp.mkdir()
    link = temp / "llmproof-linkedto"  # named as mkdtemp names a workspace
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions are Windows' own")
        import _winapi
        _winapi.CreateJunction(str(old), str(link))
    else:
        try:
            os.symlink(old, link, target_is_directory=True)
        except OSError as exc:  # Windows, for a user without the right to make one
            pytest.skip(f"no symbolic links here: {exc}")
    assert sandbox.sweep(temp, older_than=DAY) == []
    assert (old / "run-1" / "x.json").read_text(encoding="utf-8") == "{}" and os.path.lexists(link)


@pytest.mark.skipif(os.name == "nt", reason="POSIX owners; on Windows only the user's own temporary folder is swept")
def test_the_sweep_leaves_another_users_folders_alone(tmp_path, monkeypatch):
    old = _abandoned(tmp_path, 48)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(old).st_uid + 1)
    assert sandbox.sweep(tmp_path, older_than=DAY) == [] and old.exists()


def test_the_sweep_never_touches_a_folder_llmproof_did_not_make(tmp_path):
    # This project's own clone of llmshift lived in %TEMP% as llmproof-llmshift, and vanished once. A name
    # is not enough: the sweep removes only workspaces, and writes nothing into folders it leaves.
    clone = tmp_path / "llmproof-llmshift"  # eight letters, like a name mkdtemp makes
    (clone / ".git").mkdir(parents=True)
    (clone / "README.md").write_text("mine\n", encoding="utf-8")
    fork = tmp_path / "llmproof-fork"
    fork.mkdir()
    for path in (clone, fork):
        _age(path, 72)
    assert sandbox.sweep(tmp_path, older_than=DAY) == []
    assert sorted(p.name for p in clone.iterdir()) == [".git", "README.md"] and not list(fork.iterdir())


def test_a_workspace_kept_on_purpose_is_never_swept(tmp_path):
    ws = sandbox.Workspace(keep=True, parent=tmp_path)  # --keep: you asked to look inside it
    assert ws.cleanup() == []
    _age(ws.dir, 72)
    assert sandbox.sweep(tmp_path, older_than=DAY) == [] and (ws.bin / "llmproof_harness.py").is_file()
    sandbox.remove_tree(ws.dir)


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
        proc.stderr.close()  # left open, its pipe is a ResourceWarning: an error under -W error (G2)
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

    old = _abandoned(tmp_path, 30)  # left by a killed run
    young = _abandoned(tmp_path, 3)  # from this morning
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr("llmproof.isolate.forget", lambda: [])  # never this machine's sandbox rights (Windows)
    assert cli.main(["clean"]) == 0
    assert not old.exists() and young.exists()
    assert "removed 1 folder that earlier runs left behind" in capsys.readouterr().out
    assert cli.main(["clean", "--older-than", "1"]) == 0 and not young.exists()
