"""What code of the old commit finds in its project, by every way in. test_files.py runs every function here twice, in a real
checkout of that commit and as llmproof runs the old version (_files.py), and compares what each gives back, or how it fails."""
import glob
import importlib
import importlib.resources
import importlib.util
import inspect
import os
import pkgutil
import shutil
import traceback
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
_ordered = list if os.name == "nt" else sorted  # Windows lists a folder by name, the others in an order of their own


def _text(path) -> str:
    with open(path) as fh:
        return fh.read()


def _put(path, text: str, mode: str = "w") -> int:
    with open(path, mode) as fh:
        return fh.write(text)


def _tree(top: str = ".") -> list:
    """Every folder with what it holds, less the modules."""
    found = []
    for folder, folders, files in os.walk(top):
        folders[:] = _ordered(name for name in folders if name != "__pycache__")
        found.append((folder.replace(os.sep, "/"), list(folders),
                      [(name, _text(os.path.join(folder, name))) for name in _ordered(files) if not name.endswith(".py")]))
    return found


def _missing(name: str):
    try:
        importlib.import_module(name)
        return "there"
    except ImportError as error:
        return type(error).__name__, str(error), error.name


# ---------------------------------------------------------------- the modules it imports

def a_changed_module():
    import pkg.a
    return pkg.a.VERSION, pkg.a.__file__, pkg.a.__spec__.origin, pkg.a.where()


def an_unchanged_module():
    import pkg.same
    return pkg.same.VERSION, pkg.same.__file__


def a_removed_module():
    import pkg.gone
    return pkg.gone.WHAT, pkg.gone.__file__


def a_removed_package():
    from pkg.sub_gone import y
    return y.WHAT, y.__file__


def a_module_that_became_a_package():
    import util
    return util.WHAT, util.__file__, hasattr(util, "__path__")


def a_package_that_became_a_module():
    import conf
    return conf.WHAT, conf.__file__, conf.__path__


def a_new_name():
    try:
        from pkg.a import only_new
        return only_new
    except ImportError as error:
        return str(error)


def modules():
    import pkg
    return [(found.name, found.ispkg) for found in pkgutil.iter_modules(pkg.__path__)]


def resources():
    found = []
    for name in ("res.txt", "gone.txt", "added.txt"):
        try:
            found.append(importlib.resources.files("pkg").joinpath(name).read_text())
        except FileNotFoundError as error:
            found.append(str(error))
    return found


def its_source():
    import pkg.a
    return inspect.getsource(pkg.a), inspect.getsourcelines(pkg.a.where)


def its_traceback():
    import pkg.a
    try:
        pkg.a.breaks()
    except ZeroDivisionError:
        return traceback.format_exc()


def a_new_module(): return _missing("pkg.fresh")
def a_new_package(): return _missing("pkg.sub_new"), _missing("pkg.sub_new.x")


def specs():
    return [importlib.util.find_spec(name) is not None for name in ("pkg.a", "pkg.gone", "pkg.fresh", "util", "newtop", "oldtop")]


# ---------------------------------------------------------------- the files it reads

def everything(): return _tree()
def data_by_path(): return [path.read_text() for path in sorted(Path(HERE, "data").iterdir())]
def sizes(): return [os.path.getsize(path) for path in ("data/changed.json", "data/gone.json", "data/same.json")]
def what_git_does_not_keep(): return _text("notes/today.txt"), os.path.exists("local.txt")


def data():
    return [_text(path) if os.path.exists(path) else None
            for path in ("data/changed.json", "data/gone.json", "data/added.json", "data/same.json")]


def listings():
    return (*[_ordered(os.listdir(folder)) for folder in (".", "data", "templates")],
            sorted(glob.glob("**/*.txt", recursive=True)),
            _ordered(entry.name for entry in os.scandir("pkg") if entry.name != "__pycache__"))


def folders():
    return [(os.path.isdir(path), os.path.exists(path))
            for path in ("old_folder", "old_folder/deep", "new_folder", "new_folder/in", "util", "conf", "templates/new")]


def its_module_as_a_file():
    with open("pkg/a.py") as fh:
        return "VERSION = 1" in fh.read()


# ---------------------------------------------------------------- the files it changes

def writes_a_changed_file(): return _put("data/changed.json", "+", "a"), _text("data/changed.json"), _tree("data")
def writes_a_removed_file(): return _put("data/gone.json", "+", "a"), _text("data/gone.json"), _tree("data")
def writes_an_added_file(): return _put("data/added.json", "mine"), _text("data/added.json"), _tree("data")
def writes_an_added_file_as_new(): return _put("data/added.json", "mine", "x"), _tree("data")
def writes_in_an_added_folder(): return _put("new_folder/a.txt", "mine")
def writes_in_a_removed_folder(): return _put("old_folder/deep/b.txt", "mine"), _tree("old_folder")
def removes_a_removed_file(): return os.remove("data/gone.json"), _tree("data")
def removes_an_added_file(): return os.remove("data/added.json")
def removes_a_removed_folder(): return shutil.rmtree("old_folder"), os.path.exists("old_folder"), _ordered(os.listdir("."))
def renames_a_removed_folder(): return os.rename("old_folder", "renamed"), _tree("renamed"), _ordered(os.listdir("."))
def copies_a_changed_folder(): return shutil.copytree("data", "copied"), _tree("copied")


def makes_an_added_folder():
    return os.makedirs("new_folder/in"), _put("new_folder/in/a.txt", "mine"), _tree("new_folder")


NAMES = [name for name, value in list(globals().items())
         if inspect.isfunction(value) and value.__module__ == __name__ and not name.startswith("_")]
