"""Runs a project's operations one by one, for real in a copy of it or through the view llmproof gives the code it runs, and
writes how each ended: run.py real|view JOB_FILE. test_files.py starts it."""
import importlib
import json
import os
import re
import shutil
import stat
import sys

sys.dont_write_bytecode = True
TEMPORARY = re.compile(r"tmp\w{8}")


def plain(value, root: str):
    """A value as JSON holds it, with the folder the code ran in and the names tempfile makes up left out."""
    if isinstance(value, bytes):
        return "b:" + plain(value.decode("latin-1"), root)
    if isinstance(value, (list, tuple)):
        return [plain(v, root) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v, root) for k, v in value.items()}
    if isinstance(value, str):
        for form in (root, root.replace("\\", "/"), root.replace("\\", "\\\\"), os.path.normcase(root)):
            value = value.replace(form, "<root>")
        return TEMPORARY.sub("<tmp>", value)
    return value if isinstance(value, (int, float, bool, type(None))) else repr(value)


def ended(function, root: str) -> dict:
    try:
        return {"value": plain(function(), root)}
    except Exception as error:
        return {"raises": type(error).__name__, "says": plain(str(error), root),
                **{name: plain(getattr(error, name, None), root) for name in ("errno", "winerror", "filename", "filename2")}}


def left(root: str, project: str) -> dict:
    """What an operation left for real: {name: its bytes in hex, "gone", "folder" for an empty one it made, or "-> name" for a link}, by
    what differs from the project it began with. As llmproof names them (View.contents): a folder that is gone once, one that is new by
    its files."""
    found = {}

    def compare(rel: str) -> None:
        now, was = os.path.join(root, rel), os.path.join(project, rel)
        if os.path.islink(now):
            leads = os.path.join(os.path.dirname(now), os.readlink(now))
            found[rel] = "-> " + os.path.relpath(leads, root).replace(os.sep, "/")
        elif not os.path.exists(now):
            found[rel] = "gone"
        elif os.path.isdir(now):
            inner = set(os.listdir(now)) | (set(os.listdir(was)) if os.path.isdir(was) else set())
            for one in sorted(inner - {"__pycache__"}):
                compare(f"{rel}/{one}" if rel else one)
            if not inner and not os.path.isdir(was):
                found[rel] = "folder"
        else:
            data = held(now)
            if not os.path.isfile(was) or held(was) != data:
                found[rel] = data

    def held(path: str) -> str:
        with open(path, "rb") as file:
            return file.read().hex()

    compare("")
    return found


def for_real(job: dict) -> dict:
    """In a copy of the project, put back as it was before each operation."""
    root, found = os.path.join(job["work"], "copy"), {}
    shutil.copytree(job["project"], root)
    os.chdir(root)
    sys.path.insert(0, root)
    operations = importlib.import_module(job["operations"])
    for name in operations.NAMES:
        os.chdir(job["work"])
        for folder, _, files in os.walk(root):
            for file in files:
                if os.path.exists(os.path.join(folder, file)):  # not a link that leads nowhere
                    os.chmod(os.path.join(folder, file), stat.S_IREAD | stat.S_IWRITE)
        for entry in list(os.scandir(root)):
            if entry.name not in (f"{job['operations']}.py", "__pycache__"):
                shutil.rmtree(entry.path) if entry.is_dir(follow_symlinks=False) else os.remove(entry.path)
        shutil.copytree(job["project"], root, dirs_exist_ok=True)
        os.chdir(root)
        found[name] = {**ended(getattr(operations, name), root), "left": left(root, job["project"])}
    return found


def through_the_view(job: dict) -> dict:
    """In the project itself, as the harness runs a call (_harness.main)."""
    import llmproof_files

    root, found, asked = job["project"], {}, []
    view = llmproof_files.install({"root": root, "folders": [root], "workspace": job["work"], **job["old"]},
                                  lambda kind, name, missed=False: asked.append([kind, name, missed]))
    view.loading = True
    sys.path.insert(0, root)
    operations = importlib.import_module(job["operations"])
    view.settle()
    for name in operations.NAMES:
        view.again()
        asked.clear()
        for rel in job["old"].get("without", {}).get(name, ()):
            view.take(rel)
        found[name] = {**ended(getattr(operations, name), root), "changed": view.changed(), "holds": view.contents(), "stood": view.stood,
                       "asked": [list(a) for a in asked], "needs": list(view.needed), "sought": view.sought}
    return found


if __name__ == "__main__":
    with open(sys.argv[2], encoding="utf-8") as fh:
        job = json.load(fh)
    write = open
    found = (for_real if sys.argv[1] == "real" else through_the_view)(job)
    with write(os.path.join(job["work"], "ended.json"), "w", encoding="utf-8") as fh:
        json.dump(found, fh)
elif __name__ == "__mp_main__" and os.path.exists("llmproof-home.json"):
    import llmproof_harness

    llmproof_harness.take_part()
