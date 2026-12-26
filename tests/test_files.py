"""Your project's files, as the code llmproof runs finds them (_files.py): what that code finds is what it would find in your
project's folder, a call at a time, and no file of yours changes."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from llmproof import render, replay, report, sandbox
from llmproof import session as session_mod
from llmproof.engine import Options, check
from llmproof.keep import keep

HERE = Path(__file__).parent / "files"


@pytest.fixture
def workspace():
    ws = sandbox.Workspace()
    shutil.copyfile(HERE / "run.py", ws.bin / "run.py")
    yield ws
    ws.cleanup()


def _put(folder: Path, files: dict) -> Path:
    for rel, held in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(held if isinstance(held, bytes) else held.encode("utf-8"))
    return folder


def _held(folder: Path) -> dict:
    """Everything in a folder: what each file holds, and when it was last changed."""
    return {str(path.relative_to(folder)): (path.stat().st_mtime_ns, path.read_bytes()) if path.is_file() else None
            for path in sorted(folder.rglob("*"))}


def _ran(ws: sandbox.Workspace, how: str, work: Path, project: Path, operations: str, old: dict | None = None) -> dict:
    """How each operation ended: {name: {"value"} or {"raises", ...}}, for real with what it "left" in files, and through the view with
    what it "changed", what each of those "holds" and which "stood" there before, what it "asked" for and "needs", and whether it
    "sought" what it goes without."""
    job = {"project": str(project), "work": str(work), "operations": operations, "old": old or {}}
    run = sandbox.run([sys.executable, str(ws.bin / "run.py"), how, str(ws.file("job", job))], ws.scratch(), ws.env(), 300)
    assert run.code == 0, run.output[-3000:]
    return json.loads((work / "ended.json").read_text(encoding="utf-8"))


def _both(ws: sandbox.Workspace, tmp_path: Path, project: Path, operations: str, checkout: Path | None = None,
          old: dict | None = None) -> dict:
    """{name: (how it ended for real, how it ended as llmproof runs it)} for each operation that didn't end the same, that left
    something in files that llmproof doesn't tell as it is, or that changed one that it doesn't name."""
    work = tmp_path / "real"
    work.mkdir()
    with ThreadPoolExecutor(2) as pool:
        real = pool.submit(_ran, ws, "real", work, checkout or project, operations)
        view = pool.submit(_ran, ws, "view", ws.dir, project, operations, old)
        wanted, found = real.result(), view.result()
    assert len(wanted) > 30 and set(wanted) == set(found)
    how = ("value", "raises", "says", "errno", "winerror", "filename", "filename2")
    ended = {name: [{key: one[name][key] for key in how if key in one[name]} for one in (wanted, found)] for name in wanted}
    return {**{name: (real, view) for name, (real, view) in ended.items() if real != view},
            **{f"{name}'s files": (wanted[name]["left"], found[name]["holds"]) for name in wanted
               if not _as_left(wanted[name]["left"], found[name]["holds"])},
            **{f"{name}'s names": (wanted[name]["left"], found[name]["changed"]) for name in wanted
               if not all(any(f"{rel}/".startswith(f"{changed}/") for changed in found[name]["changed"]) for rel in wanted[name]["left"])}}


def _as_left(left: dict, holds: dict) -> bool:
    """Whether what llmproof says of the files a call changed (View.contents) is what the call leaves for real."""
    def same(real: str, told: list) -> bool:
        if told[0] == "text":
            return bytes.fromhex(real).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n") == told[1]
        return real == {"gone": "gone", "folder": "folder", "link": f"-> {told[-1]}", "bytes": told[-1]}.get(told[0], real)

    return left.keys() == holds.keys() and all(same(left[name], holds[name]) for name in left)


# ---------------------------------------------------------------- what code does with files, for real and as llmproof runs it

def test_code_finds_and_changes_files_as_it_would_in_your_project_and_yours_stay_as_they_are(tmp_path, workspace):
    project = _put(tmp_path / "project", {
        "data.json": '{"n": 1}', "settings.ini": "[a]\nb = 1\n", "sub/a.txt": "first\nsecond\n",
        "sub/deep/b.txt": "deep", "locked.txt": "locked", "operations.py": (HERE / "operations.py").read_bytes()})
    db = sqlite3.connect(str(project / "app.db"))
    db.execute("create table notes (text)")
    db.execute("insert into notes values ('first')")
    db.commit()
    db.close()
    os.chmod(project / "locked.txt", stat.S_IREAD)
    before = _held(project)
    try:
        apart = _both(workspace, tmp_path, project, "operations")
        for name in ("in_a_pool", "in_a_process"):  # what another process leaves in files isn't told, only which it changes
            apart.pop(f"{name}'s files", None)
        assert apart == {}
        assert _held(project) == before
    finally:
        os.chmod(project / "locked.txt", stat.S_IREAD | stat.S_IWRITE)


def test_the_old_version_finds_every_file_where_the_old_commit_had_it(tmp_path, workspace):
    where = "\n\n\ndef where():\n    return __file__\n\n\ndef breaks():\n    return 1 / 0\n"
    old = {"pkg/__init__.py": "", "pkg/a.py": f"VERSION = 1{where}", "pkg/same.py": "VERSION = 0\n",
           "pkg/gone.py": "WHAT = 'gone'\n", "pkg/sub_gone/__init__.py": "", "pkg/sub_gone/y.py": "WHAT = 'y'\n",
           "util.py": "WHAT = 'module'\n", "conf/__init__.py": "WHAT = 'package'\n", "oldtop.py": "",
           "pkg/res.txt": "old resource", "pkg/gone.txt": "gone resource", "data/changed.json": "old",
           "data/gone.json": "gone", "data/same.json": "same", "old_folder/deep/z.txt": "z", "templates/t.txt": "t"}
    new = {"pkg/__init__.py": "", "pkg/a.py": f"\n# moved\nVERSION = 2\nonly_new = 3{where}",
           "pkg/same.py": "VERSION = 0\n", "pkg/fresh.py": "", "pkg/sub_new/__init__.py": "", "pkg/sub_new/x.py": "",
           "util/__init__.py": "WHAT = 'package'\n", "conf.py": "WHAT = 'module'\n", "newtop.py": "",
           "pkg/res.txt": "new resource", "pkg/added.txt": "added resource", "data/changed.json": "new one",
           "data/added.json": "added", "data/same.json": "same", "new_folder/in/n.txt": "n", "templates/t.txt": "t",
           "templates/new/only.txt": "only"}
    kept = {"old_operations.py": (HERE / "old_operations.py").read_bytes()}
    ignored = {"notes/today.txt": "today", "local.txt": "local"}  # by git, so the old version finds them as they are now
    project = _put(tmp_path / "project", {**new, **ignored, **kept})
    checkout = _put(tmp_path / "checkout", {**old, **ignored, **kept})
    _put(workspace.base, {**old, **kept})
    before = _held(project), _held(workspace.base)
    touched = sorted(rel for rel in {*old, *new} if old.get(rel) != new.get(rel))
    assert _both(workspace, tmp_path, project, "old_operations", checkout,
                 {"base": str(workspace.base), "touched": touched}) == {}
    assert (_held(project), _held(workspace.base)) == before


# ---------------------------------------------------------------- what llmproof promises of it

def _calls(ws: sandbox.Workspace, tmp_path: Path, source: str, files: dict | None = None, **home) -> dict:
    """How each function of a module of yours ended, each a call of its own, and what your project then holds: "held"."""
    names = "\n\nNAMES = [name for name, value in list(globals().items()) if name.startswith('call_')]\n"
    project = _put(tmp_path / "project", {"app.py": source + names, **(files or {})})
    before = _held(project)
    found = _ran(ws, "view", ws.dir, project, "app", home)
    assert _held(project) == before
    return found


COUNTS = '''
import json
import os


def call_1():
    with open("count.json") as fh:
        n = json.load(fh) + 1
    with open("count.json", "w") as fh:
        json.dump(n, fh)
    with open("count.json") as fh:
        return json.load(fh)


call_2 = call_1


def call_3():
    os.remove("count.json")
    return os.path.exists("count.json")


call_4 = call_1
'''


def test_every_call_starts_from_your_files_as_they_are(tmp_path, workspace):
    found = _calls(workspace, tmp_path, COUNTS, {"count.json": "1"})
    assert [found[f"call_{n}"]["value"] for n in (1, 2, 3, 4)] == [2, 2, False, 2]
    assert [found[f"call_{n}"]["changed"] for n in (1, 3)] == [["count.json"], ["count.json"]]


def test_every_call_starts_from_what_your_module_made_as_it_loaded(tmp_path, workspace):
    found = _calls(workspace, tmp_path, '''
import os

os.makedirs("cache")
open("cache/index", "w").close()


def call_1():
    os.rename("cache/index", "cache/old")
    return sorted(os.listdir("cache"))


def call_2():
    return sorted(os.listdir("cache"))
''')
    assert (found["call_1"]["value"], found["call_2"]["value"]) == (["old"], ["index"])
    assert (found["call_1"]["changed"], found["call_2"]["changed"]) == (["cache/index", "cache/old"], [])


def test_what_a_call_changes_is_named_from_your_project_or_your_home_or_in_full(tmp_path, workspace):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    found = _calls(workspace, tmp_path, f'''
import os
import tempfile


def call_makes():
    os.makedirs("out/deep")
    open("out/deep/a.txt", "w").close()
    open({str(outside / "b.txt")!r}, "w").close()
    open(os.path.expanduser("~/llmproof-test.txt"), "w").close()


def call_unmakes():
    open("a.txt", "w").close()
    os.remove("a.txt")


def call_in_the_temporary_folder():
    with tempfile.TemporaryDirectory() as folder:
        open(os.path.join(folder, "a.txt"), "w").close()
''')
    home, elsewhere = Path.home(), outside / "b.txt"  # on Windows the temporary folder is in your home
    called = f"~/{elsewhere.relative_to(home).as_posix()}" if home in elsewhere.parents else elsewhere.as_posix()
    assert sorted(found["call_makes"]["changed"]) == sorted(["out", called, "~/llmproof-test.txt"])
    assert found["call_unmakes"]["changed"] == found["call_in_the_temporary_folder"]["changed"] == []
    assert list(outside.iterdir()) == [] and not Path("~/llmproof-test.txt").expanduser().exists()


def test_what_a_call_leaves_in_files_is_told_by_what_they_hold(tmp_path, workspace):
    found = _calls(workspace, tmp_path, '''
import gzip
import os
import pickle
import shutil


def _write(name, held, mode="w", **how):
    with open(name, mode, **how) as file:
        file.write(held)


def call_text():
    _write("out.csv", "a,1\\r\\nb,2\\n", newline="")


def call_bytes():
    _write("a.bin", b"\\x00\\xff", "wb")
    _write("b.bin", b"a\\x00b", "wb")


def call_dated():
    with gzip.open("a.gz", "wb") as file:
        file.write(b"a")
    _write("a.pkl", pickle.dumps([1]), "wb")


def call_folders():
    os.makedirs("site/empty")
    _write("site/a.html", "<p>a</p>")
    os.mkdir("site/inner")
    _write("site/inner/b.html", "<p>b</p>")


def call_removes():
    os.remove("old.txt")


def call_adds():
    _write("old.txt", "two\\n", "a")


def call_writes_the_same():
    with open("old.txt") as file:
        held = file.read()
    _write("old.txt", held)


def call_moves():
    os.rename("old.txt", "new.txt")


def call_writes_much():
    _write("big.txt", "x" * 30000)


def call_writes_secrets():
    _write(".env.local", "KEY=1")


def call_writes_many():
    for n in range(20):
        _write(f"{n}.txt", "")


def call_writes_at_home():
    _write(os.path.expanduser("~/llmproof-test.txt"), "a")


def call_makes_and_removes():
    _write("a.txt", "a")
    os.remove("a.txt")


def call_makes_a_folder_again():
    shutil.rmtree("built")
    os.makedirs("built/new")
    _write("built/b.txt", "b")
    _write("built/c.txt", "2")


def call_clears_a_folder():
    shutil.rmtree("built")
    os.mkdir("built")


def call_none():
    pass
''', {"old.txt": "one\n", "built/a.txt": "a", "built/b.txt": "b", "built/c.txt": "1", "built/deep/d.txt": "d"})
    assert {name[5:]: sorted(one["stood"]) for name, one in found.items() if one["stood"]} == {
        "removes": ["old.txt"], "adds": ["old.txt"], "moves": ["old.txt"], "makes_a_folder_again": ["built/a.txt", "built/c.txt", "built/deep"],
        "clears_a_folder": ["built/a.txt", "built/b.txt", "built/c.txt", "built/deep"]}
    holds = {name[5:]: one["holds"] for name, one in found.items()}
    assert len(holds.pop("writes_many")) == 10
    assert holds == {
        "text": {"out.csv": ["text", "a,1\nb,2\n"]},
        "bytes": {"a.bin": ["bytes", "00ff"], "b.bin": ["bytes", "610062"]},
        "dated": {"a.gz": ["other"], "a.pkl": ["other"]},
        "folders": {"site/a.html": ["text", "<p>a</p>"], "site/empty": ["folder"], "site/inner/b.html": ["text", "<p>b</p>"]},
        "removes": {"old.txt": ["gone"]},
        "adds": {"old.txt": ["text", "one\ntwo\n"]},
        "writes_the_same": {},
        "moves": {"new.txt": ["text", "one\n"], "old.txt": ["gone"]},
        "writes_much": {"big.txt": ["other"]},
        "writes_secrets": {".env.local": ["other"]},
        "writes_at_home": {"~/llmproof-test.txt": ["text", "a"]},
        "makes_and_removes": {},
        "makes_a_folder_again": {"built/a.txt": ["gone"], "built/c.txt": ["text", "2"], "built/deep": ["gone"], "built/new": ["folder"]},
        "clears_a_folder": {name: ["gone"] for name in ("built/a.txt", "built/b.txt", "built/c.txt", "built/deep")},
        "none": {},
    }


def test_a_link_that_a_call_makes_is_told_by_where_it_leads(tmp_path, workspace):
    try:
        os.symlink("nowhere", tmp_path / "a-link")
    except OSError:
        pytest.skip("this system lets no ordinary user make links")
    found = _calls(workspace, tmp_path, '''
import os


def call_by_name():
    os.symlink("v2", "latest", target_is_directory=True)


def call_in_full():
    os.symlink(os.path.abspath("v2"), "latest", target_is_directory=True)


def call_in_a_folder():
    os.symlink("a.txt", "v2/b.txt")


def call_in_place_of_a_file():
    os.symlink("v2/a.txt", "new.txt")
    os.replace("new.txt", "old.txt")


def call_to_what_is_not_there():
    os.symlink("nope", "latest")


def call_out_of_the_project():
    os.symlink(os.path.abspath(os.sep), "latest", target_is_directory=True)


def call_writes_through_it():
    os.symlink("v2", "latest", target_is_directory=True)
    with open("latest/a.txt", "w") as file:
        file.write("new")
''', {"old.txt": "one", "v2/a.txt": "a"})
    assert {name[5:]: one["holds"] for name, one in found.items()} == {
        "by_name": {"latest": ["link", "v2"]},
        "in_full": {"latest": ["link", "v2"]},
        "in_a_folder": {"v2/b.txt": ["link", "v2/a.txt"]},
        "in_place_of_a_file": {"old.txt": ["link", "v2/a.txt"]},
        "to_what_is_not_there": {"latest": ["link", "nope"]},
        "out_of_the_project": {"latest": ["other"]},
        "writes_through_it": {"latest": ["link", "v2"], "v2/a.txt": ["text", "new"]},
    }


def test_your_files_of_secrets_are_there_for_no_code_and_those_git_keeps_are(tmp_path, workspace):
    found = _calls(workspace, tmp_path, '''
import os


def _text(path):
    with open(path) as fh:
        return fh.read()


def call_reads():
    return _text(".env")


def call_lists():
    there = [os.path.exists(name) for name in (".env", "deploy/key.pem")]
    return sorted(name for name in os.listdir() if name != "app.py"), *there


def call_reads_the_example():
    return _text(".env.example")


def call_writes():
    with open(".env", "a") as fh:
        fh.write("B=2")
    return _text(".env")
''', {".env": "TOKEN=hunter2", ".env.example": "TOKEN=", "deploy/key.pem": "hunter2"}, shared=[".env.example"])
    assert found["call_reads"]["raises"] == "FileNotFoundError" and ["kept file", ".env", True] in found["call_reads"]["asked"]
    assert found["call_lists"]["value"] == [[".env.example", "deploy"], False, False]
    assert ["kept file", ".env", True] in found["call_lists"]["asked"]  # its answer rests on what llmproof kept back
    assert found["call_reads_the_example"]["value"] == "TOKEN="
    assert found["call_writes"]["value"] == "B=2" and "hunter2" not in json.dumps(found)


def test_a_change_llmproof_has_no_copy_for_is_refused(tmp_path, workspace):
    # Neither goes through open() or a function of os's: Python tells llmproof of it as it happens
    found = _calls(workspace, tmp_path, '''
import _io
import os
import sys


def call_low():
    return _io.FileIO(os.path.join(os.path.dirname(__file__), "data.json"), "w")


def call_low_reading():
    return _io.FileIO(__file__).read(3)


def call_registry():
    import winreg
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, "Software\\\\llmproof: no such key")
''', {"data.json": "{}"})
    assert found["call_low"]["raises"] == "PermissionError"
    assert "llmproof keeps the code it runs from changing your files" in found["call_low"]["says"]
    assert found["call_low"]["asked"] == [["kept file", "data.json", True]]  # llmproof's doing, never your code's
    assert found["call_low_reading"]["value"] == "b:\nim"
    if sys.platform == "win32":
        assert "llmproof keeps the code it runs from changing the Windows registry" in found["call_registry"]["says"]


def test_a_file_too_big_to_copy_can_be_read_and_written_anew_but_not_changed(tmp_path, workspace):
    source = '''
import os
import sqlite3


def call_changes():
    with open("big.bin", "r+b") as fh:
        return len(fh.read(10))


def call_reads():
    with open("big.bin", "rb") as fh:
        return len(fh.read(10))


def call_writes_anew():
    with open("big.bin", "wb") as fh:
        fh.write(b"x")
    return os.path.getsize("big.bin")


def call_asks():
    return sqlite3.connect("big.db").execute("select name, length(photo) from people").fetchall()


def call_tells():
    sqlite3.connect("file:big.db?mode=rw", uri=True).execute("insert into people values ('ben', null)")
'''
    project = _put(tmp_path / "project", {"app.py": ""})
    with open(project / "big.bin", "wb") as fh:
        fh.truncate(20_000_001)
    db = sqlite3.connect(str(project / "big.db"))
    db.execute("create table people (name, photo)")
    db.execute("insert into people values ('ann', zeroblob(20000001))")
    db.commit()
    db.close()
    found = _calls(workspace, tmp_path, source)
    assert found["call_changes"]["says"].startswith("[Errno 27] llmproof copies no file this big")
    assert ["kept file", "big.bin", True] in found["call_changes"]["asked"]  # llmproof's doing, never your code's
    assert found["call_reads"]["value"] == 10 and ["file", "big.bin", False] in found["call_reads"]["asked"]
    assert found["call_writes_anew"]["value"] == 1
    assert found["call_asks"]["value"] == [["ann", 20000001]]
    assert found["call_tells"]["says"] == "attempt to write a readonly database"


def test_what_a_process_of_the_codes_own_does_with_files_says_nothing(tmp_path, workspace):
    # Each process has copies of its own: work done in turn before, and in several processes now, is no change of behaviour
    found = _calls(workspace, tmp_path, '''
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor

SPAWN = multiprocessing.get_context("spawn")


def _text(path):
    with open(path) as fh:
        return fh.read()


def _part(n):
    with open(f"part-{n}.txt", "w") as fh:
        fh.write(str(n))


def call_gathers():
    with ProcessPoolExecutor(2, mp_context=SPAWN) as pool:
        list(pool.map(_part, range(2)))
    return [_text(f"part-{n}.txt") for n in range(2)]


def call_hands_over():
    with open("todo.txt", "w") as fh:
        fh.write("milk")
    with ProcessPoolExecutor(1, mp_context=SPAWN) as pool:
        return pool.submit(_text, "todo.txt").result()


def call_lists():
    with ProcessPoolExecutor(1, mp_context=SPAWN) as pool:
        pool.submit(_part, 7).result()
    return os.listdir("parts")


def call_neither():
    with ProcessPoolExecutor(1, mp_context=SPAWN) as pool:
        return pool.submit(_text, "data.txt").result()


def call_looks():  # that a folder is there, which each step of a path asks (os.path.realpath)
    with ProcessPoolExecutor(1, mp_context=SPAWN) as pool:
        pool.submit(_text, "data.txt").result()
    return os.path.isdir("parts") and os.path.isdir(os.path.dirname(os.path.realpath(__file__)))


def call_none():
    return _text("data.txt")
''', {"data.txt": "kept", "parts/1.txt": "1"})
    for name, file in (("call_gathers", "part-0.txt"), ("call_hands_over", "todo.txt")):
        assert found[name]["raises"] == "FileNotFoundError" and ["shared file", file, True] in found[name]["asked"], found[name]
    assert found["call_lists"]["value"] == ["1.txt"] and ["shared file", "parts", True] in found["call_lists"]["asked"]
    assert [found[name]["value"] for name in ("call_neither", "call_looks", "call_none")] == ["kept", True, "kept"]
    assert not [name for call in ("call_neither", "call_looks", "call_none") for _, name, missed in found[call]["asked"] if missed]


def test_what_a_process_of_the_codes_own_changes_is_named(tmp_path, workspace):
    """So that the test of such a call puts it back: run by hand, it changes your files for real."""
    found = _calls(workspace, tmp_path, '''
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor

SPAWN = multiprocessing.get_context("spawn")
KEPT = []


def _part(n):
    with open(f"out/part-{n}.txt", "w") as fh:
        fh.write(str(n))


def _process(target, *args):
    child = SPAWN.Process(target=target, args=args)
    child.start()
    child.join()


def _hands_on(name):
    _process(os.remove, name)


def call_writes():
    with ProcessPoolExecutor(2, mp_context=SPAWN) as pool:
        list(pool.map(_part, range(2)))


def call_moves():
    _process(os.replace, "data.txt", "old.txt")


def call_hands_on():
    _process(_hands_on, "data.txt")


def call_keeps_a_pool():
    KEPT.append(ProcessPoolExecutor(1, mp_context=SPAWN))
    KEPT[0].submit(_part, 7).result()


def call_uses_it_again():
    KEPT[0].submit(_part, 8).result()


def call_ends_it():
    KEPT[0].shutdown()


def call_none():
    pass
''', {"data.txt": "kept", "out/a.txt": "a"})
    assert {name[5:]: one["changed"] for name, one in found.items()} == {
        "writes": ["out/part-0.txt", "out/part-1.txt"], "moves": ["data.txt", "old.txt"], "hands_on": ["data.txt"],
        "keeps_a_pool": ["out/part-7.txt"], "uses_it_again": ["out/part-8.txt"], "ends_it": [], "none": []}


def test_a_call_says_what_it_needs_of_your_project_and_can_go_without_it(tmp_path, workspace):
    source = """
import json
import os
import shutil
from pathlib import Path

HERE = Path(__file__).parent


def call_reads():
    return (HERE / "data" / "a.txt").read_text()


def call_asks():
    return os.path.isfile("data/a.txt")


def call_lists():
    return sorted(os.listdir(HERE / "data"))


def call_removes():
    (HERE / "data" / "a.txt").unlink()


def call_moves():
    os.replace("data/a.txt", "b.txt")


def call_copies():
    shutil.copyfile("data/a.txt", "b.txt")


def call_changes():
    with open("data/a.txt", "r+") as fh:
        return fh.read()


def call_adds():  # or makes it, where there is none
    with open("data/a.txt", "a") as fh:
        fh.write("!")
    return Path("data/a.txt").read_text()


def call_makes_its_own():
    Path("made.txt").write_text("mine")
    return Path("made.txt").read_text()


def call_none():
    return 1
"""
    files = {"data/a.txt": "text", "data/b.txt": "b"}
    found = _calls(workspace, tmp_path, source, files)
    needs = {name: call["needs"] for name, call in found.items() if call["needs"]}
    assert needs.pop("call_lists") == ["data"] and "call_makes_its_own" not in needs and "call_none" not in needs
    assert sorted(needs) == ["call_adds", "call_asks", "call_changes", "call_copies", "call_moves", "call_reads", "call_removes"]
    assert set(map(tuple, needs.values())) == {("data/a.txt",)}
    assert not any(call["sought"] for call in found.values())

    names = list(found)
    file = _calls(workspace, tmp_path, source, files, without={name: ["data/a.txt"] for name in names})
    folder = _calls(workspace, tmp_path, source, files, without={name: ["data"] for name in names})
    for gone, rel in ((file, "data/a.txt"), (folder, "data")):
        assert {name for name, call in gone.items() if not call["sought"]} == {"call_makes_its_own", "call_none"}
        asked = {name for name, call in gone.items() if any(what.startswith(rel) for _, what, _ in call["asked"])}
        assert asked == ({"call_adds"} if gone is file else set())  # your machine doesn't lack it: only the file it made is noted
        assert {name for name, call in gone.items() if call.get("raises") == "FileNotFoundError"} == {
            "call_reads", "call_removes", "call_moves", "call_copies", "call_changes"} | (
            {"call_adds", "call_lists"} if gone is folder else set())
        assert gone["call_asks"]["value"] is False
    assert file["call_lists"]["value"] == ["b.txt"] and file["call_adds"]["value"] == "!"
    assert file["call_adds"]["changed"] == []  # what conftest.py puts back is what it went without


def test_the_folders_tools_keep_for_themselves_look_empty(tmp_path, workspace):
    found = _calls(workspace, tmp_path, '''
import os


def call_1():
    return {name: os.listdir(name) for name in (".git", "node_modules", "env")}, os.path.exists(".git/HEAD")
''', {".git/HEAD": "ref", "node_modules/a.js": "", "env/pyvenv.cfg": "", "env/lib/a.py": ""})
    assert found["call_1"]["value"] == [{".git": [], "node_modules": [], "env": []}, True]
    assert ["kept file", ".git", True] in found["call_1"]["asked"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_no_file_of_yours_is_left_open_or_held_by_a_run(tmp_path, workspace):
    # A project's folder can be moved or removed the moment a check ends (Windows refuses while a process runs in it)
    source = "import os\n\n\ndef call_1():\n    return os.getcwd()\n\n\nNAMES = ['call_1']\n"
    project = _put(tmp_path / "project", {"app.py": source})
    found = _ran(workspace, "view", workspace.dir, project, "app")
    assert found["call_1"]["value"] == "<root>"
    project.rename(tmp_path / "moved")
    assert subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# ---------------------------------------------------------------- a check, and the proofs you run by hand

TODO = '''import json
import sqlite3
from pathlib import Path

HERE = Path(__file__).parent


def add(text: str) -> int:
    todos = json.loads((HERE / "todos.json").read_text())
    todos.append(text)
    (HERE / "todos.json").write_text(json.dumps(todos))
    return len(todos)


def log(text: str) -> int:
    db = sqlite3.connect(str(HERE / "app.db"))
    with db:
        db.execute("insert into log values (?)", (text,))
    count, = db.execute("select count(*) from log").fetchone()
    db.close()
    return count


def export(name: str) -> str:
    (HERE / "out").mkdir()
    (HERE / "out" / "todos.txt").write_text(name)
    return name
'''


def _by_hand(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("LLMPROOF_")}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", *args],
                          cwd=repo, capture_output=True, text=True, timeout=120, env=env)


def _yours(repo: Path) -> dict:
    """What your project holds, less what llmproof keeps in it and git's own files."""
    return {name: held for name, held in _held(repo).items() if Path(name).parts[0] not in (".git", ".llmproof")
            and "__pycache__" not in name}


def _rights(repo: Path) -> dict:
    """What each file, folder and link of your project lets be done with it."""
    return {path.relative_to(repo).as_posix(): path.lstat().st_mode for path in repo.rglob("*") if ".llmproof" not in path.parts}


def _said(held: dict) -> dict:
    """What each file holds, whenever it was last changed."""
    return {name: found and found[1] for name, found in held.items()}


def test_a_bug_in_code_that_saves_your_data_is_proven_and_your_data_stays_as_it_is(make_repo, monkeypatch):
    repo = make_repo({"todo.py": TODO, "todos.json": '["buy milk"]', ".gitignore": "app.db\n"})
    db = sqlite3.connect(str(repo / "app.db"))
    db.execute("create table log (text)")
    db.commit()
    db.close()
    changed = TODO
    for old, new in (("return len(todos)", "return len(todos) - 1"), ("count(*) from", "count(*) + 1 from"),
                     ("return name", "return name.strip()")):
        changed = changed.replace(old, new)
    (repo / "todo.py").write_text(changed, encoding="utf-8")
    before = _yours(repo)
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    assert {f.function for f in result.findings if f.kind == "changed"} == {"todo.add", "todo.log", "todo.export"}, (
        result.notes, result.stopped)
    assert _yours(repo) == before
    said = {f.function: f.test_source for f in result.findings}
    assert "\nCHANGES = ['todos.json']  # what its call changes: conftest.py puts it back" in said["todo.add"]
    assert "\nCHANGES = ['app.db']" in said["todo.log"] and "\nCHANGES = ['out']" in said["todo.export"]

    ran = _by_hand(repo, ".llmproof/findings")  # each fails, as it says, and puts back what its call changed
    assert ran.returncode == 1 and "3 failed" in ran.stdout, ran.stdout[-2000:]
    assert _said(_yours(repo)) == _said(before)

    # One an earlier version remembered doesn't say what it changes
    remembered = session_mod.past(repo / ".llmproof" / "session.sqlite")
    for entry in remembered:
        entry["finding"]["test_source"] = re.sub(r"\nCHANGES = .*\n", "\n", entry["finding"]["test_source"])
    monkeypatch.setattr(session_mod, "past", lambda path: remembered)
    results, problem = replay.replay(repo)
    assert (problem, [r.status for r in results]) == (None, ["still fails"] * 3)
    assert _said(_yours(repo)) == _said(before)
    texts = "\n".join((repo / r.test_file).read_text(encoding="utf-8") for r in results)
    assert sorted(re.findall(r"^CHANGES = (\[.*?\])", texts, re.MULTILINE)) == ["['app.db']", "['out']", "['todos.json']"]


def test_no_report_holds_what_your_env_file_does_and_no_verdict_rests_on_it(make_repo):
    # As python-dotenv does: found by walking up from the file that asks, and read into the environment
    dotenv = """import os
import sys


def load_dotenv():
    folder = os.path.dirname(os.path.abspath(sys._getframe(1).f_code.co_filename))
    while not os.path.isfile(os.path.join(folder, ".env")):
        if folder == os.path.dirname(folder):
            return False
        folder = os.path.dirname(folder)
    with open(os.path.join(folder, ".env"), encoding="utf-8") as f:
        for line in f:
            name, _, value = line.strip().partition("=")
            os.environ.setdefault(name, value)
    return True
"""
    start = "import os\n\nfrom dotenv import load_dotenv\n\nload_dotenv()\nKEY = os.getenv('ACME_LOGIN')\n\n\ndef headers(user: str) -> dict:\n"
    repo = make_repo({"dotenv.py": dotenv, ".gitignore": ".env\n", ".env": "ACME_LOGIN=hunter2\n",
                      "pay.py": start + "    return {'Authorization': 'Bearer ' + str(KEY), 'X-User': user}\n"},
                     {"pay.py": start + "    bearer = f'Bearer {KEY}'\n    return {'Authorization': bearer, 'X-User': user.lower()}\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    assert [f.function for f in result.findings] == ["pay.headers"], (result.findings, result.notes)
    written = [path.read_bytes() for path in sorted((repo / ".llmproof").rglob("*")) if path.is_file()]
    assert len(written) > 3 and not any(b"hunter2" in held for held in written)
    assert "hunter2" not in json.dumps(report.to_json(result)) and "Bearer None" in result.findings[0].actual


NETS = """import json
import os
from pathlib import Path

HERE = Path(__file__).parent


def settings(extra: int) -> dict:
    path = HERE / "settings.json"
    found = json.loads(path.read_text()) if path.exists() else {}
    return {**found, "extra": extra}


def limit(n: int) -> int:
    try:
        with open("limit.txt") as f:
            return min(n, int(f.read()))
    except FileNotFoundError:
        return n


def notes(n: int) -> list:
    return sorted(os.listdir(HERE / "notes"))[:n] if os.path.isdir(HERE / "notes") else []


def tidy(n: int) -> int:
    if os.path.exists(HERE / "old.log"):
        os.remove(HERE / "old.log")
    return n


def quiet(n: int) -> int:
    return n if (HERE / "quiet.flag").exists() else n + 1


def save(text: str) -> bool:
    try:
        with open(HERE / "out.txt", "w") as f:
            f.write(text)
    except OSError:
        return False
    return True
"""
DROPPED = {  # what each function did about what isn't there, or can't be done -> what it does since the change
    "found = json.loads(path.read_text()) if path.exists() else {}": "found = json.loads(path.read_text())",
    """    try:
        with open("limit.txt") as f:
            return min(n, int(f.read()))
    except FileNotFoundError:
        return n
""": """    with open("limit.txt") as f:
        return min(n, int(f.read()))
""",
    """sorted(os.listdir(HERE / "notes"))[:n] if os.path.isdir(HERE / "notes") else []""":
        """sorted(path.name for path in (HERE / "notes").iterdir())[:n]""",
    """    if os.path.exists(HERE / "old.log"):
        os.remove(HERE / "old.log")
""": """    (HERE / "old.log").unlink()
""",
    "else n + 1": "else n + 2",
    """    try:
        with open(HERE / "out.txt", "w") as f:
            f.write(text)
    except OSError:
        return False
""": """    (HERE / "out.txt").write_text(text)
""",
}


def test_a_net_the_change_dropped_is_proven_and_what_the_proof_moves_aside_is_put_back(make_repo):
    files = {"settings.json": '{"rate": 3}', "limit.txt": "5", "notes/a.txt": "a", "old.log": "x", "quiet.flag": ""}
    changed = NETS
    for old, new in DROPPED.items():
        assert old in changed
        changed = changed.replace(old, new)
    repo = make_repo({"nets.py": NETS, **files}, {"nets.py": changed})
    before = _yours(repo)
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert _yours(repo) == before
    when = {f.function: dict(f.facts).get("when") for f in result.findings}
    missing = {"settings": "settings.json", "limit": "limit.txt", "notes": "notes", "tidy": "old.log", "quiet": "quiet.flag"}
    assert when == {**{f"nets.{name}": f"{rel} is missing (the test moves it aside)" for name, rel in missing.items()},
                    "nets.save": "write_text() fails: the file can't be written (made to happen, as the real call fails)"}, result.notes
    assert all(f.checked.startswith("fails on your code (2 fresh runs), passes on") for f in result.findings)
    said = {f.function: f.test_source for f in result.findings}
    assert all(f"\nGONE = [{rel!r}]  # its call finds none: conftest.py moves it aside" in said[f"nets.{name}"]
               for name, rel in missing.items())

    ran = _by_hand(repo, ".llmproof/findings")
    assert ran.returncode == 1 and "6 failed" in ran.stdout, ran.stdout[-3000:]
    assert _said(_yours(repo)) == _said(before)

    # One stopped halfway left a file aside: the next puts it back, and none writes over another of that name
    proof = next(f.test_file for f in result.findings if f.function == "nets.settings")
    (repo / "settings.json").rename(repo / "settings.json.moved-aside")
    assert "1 failed" in _by_hand(repo, proof).stdout and _said(_yours(repo)) == _said(before)
    (repo / "settings.json.moved-aside").write_text("mine", encoding="utf-8")
    ran = _by_hand(repo, proof)
    assert "1 error" in ran.stdout and "is what a test that was stopped moved aside" in ran.stdout, ran.stdout[-3000:]
    assert _said(_yours(repo)) == {**_said(before), "settings.json.moved-aside": b"mine"}


def test_what_llmproof_keeps_from_your_code_is_never_the_changes_fault(make_repo):
    # A key beside your code, which git neither keeps nor ignores: a file the change should have brought looks the same
    old = "def sign(text: str) -> str:\n    return text\n"
    new = ("from pathlib import Path\n\nKEY = Path(__file__).parent / 'server.pem'\n\n\ndef sign(text: str) -> str:\n"
           "    return f'{text}:{len(KEY.read_text())}'\n")
    repo = make_repo({"app.py": old}, {"app.py": new, "server.pem": "hunter2"})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert not result.findings, [(f.kind, f.call, f.actual) for f in result.findings]
    assert any("app.sign: each input llmproof tried needs the file server.pem, which llmproof keeps from your code" in note
               for note in result.notes), result.notes


def test_a_proof_puts_back_whatever_its_call_did_to_your_files(tmp_path):
    repo = _put(tmp_path / "repo", {"app.py": "", "kept.txt": "kept", "gone/a.txt": "a", "gone/deep/b.txt": "b",
                                    "cut.txt": "whole", "swapped": "a file", "locked.txt": "locked"})
    source = render.module_text(["A proof."], "test_it", [
        "Path('made/deep').mkdir(parents=True)", "Path('made/deep/c.txt').write_text('c')",
        "Path('new.txt').write_text('n')", "Path('cut.txt').write_text('')", "Path('locked.txt').chmod(0o400)",
        "shutil.rmtree('gone')", "Path('gone').mkdir()", "Path('gone/a.txt').write_text('other')",
        "Path('gone/x.txt').write_text('x')", "Path('swapped').unlink()", "Path('swapped').mkdir()",
        "Path('swapped/s').write_text('s')", "os.chdir('made')"],
        _imports(("pathlib", "Path"), modules=("os", "shutil")),
        changes=["made", "new.txt", "gone", "cut.txt", "swapped", "locked.txt"])
    _put(repo / ".llmproof" / "findings", {"conftest.py": render.conftest("../..", ["."]), "test_it.py": source})
    (repo / "elsewhere").mkdir()
    before = _yours(repo), os.stat(repo / "locked.txt").st_mode
    ran = _by_hand(repo / "elsewhere", "../.llmproof/findings/test_it.py")  # from wherever you run it
    assert ran.returncode == 0, ran.stdout[-2000:]
    after = _yours(repo), os.stat(repo / "locked.txt").st_mode
    assert _said(after[0]) == _said(before[0])
    assert after[1] == before[1] and after[0]["kept.txt"] == before[0]["kept.txt"]


def _links(folder: Path, **links: str) -> None:
    """Makes links in a folder: {name: what it leads to}. Skips the test where the system lets no ordinary user make any."""
    for name, leads in links.items():
        try:
            os.symlink(leads, folder / name, target_is_directory=(folder / leads).is_dir())
        except OSError:
            pytest.skip("this system lets no ordinary user make links")


def test_a_proof_puts_a_link_back_and_leaves_alone_what_it_leads_to(tmp_path):
    """A call that points "latest" at another run: its test, run by hand, put the files of the one into the folder of the other."""
    repo = _put(tmp_path / "repo", {"v1/a.txt": "one", "v2/a.txt": "two", "v2/b.txt": "b", "v2/deep/c.txt": "c", "shared.txt": "shared",
                                    "folder/a.txt": "a", "locked.txt": "locked"})
    links = {"latest": "v1", "note.txt": "shared.txt", "dead": "nowhere", "other": "v2", "gone.txt": "shared.txt", "turned": "shared.txt"}
    _links(repo, **links)
    (repo / "locked.txt").chmod(0o444)
    source = render.module_text(["A proof."], "test_it", [
        "Path('latest/a.txt').write_text('more')", "os.remove('latest')", "os.symlink('v2', 'latest', target_is_directory=True)",
        "Path('latest/a.txt').write_text('changed')", "Path('note.txt').write_text('changed')", "Path('dead').write_text('made')",
        "os.symlink('v1', 'made', target_is_directory=True)", "os.remove('gone.txt')", "Path('gone.txt').mkdir()",
        "shutil.rmtree('folder')", "os.symlink('v2', 'folder', target_is_directory=True)",
        "os.remove('turned')", "os.symlink('locked.txt', 'turned')"],
        _imports(("pathlib", "Path"), modules=("os", "shutil")),
        changes=["dead", "folder", "gone.txt", "latest", "latest/a.txt", "made", "note.txt", "turned", "v2/a.txt"])
    _put(repo / ".llmproof" / "findings", {"conftest.py": render.conftest("../..", ["."]), "test_it.py": source})
    before, rights = _said(_yours(repo)), _rights(repo)
    ran = _by_hand(repo, ".llmproof/findings/test_it.py")
    assert ran.returncode == 0, ran.stdout[-3000:]
    assert _rights(repo) == rights  # what a link leads to keeps its own: a folder nobody may enter hides its files
    assert _said(_yours(repo)) == before
    assert {path.name: os.readlink(path) for path in repo.iterdir() if path.is_symlink()} == links


def test_what_a_call_changes_through_a_link_it_then_removes_is_told_too(tmp_path, workspace):
    """The test of such a call puts back the link, and what is in the folder it led to."""
    project = _put(tmp_path / "project", {"v1/a.txt": "one", "v2/a.txt": "two"})
    _links(project, latest="v1")
    found = _calls(workspace, tmp_path, '''
import os


def call_through_it():
    with open("latest/a.txt", "w") as file:
        file.write("new")
    os.remove("latest")
''')
    assert found["call_through_it"]["changed"] == ["latest", "latest/a.txt"]


def _imports(*names: tuple[str, str], modules=()) -> render.Imports:
    imp = render.Imports()
    for module, name in names:
        imp.name(module, name)
    for module in modules:
        imp.module(module)
    return imp


def test_a_proof_runs_where_its_call_finds_its_files(make_repo):
    # Code run from src finds src/rates.json by its name alone
    source = ("import json\n\n\ndef rate(name: str) -> float:\n    with open('rates.json') as fh:\n"
              "        return json.load(fh)['EUR'] * 2\n")
    repo = make_repo({"src/rates.py": source, "src/rates.json": '{"EUR": 1.5}'}, {"src/rates.py": source.replace("* 2", "* 3")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.function for f in result.findings] == ["rates.rate"], (result.notes, result.stopped)
    assert "\nFOLDER = 'src'  # where its call finds its files" in result.findings[0].test_source
    ran = _by_hand(repo, result.findings[0].test_file)
    assert ran.returncode == 1 and "assert 4.5 == 3.0" in ran.stdout, ran.stdout[-2000:]


def test_kept_tests_leave_your_files_as_they_are_and_find_every_folder_they_import_from(tmp_path):
    repo = _put(tmp_path / "repo", {"a/one.py": "", "b/two.py": "", "todos.json": "[]"})
    findings = repo / ".llmproof" / "findings"
    # Kept by an earlier version: its conftest.py puts nothing back, and starts imports from one folder
    _put(repo / "tests" / "llmproof", {"conftest.py": '''"""Written by llmproof. Kept by llmproof keep. Lets these tests import your project."""
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("LLMPROOF_PROJECT_ROOT") or Path(__file__).resolve().parent / '../..')

for folder in reversed(['a']):
    sys.path.insert(0, str((ROOT / folder).resolve()))
''', "test_one_catches_bug.py": "import one\n\n\ndef test_one():\n    assert one\n"})
    writes = render.module_text(["Kept."], "test_two", ["assert two", "Path('todos.json').write_text('[1]')"],
                                _imports(("pathlib", "Path"), modules=("two",)), changes=["todos.json"])
    _put(findings, {"conftest.py": render.conftest("../..", ["b"]), "test_two_catches_bug.py": writes})
    assert sorted(path.name for path in keep(repo)) == ["conftest.py", "test_two_catches_bug.py"]
    ran = _by_hand(repo, "tests/llmproof")
    assert ran.returncode == 0 and "2 passed" in ran.stdout, ran.stdout[-2000:]
    assert (repo / "todos.json").read_text(encoding="utf-8") == "[]"
    (repo / "tests" / "llmproof" / "conftest.py").write_text("# your own\n", encoding="utf-8")
    assert [path.name for path in keep(repo)] == ["test_two_catches_bug_2.py"]
    assert (repo / "tests" / "llmproof" / "conftest.py").read_text(encoding="utf-8") == "# your own\n"
