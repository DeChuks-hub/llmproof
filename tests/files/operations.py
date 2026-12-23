"""What a project's code does with its files, each way Python has. test_files.py runs every function here twice, once for real
and once as llmproof runs code (_files.py), and compares what each gives back, or how it fails, word for word."""
import bz2
import codecs
import configparser
import csv
import dbm.dumb
import filecmp
import fileinput
import glob
import gzip
import json
import linecache
import logging.handlers
import lzma
import mmap
import multiprocessing
import os
import pickle
import shelve
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS = os.name == "nt"
BINARY = getattr(os, "O_BINARY", 0)
RECENT = 1_700_000_000


def _text(path) -> str:
    with open(path) as fh:
        return fh.read()


def _put(path, text: str) -> int:
    with open(path, "w") as fh:
        return fh.write(text)


def _tree(top: str = ".") -> list:
    """Everything in a folder: each folder, then each file and what it holds."""
    found: list = []
    for folder, folders, files in os.walk(top):
        folders[:] = sorted(name for name in folders if name != "__pycache__")
        found.append(folder.replace(os.sep, "/") + "/")
        for name in sorted(files):
            path = os.path.join(folder, name)
            with open(path, "rb") as fh:
                data = fh.read()
            found.append((path.replace(os.sep, "/"), data.decode("latin-1") if len(data) < 400 else len(data)))
    return found


# ---------------------------------------------------------------- reading

def read(): return _text("data.json")
def read_in_full(): return _text(os.path.join(HERE, "data.json"))
def read_a_path(): return Path("data.json").read_text()
def read_missing(): return _text("nope.json")
def read_missing_in_full(): return _text(os.path.join(HERE, "nope.json"))
def read_missing_folder(): return _text("nope/a.json")
def read_a_folder(): return _text("sub")
def path_missing(): return Path("nope.txt").read_text()
def stat_missing(): return os.stat("nope")
def size_missing(): return os.path.getsize("nope")
def list_missing(): return os.listdir("nope")
def list_a_file(): return os.listdir("data.json")
def scan_missing(): return list(os.scandir("nope"))
def open_low_missing(): return os.open("nope", os.O_RDONLY)
def compare(): return filecmp.cmp("data.json", "sub/a.txt"), filecmp.cmp("data.json", "data.json", shallow=False)
def lines(): return linecache.getline("sub/a.txt", 1), _text("sub/a.txt").splitlines()
def no_such_mode(): return open("data.json", "q")
def no_path_at_all(): return open(None)
def no_such_number(): return os.stat(10 ** 6)
def room_left(): return shutil.disk_usage(".").total > 0, shutil.disk_usage(HERE).total > 0


def read_bytes():
    with open(b"data.json", "rb") as fh:
        return fh.read()


def there():
    return [f(p) for p in ("data.json", "sub", "nope", ".", "", "sub/a.txt", "sub/") for f in (
        os.path.exists, os.path.isfile, os.path.isdir, os.path.lexists, os.path.islink)]


def there_as_paths():
    return [getattr(Path(p), f)() for p in ("data.json", "sub", "nope") for f in ("exists", "is_file", "is_dir", "is_symlink")]


def sizes():
    return os.path.getsize("data.json"), os.stat("data.json").st_size, Path("data.json").stat().st_size


def allowed():
    return [os.access(p, how) for p in ("data.json", "nope", "sub", "locked.txt") for how in (os.F_OK, os.R_OK, os.W_OK)]


def lists():
    return sorted(os.listdir()), sorted(os.listdir(".")), sorted(os.listdir("sub")), sorted(os.listdir(b"sub"))


def scans():
    with os.scandir("sub") as entries:
        return sorted((e.name, e.path, e.is_dir(), e.is_file(), e.is_symlink(), e.stat().st_size if e.is_file() else 0,
                       os.fspath(e)) for e in entries)


def globs():
    return (sorted(glob.glob("*.json")), sorted(glob.glob("**/*.txt", recursive=True)),
            sorted(map(str, Path(".").glob("**/*.txt"))), sorted(map(str, Path("sub").rglob("*"))),
            sorted(p.name for p in Path().iterdir()))


def globs_in_full():
    return sorted(glob.glob(os.path.join(HERE, "*.json"))), sorted(map(str, Path(HERE).rglob("*.txt")))


def walks():
    return [(top, sorted(d for d in folders if d != "__pycache__"), sorted(files))
            for top, folders, files in os.walk(HERE) if "__pycache__" not in top]


def the_same_file():
    return os.path.samefile("data.json", os.path.join(HERE, "data.json")), Path("data.json").samefile("sub/a.txt")


def with_codecs():
    with codecs.open("data.json", encoding="utf-8") as fh:
        return fh.read()


def mapped():
    with open("data.json", "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as found:
        return bytes(found)


def open_low():
    found = os.open("data.json", os.O_RDONLY)
    try:
        return os.read(found, 100), os.fstat(found).st_size
    finally:
        os.close(found)


def the_name_a_file_says():
    with open("data.json") as text, open(Path("data.json")) as path, open("new.txt", "wb") as new:
        return str(text.name), repr(path.name), new.name


def odd_names():
    return [os.path.exists(p) for p in ("a?b", "a*", "con", "x" * 300, "data.json ", "data.json.")]


def the_null_device():
    return _put(os.devnull, "x"), os.path.exists("a\0b")


# ---------------------------------------------------------------- where it is

def goes_nowhere(): return os.chdir("nope")
def goes_to_a_file(): return os.chdir("data.json")
def resolves_missing(): return Path("nope/x").resolve(strict=True)
def is_relative(): return os.path.relpath(os.path.join(HERE, "sub", "a.txt")), os.path.relpath("data.json", "sub")


def where():
    return (os.getcwd(), os.getcwdb(), str(Path.cwd()), os.path.abspath("a"), os.path.abspath(b"a"), os.path.realpath("a"),
            str(Path("a").absolute()), str(Path("a").resolve()), os.path.abspath("."), os.path.abspath(""))


def resolves():
    return (os.path.realpath("data.json"), str(Path("data.json").resolve(strict=True)),
            str(Path("sub/../data.json").resolve()))


def resolves_what_it_made():
    os.mkdir("made")
    _put("made/a.txt", "1")
    os.rename("sub", "other")
    return (os.path.realpath("made/a.txt"), str(Path("made").resolve(strict=True)), str(Path("other/a.txt").resolve(strict=True)),
            os.path.realpath("sub"), str(Path("made/../other").resolve()), os.path.realpath(b"made"))


def resolves_what_it_removed():
    os.remove("data.json")
    return Path("data.json").resolve(strict=True)


def goes_in_and_back():
    os.chdir("sub")
    found = (os.getcwd(), sorted(os.listdir()), _text("a.txt"), os.path.exists("data.json"), _text("../data.json"),
             str(Path.cwd()), str(Path("a.txt").resolve()))
    _put("made-here.txt", "1")
    os.chdir("..")
    return found, os.path.exists("sub/made-here.txt"), _text("sub/made-here.txt")


# ---------------------------------------------------------------- writing

def writes_new(): return _put("new.txt", "hello"), _text("new.txt"), _tree()
def writes_over(): return _put("data.json", "[]"), _text("data.json"), _tree()
def writes_in_full(): return _put(os.path.join(HERE, "sub", "a.txt"), "changed"), _text("sub/a.txt"), _tree()
def writes_as_paths(): return Path("new.txt").write_text("1"), Path("data.json").write_bytes(b"22"), _tree()
def updates_missing(): return open("nope.txt", "r+")
def writes_only_new_where_one_is(): return open("data.json", "x")
def writes_in_no_folder(): return open("nope/a.txt", "w")
def writes_in_a_file(): return open("data.json/a.txt", "w")
def writes_a_folder(): return open("sub", "w")
def writes_locked(): return open("locked.txt", "w")
def appends_to_locked(): return open("locked.txt", "a")
def writes_low_only_new_where_one_is(): return os.open("data.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
def writes_low_missing(): return os.open("nope", os.O_WRONLY)
def writes_an_odd_name(): return _put("a?b|", "")
def writes_a_long_name(): return _put("x" * 300, "")


def appends():
    with open("data.json", "a") as fh:
        fh.write("more")
    return _text("data.json"), _tree()


def appends_in_turn():
    for n in range(3):
        with open("log.txt", "a") as fh:
            fh.write(f"{n}\n")
    return _text("log.txt"), _tree()


def updates():
    with open("data.json", "r+") as fh:
        first = fh.read(3)
        fh.seek(0)
        fh.write("ZZ")
    return first, _text("data.json"), _tree()


def writes_then_reads():
    with open("data.json", "w+") as fh:
        fh.write("abc")
        fh.seek(0)
        return fh.read(), _tree()


def writes_only_new():
    with open("new.txt", "x") as fh:
        fh.write("1")
    return _tree()


def reads_while_it_writes():
    _put("data.json", "first")
    with open("data.json") as before:
        with open("data.json", "a") as fh:
            fh.write("second")
        return before.read(), _text("data.json")


def writes_low():
    new = os.open("new.bin", os.O_WRONLY | os.O_CREAT | BINARY, 0o600)
    os.write(new, b"abc")
    os.close(new)
    there_already = os.open("data.json", os.O_RDWR | BINARY)
    os.write(there_already, b"abc")
    os.close(there_already)
    return _tree()


def writes_low_from_nothing():
    os.close(os.open("data.json", os.O_WRONLY | os.O_TRUNC))
    return _tree()


def writes_through_a_descriptor():
    with os.fdopen(os.open("new.txt", os.O_WRONLY | os.O_CREAT), "w") as fh:
        fh.write("via fd")
    return _tree()


def writes_with_codecs():
    with codecs.open("new.txt", "w", "utf-16") as fh:
        fh.write("h\xe9")
    return _tree()


def writes_beside_then_replaces():
    made, name = tempfile.mkstemp(dir=".")
    with os.fdopen(made, "w") as fh:
        fh.write("new data")
    os.replace(name, "data.json")
    return _text("data.json"), _tree()


def writes_a_named_temporary_then_replaces():
    with tempfile.NamedTemporaryFile("w", dir=HERE, delete=False) as fh:
        fh.write("new data")
    os.replace(fh.name, os.path.join(HERE, "data.json"))
    return _text("data.json"), _tree()


def writes_with_an_opener():
    def opener(path, flags):
        return os.open(path, flags, 0o600)

    with open("new.txt", "w", opener=opener) as fh:
        fh.write("opened")
    with open("data.json", opener=opener) as fh:
        return fh.read(), _tree()


def writes_in_place():
    with fileinput.input("sub/a.txt", inplace=True) as found:
        for line in found:
            print(line.upper(), end="")
    return _tree()


def writes_mapped():
    with open("data.json", "r+b") as fh, mmap.mmap(fh.fileno(), 0) as found:
        found[0:1] = b"#"
    return _tree()


# ---------------------------------------------------------------- taking away

def removes(): return os.remove("data.json"), os.path.exists("data.json"), sorted(os.listdir()), _tree()
def removes_missing(): return os.remove("nope")
def removes_a_folder(): return os.remove("sub")
def removes_locked(): return os.remove("locked.txt")
def unlinks(): return Path("sub/a.txt").unlink(), Path("nope").unlink(missing_ok=True), _tree()
def unlinks_missing(): return Path("nope").unlink()
def removes_then_writes(): return os.remove("data.json"), _put("data.json", "back"), _tree()
def removes_a_full_folder(): return os.rmdir("sub")
def removes_a_file_as_a_folder(): return os.rmdir("data.json")
def removes_a_missing_folder(): return os.rmdir("nope")
def removes_a_tree(): return shutil.rmtree("sub"), os.path.exists("sub"), os.path.exists("sub/a.txt"), _tree()
def removes_a_tree_in_full(): return shutil.rmtree(os.path.join(HERE, "sub")), _tree()
def removes_a_missing_tree(): return shutil.rmtree("nope")
def removes_a_missing_tree_without_a_word(): return shutil.rmtree("nope", ignore_errors=True)


def removes_then_reads():
    os.remove("data.json")
    return _text("data.json")


def removes_an_empty_folder():
    os.remove("sub/a.txt")
    shutil.rmtree("sub/deep")
    return os.rmdir("sub"), os.path.exists("sub"), _tree()


def removes_a_tree_then_makes_it():
    shutil.rmtree("sub")
    os.makedirs("sub/new")
    _put("sub/new/f.txt", "1")
    return _tree()


def removes_folders():
    os.makedirs("p/q/r")
    return os.removedirs("p/q/r"), _tree()


def removes_from_the_bottom_up():
    for folder, folders, files in os.walk("sub", topdown=False):
        for name in files:
            os.unlink(os.path.join(folder, name))
        for name in folders:
            os.rmdir(os.path.join(folder, name))
    return _tree()


# ---------------------------------------------------------------- making, moving and copying

def makes_a_folder(): return os.mkdir("fresh"), os.path.isdir("fresh"), _put("fresh/a", "1"), _tree()
def makes_a_folder_where_one_is(): return os.mkdir("sub")
def makes_a_folder_where_a_file_is(): return os.mkdir("data.json")
def makes_a_folder_in_none(): return os.mkdir("nope/a")
def makes_folders_where_they_are(): return os.makedirs("sub")
def makes_as_paths(): return Path("a/b").mkdir(parents=True), Path("sub").mkdir(exist_ok=True), _tree()
def makes_as_a_path_in_none(): return Path("a/b").mkdir()
def renames(): return os.rename("data.json", "moved.json"), os.path.exists("data.json"), _text("moved.json"), _tree()
def renames_missing(): return os.rename("nope", "moved.json")
def renames_into_no_folder(): return os.rename("data.json", "nope/moved.json")
def renames_onto_a_file(): return os.rename("data.json", "sub/a.txt"), _tree()
def renames_to_itself(): return os.rename("data.json", "data.json"), _tree()
def renames_only_its_case(): return os.rename("data.json", "Data.json"), sorted(os.listdir()), _text("Data.json")
def renames_onto_an_empty_folder(): return os.mkdir("empty"), os.rename("sub", "empty")
def renames_with_folders(): return os.renames("data.json", "p/q/moved.json"), _tree()
def renames_as_a_path(): return str(Path("data.json").rename("moved.json")), _tree()
def replaces(): return os.replace("data.json", "sub/a.txt"), _tree()
def replaces_as_a_path(): return str(Path("data.json").replace("sub/a.txt")), _tree()
def replaces_locked(): return os.replace("data.json", "locked.txt")
def replaces_a_file_with_a_folder(): return os.replace("sub", "data.json")
def replaces_a_folder_with_a_file(): return os.replace("data.json", "sub")
def replaces_an_empty_folder(): return os.mkdir("empty"), os.replace("sub", "empty")
def replaces_a_full_folder(): return os.mkdir("full"), _put("full/x", ""), os.replace("sub", "full")
def moves(): return shutil.move("data.json", "sub"), _tree()
def moves_a_folder(): return shutil.move("sub", "other"), _tree()
def moves_into_a_folder(): return os.mkdir("box"), shutil.move("sub", "box"), _tree()
def copies_onto_itself(): return shutil.copyfile("data.json", "data.json")
def copies_missing(): return shutil.copy("nope", "a")
def copies_into_no_folder(): return shutil.copy2("data.json", "nope/a/b")
def copies_a_tree(): return shutil.copytree("sub", "sub2"), _tree()
def copies_a_tree_onto_itself(): return shutil.copytree("sub", "sub")
def copies_a_tree_onto_another(): return shutil.copytree("sub", ".", dirs_exist_ok=True), _tree()


def makes_folders():
    return (os.makedirs("a/b/c"), os.makedirs("a/b/c", exist_ok=True), os.makedirs("sub/deep/er", exist_ok=True), _tree())


def renames_a_folder():
    return (os.rename("sub", "other"), _text("other/a.txt"), os.path.exists("sub"), _text("other/deep/b.txt"), _tree())


def renames_a_folder_it_changed():
    _put("sub/a.txt", "changed")
    _put("sub/c.txt", "new")
    os.remove("sub/deep/b.txt")
    os.rename("sub", "other")
    return _tree()


def renames_locked():
    return os.rename("locked.txt", "unlocked.txt"), os.access("unlocked.txt", os.W_OK), _tree()


def copies():
    return (shutil.copy("data.json", "copy.json"), shutil.copy2("data.json", "sub"),
            shutil.copyfile("data.json", "sub/a.txt"), _tree())


def copies_its_time():
    shutil.copy2("data.json", "copy.json")
    return abs(os.path.getmtime("copy.json") - os.path.getmtime("data.json")) < 0.01


def copies_locked():
    return (shutil.copy("locked.txt", "copy.txt"), os.access("copy.txt", os.W_OK), shutil.copyfile("locked.txt", "c2.txt"),
            os.access("c2.txt", os.W_OK))


# ---------------------------------------------------------------- its size, its times, its mode

def truncates(): return os.truncate("data.json", 2), _tree()
def sets_the_time_of_missing(): return os.utime("nope", (1, 1))
def touches_only_new_where_one_is(): return Path("data.json").touch(exist_ok=False)


def sets_the_time():
    return os.utime("data.json", (1000, 2000)), os.path.getmtime("data.json"), os.stat("data.json").st_mtime, _tree()


def touches():
    return Path("new.txt").touch(), Path("data.json").touch(), Path("data.json").stat().st_mtime > RECENT, _tree()


def the_time_of_a_new_file():
    _put("new.txt", "")
    return os.path.getmtime("new.txt") > RECENT, os.path.getsize("new.txt")


def locks_then_unlocks():
    os.chmod("data.json", stat.S_IREAD)
    try:
        open("data.json", "w")
    except PermissionError as error:
        refused = error.errno, str(error.filename)
    os.chmod("data.json", stat.S_IREAD | stat.S_IWRITE)
    return refused, _put("data.json", "1"), _tree()


def modes():
    found = [oct(os.stat(name).st_mode) for name in ("locked.txt", "data.json")]
    _put("data.json", "")
    os.chmod("locked.txt", 0o666)
    with open("locked.txt", "a"):
        return found, [oct(os.stat(name).st_mode) for name in ("locked.txt", "data.json")]


# ---------------------------------------------------------------- links

def links(): return os.link("data.json", "linked.json"), _text("linked.json"), sorted(os.listdir())
def links_onto_a_file(): return os.link("data.json", "sub/a.txt")
def links_missing(): return os.link("nope", "linked.json")
def links_by_name_onto_a_file(): return os.symlink("data.json", "sub/a.txt")


def links_by_name():
    os.symlink("data.json", "soft.json")
    found = (_text("soft.json"), os.readlink("soft.json"), os.path.islink("soft.json"), os.path.islink("data.json"),
             Path("soft.json").is_symlink())
    _put("soft.json", "through")
    return (found, _text("data.json"), _text("soft.json"), sorted(os.listdir()), os.path.realpath("soft.json"),
            os.path.getsize("soft.json"))


def links_a_folder_by_name():
    os.symlink("sub", "soft", target_is_directory=True)
    _put("soft/new.txt", "through")
    with open("soft/a.txt", "a") as fh:
        fh.write("through")
    found = (_text("sub/new.txt"), _text("sub/a.txt"), sorted(os.listdir("soft")), os.path.isdir("soft"),
             os.path.islink("soft/a.txt"))
    os.rmdir("soft") if WINDOWS else os.unlink("soft")
    return found, sorted(os.listdir()), sorted(os.listdir("sub"))


def links_nowhere():
    os.symlink("nope", "soft")
    return os.path.exists("soft"), os.path.lexists("soft"), _put("soft", "x"), _text("nope")


def links_then_renames():
    os.symlink("data.json", "soft.json")
    os.rename("soft.json", "softer.json")
    return os.readlink("softer.json"), _text("softer.json"), os.path.lexists("soft.json")


def resolves_a_link_it_made():
    os.mkdir("made")
    os.symlink("made", "soft", target_is_directory=True)
    _put("soft/a.txt", "1")
    return os.path.realpath("soft/a.txt"), str(Path("soft").resolve(strict=True)), sorted(os.listdir("made"))


# ---------------------------------------------------------------- by a number: a folder's, where the system has one

def in_an_open_folder():
    if os.open not in os.supports_dir_fd:
        return None
    folder = os.open("sub", os.O_RDONLY)
    try:
        os.unlink("a.txt", dir_fd=folder)
        os.mkdir("new", dir_fd=folder)
        os.close(os.open("new/b.txt", os.O_WRONLY | os.O_CREAT, dir_fd=folder))
        os.rename("new/b.txt", "c.txt", src_dir_fd=folder, dst_dir_fd=folder)
        return (sorted(os.listdir(folder)), sorted(entry.name for entry in os.scandir(folder)),
                os.stat("deep/b.txt", dir_fd=folder).st_size, os.access("c.txt", os.W_OK, dir_fd=folder), _tree())
    finally:
        os.close(folder)


def goes_to_an_open_folder():
    if os.chdir not in os.supports_fd:
        return None
    folder = os.open("sub", os.O_RDONLY)
    try:
        os.chdir(folder)
        return os.getcwd(), sorted(os.listdir())
    finally:
        os.close(folder)


def walks_open_folders():
    if not hasattr(os, "fwalk"):
        return None
    return [(top, sorted(folders), sorted(files)) for top, folders, files, _ in os.fwalk("sub")]


# ---------------------------------------------------------------- names in bytes

def in_bytes():
    os.mkdir(b"bytes")
    with open(b"bytes/a", "wb") as fh:
        fh.write(b"1")
    return (sorted(os.listdir(b".")), os.listdir("bytes"), [e.path for e in os.scandir(b"bytes")],
            os.rename(b"bytes/a", b"bytes/b"), os.listdir(b"bytes"))


# ---------------------------------------------------------------- through Python's other modules

def _rows(name: str, **options) -> list:
    db = sqlite3.connect(name, **options)
    try:
        return db.execute("select text from notes order by text").fetchall()
    finally:
        db.close()


def a_database():
    with sqlite3.connect("app.db") as db:
        db.execute("insert into notes values ('second')")
    db.close()
    return _rows(os.path.join(HERE, "app.db"))


def a_new_database():
    db = sqlite3.connect("new.db")
    db.execute("create table notes (text)")
    db.execute("insert into notes values ('1')")
    db.commit()
    db.close()
    return _rows("new.db"), os.path.exists("new.db")


def a_database_to_read_only():
    db = sqlite3.connect("file:app.db?mode=ro", uri=True)
    try:
        db.execute("insert into notes values ('x')")
    except sqlite3.OperationalError as error:
        return _rows("file:app.db?mode=ro", uri=True), str(error)
    finally:
        db.close()


def a_database_by_its_address(): return _rows(Path(HERE, "app.db").as_uri(), uri=True)
def a_database_in_no_folder(): return sqlite3.connect("nope/new.db")


def a_database_in_memory():
    db = sqlite3.connect(":memory:")
    db.execute("create table t (a)")
    return db.execute("select * from t").fetchall()


def a_database_with_its_log():
    db = sqlite3.connect("app.db")
    mode = db.execute("pragma journal_mode=wal").fetchall()
    db.execute("insert into notes values ('w')")
    db.commit()
    rows = _rows("app.db")
    db.close()
    return mode, rows


def as_json():
    with open("data.json") as fh:
        found = json.load(fh)
    found["n"] = 2
    with open("data.json", "w") as fh:
        json.dump(found, fh)
    return json.loads(_text("data.json")), _tree()


def as_csv():
    with open("t.csv", "w", newline="") as fh:
        csv.writer(fh).writerows([[1, 2], [3, 4]])
    with open("t.csv", newline="") as fh:
        return list(csv.reader(fh))


def as_settings():
    settings = configparser.ConfigParser()
    found = settings.read(["nope.ini", "settings.ini"])
    settings["a"]["b"] = "9"
    with open("settings.ini", "w") as fh:
        settings.write(fh)
    return found, _tree()


def zipped():
    with zipfile.ZipFile("a.zip", "w") as archive:
        archive.write("data.json")
        archive.writestr("b.txt", "b")
    with zipfile.ZipFile("a.zip", "a") as archive:
        archive.writestr("c.txt", "c")
    with zipfile.ZipFile("a.zip") as archive:
        archive.extractall("out")
        return archive.namelist(), sorted(os.listdir("out")), zipfile.is_zipfile("a.zip")


def tarred():
    with tarfile.open("a.tar.gz", "w:gz") as archive:
        archive.add("sub")
    with tarfile.open("a.tar.gz") as archive:
        names = archive.getnames()
        archive.extractall("out", **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    return sorted(names), _tree("out")


def packed():
    made = shutil.make_archive("pack", "zip", "sub")
    shutil.unpack_archive(made, "unpacked")
    return made, _tree("unpacked")


def squeezed():
    found = []
    for module, end in ((gzip, "gz"), (bz2, "bz2"), (lzma, "xz")):
        with module.open(f"s.{end}", "wt") as fh:
            fh.write("squeezed")
        with module.open(f"s.{end}", "rt") as fh:
            found.append(fh.read())
    return found, sorted(os.listdir())


def shelved():
    with shelve.open("shelf") as shelf:
        shelf["a"] = [1, 2]
    with shelve.open("shelf") as shelf:
        return dict(shelf)


def keyed():
    with dbm.dumb.open("dumb", "c") as found:
        found["a"] = "1"
    with dbm.dumb.open("dumb") as found:
        return found["a"], sorted(os.listdir())


def pickled():
    with open("p.pkl", "wb") as fh:
        pickle.dump([1], fh)
    with open("p.pkl", "rb") as fh:
        return pickle.load(fh)


def logged():
    handler = logging.FileHandler("app.log")
    logger = logging.getLogger("operations")
    logger.addHandler(handler)
    logger.warning("something")
    logger.removeHandler(handler)
    handler.close()
    return handler.baseFilename, _text("app.log")


def logged_in_turn():
    handler = logging.handlers.RotatingFileHandler("rot.log", maxBytes=10, backupCount=2)
    for n in range(4):
        handler.emit(logging.LogRecord("a", 20, "f", 1, f"line {n}", (), None))
    handler.close()
    return sorted(os.listdir()), _text("rot.log"), _text("rot.log.1")


def in_a_temporary_folder():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "a.txt")
        _put(path, "1")
        shutil.copy(path, "from-temp.txt")
        shutil.move(path, "moved-from-temp.txt")
        shutil.copy("data.json", folder)
        shutil.move("sub/a.txt", os.path.join(folder, "a.txt"))
        found = sorted(os.listdir(folder)), _tree()
    return found, os.path.exists(folder)


def in_a_temporary_folder_of_its_own():
    with tempfile.TemporaryDirectory(dir=".") as folder:
        _put(os.path.join(folder, "a.txt"), "1")
        found = len(os.listdir(folder))
    return found, os.path.exists(folder), _tree()


def in_a_named_temporary_file():
    with tempfile.NamedTemporaryFile("w+", dir=".", suffix=".tmp") as fh:
        fh.write("x")
        fh.flush()
        found = os.path.exists(fh.name)
    return found, os.path.exists(fh.name), sorted(os.listdir())


# ---------------------------------------------------------------- in other processes

def _child(path):
    with open(path, "a") as fh:
        fh.write("child")
    return _text(path), os.getcwd(), sorted(os.listdir("sub"))


def in_a_pool():
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(_child, "data.json").result(60)


def in_a_process():
    child = multiprocessing.get_context("spawn").Process(target=_put, args=("from-child.txt", "1"))
    child.start()
    child.join(60)
    return child.exitcode


# ---------------------------------------------------------------- Python's own functions, held by the code

class _Store:
    """Holds functions of Python's own, which stay functions."""

    _open, _remove, _list = open, os.remove, os.listdir

    def use(self):
        with self._open("data.json") as fh:
            found = fh.read(), sorted(self._list("sub"))
        self._remove("data.json")
        return found, os.path.exists("data.json")


def held(): return _Store().use()


def named():
    return (open.__name__, os.remove.__name__, repr(os.listdir), pickle.loads(pickle.dumps(open)) is open,
            pickle.loads(pickle.dumps(os.remove)) is os.remove)


NAMES = [name for name, value in list(globals().items())
         if getattr(value, "__module__", "") == __name__ and not name.startswith("_") and sys.version_info >= (3, 9)]
