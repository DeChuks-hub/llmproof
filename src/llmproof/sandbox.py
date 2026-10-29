"""Runs code in a separate process: time limit, no network, a throwaway folder, and no .pyc files.

This keeps accidents (a hang, a stray network call, a file written to the
current folder) away from your project. It is not a security boundary: llmproof
runs your code the way your test suite does, so only check code you would test.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import redact

_HERE = Path(__file__).resolve().parent


@dataclass
class Run:
    code: int | None  # exit code; None when the process was stopped for running too long
    output: str
    seconds: float

    @property
    def timed_out(self) -> bool:
        return self.code is None


def run(cmd: list[str], cwd: Path, env: dict, timeout: float) -> Run:
    """Run ``cmd`` and capture its output; stop it and everything it started after ``timeout`` seconds."""
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
    try:
        out, _ = proc.communicate(timeout=timeout)
        code: int | None = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, _ = proc.communicate()
        code = None
    text = out.decode("utf-8", "replace") if out else ""
    return Run(code, text[-20000:], time.monotonic() - started)


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def find_python(root: Path, explicit: str | None = None) -> str:
    """The interpreter that runs the project's tests: --python, the active virtualenv, ./.venv, or this one."""
    if explicit:
        return explicit
    candidates = [os.environ.get("VIRTUAL_ENV")] + [str(root / name) for name in (".venv", "venv", "env")]
    for venv in candidates:
        if not venv:
            continue
        exe = Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if exe.is_file():
            return str(exe)
    return sys.executable


# Environment variables that look like credentials. The code under test never sees them:
# a planted bug or a stray test must not be able to read a token and send it anywhere.
_SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|_KEY$|_DSN$"
    r"|DATABASE_URL$|^AWS_|^AZURE_|^GCP_|^GOOGLE_APPLICATION_CREDENTIALS$|^GITHUB_|^GH_|^NPM_|^PYPI_|^TWINE_"
    r"|^SSH_AUTH_SOCK$", re.IGNORECASE)
_HARMLESS = {"GITHUB_ACTIONS"}  # just says "this is CI"; some tools change their output for it


def scrub(environ: dict, keep=()) -> tuple[dict, list[str]]:
    """A copy of ``environ`` without secret-looking variables, and the names that were removed. A
    variable counts by its name (API_TOKEN) or by its value (a URL holding a password, a token in a
    known format), whatever it is called."""
    kept = {name.upper() for name in keep} | _HARMLESS
    env, hidden = {}, []
    for name, value in environ.items():
        if name.upper() not in kept and (_SECRET_NAME.search(name) or redact.looks_secret(value)):
            hidden.append(name)
        else:
            env[name] = value
    return env, sorted(hidden)


def own_folder(root: Path, out: str) -> Path:
    """llmproof's folder in a project (.llmproof), made on first use with a .gitignore that keeps all
    of it out of commits. A folder that is a symbolic link is refused: a cloned repository could
    point it anywhere, and llmproof would write its files there."""
    folder = root / out
    for path in (folder, folder / "findings", folder / "cache"):
        if path.is_symlink():
            raise OSError(f"{path} is a symbolic link; llmproof writes only to a real folder inside your project")
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# Written by llmproof: nothing in this folder belongs in a commit.\n*\n", encoding="utf-8")
    return folder


class Workspace:
    """A temporary folder for one check: the harness, the old code, job files, and scratch folders."""

    def __init__(self, keep: bool = False, keep_env=()):
        self.dir = Path(tempfile.mkdtemp(prefix="llmproof-"))
        self.keep = keep
        self._environ, self.hidden = scrub(dict(os.environ), keep_env)
        self.bin = self.dir / "bin"
        self.base = self.dir / "base"
        self.bin.mkdir()
        shutil.copyfile(_HERE / "_harness.py", self.bin / "llmproof_harness.py")
        shutil.copyfile(_HERE / "_plugin.py", self.bin / "llmproof_plugin.py")
        shutil.copyfile(_HERE / "_jsharness.mjs", self.bin / "llmproof_harness.mjs")
        self.links: list[Path] = []  # links into your project, removed before the folder is
        (self.dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        self._ids = itertools.count(1)

    @property
    def harness(self) -> Path:
        return self.bin / "llmproof_harness.py"

    @property
    def js_harness(self) -> Path:
        return self.bin / "llmproof_harness.mjs"

    def link_packages(self, root: Path, tree: Path) -> None:
        """Point ``tree``'s node_modules folders at the project's, so the old version of the code
        imports the same packages. Links, not copies: nothing is written into your project."""
        for found in sorted(root.glob("node_modules")) + sorted(root.glob("*/node_modules")) + \
                sorted(root.glob("*/*/node_modules")):
            rel = found.relative_to(root)
            link = tree / rel
            if "node_modules" in rel.parts[:-1] or link.exists() or not found.is_dir():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                if os.name == "nt":
                    import _winapi  # a directory junction: needs no special permission on Windows
                    _winapi.CreateJunction(str(found), str(link))
                else:
                    os.symlink(found, link, target_is_directory=True)
            except (OSError, ImportError, AttributeError):
                continue
            self.links.append(link)

    def scratch(self) -> Path:
        """A new, empty folder for one process to run in. Code that writes files where it runs
        (a session file, a cache) must not change what the next run, or the other version, sees."""
        path = self.dir / f"run-{next(self._ids)}"
        path.mkdir()
        return path

    def file(self, stem: str, data=None) -> Path:
        """A fresh file path in the workspace, optionally holding ``data`` as JSON."""
        path = self.dir / f"{stem}-{next(self._ids)}.json"
        if data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def env(self, extra: dict | None = None) -> dict:
        # llmproof's own controls are set for each process it starts, never inherited: run inside a test
        # suite llmproof is checking (its own), an outer run's LLMPROOF_SELECT would deselect every test.
        env = {k: v for k, v in self._environ.items() if not k.upper().startswith("LLMPROOF_")}
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(self.bin), env.get("PYTHONPATH")) if p)
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8",
                    "PYTHONUTF8": "1", "LLMPROOF_NO_NETWORK": "1"})
        env.pop("PYTEST_ADDOPTS", None)  # the user's extra options could reorder or parallelise runs
        env.update(extra or {})
        return env

    def cleanup(self) -> None:
        for link in self.links:  # first, so removing the folder can never reach into your node_modules
            try:
                if os.path.islink(link):
                    os.unlink(link)
                else:
                    os.rmdir(link)  # a junction is removed like an empty folder, its target untouched
            except OSError:
                pass
        self.links = []
        if not self.keep:
            shutil.rmtree(self.dir, ignore_errors=True)


def default_memory_mb() -> int:
    """Half this machine's memory, at least 2 GB: the cap for a process that calls your code."""
    from ._harness import _physical_memory
    return max(2048, _physical_memory() // 2 // 2**20)
