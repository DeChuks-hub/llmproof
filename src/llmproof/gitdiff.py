"""Reads what changed: the git diff against a base commit, and the base version of the code."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import _files


class GitError(RuntimeError):
    """A git command failed; the message says which and why."""


def git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=str(root), capture_output=True,
                              stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")  # text, as encoding= says
    except FileNotFoundError:
        raise GitError("git is not installed or not on PATH") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise GitError(f"git {args[0]} failed: {detail[-1] if detail else 'no output'}")
    return proc.stdout


def repo_root(path: Path) -> Path:
    if not path.is_dir():  # git can't start there: Windows says "The directory name is invalid", Linux "no such file"
        raise GitError(f"{path} is not a folder" if path.exists() else f"there is no folder {path}")
    try:
        return Path(git(path, "rev-parse", "--show-toplevel").strip())
    except GitError:
        raise GitError(f"{path} is not inside a git repository") from None


def _commit(root: Path, ref: str) -> str:
    return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


# Folders that hold installed packages, not the project's code: if a project forgot to
# gitignore its virtualenv, thousands of site-packages files must not count as "new".
# node_modules is left out at any depth, below.
_TOP_LEVEL_EXCLUDES = (".venv", "venv", "env", ".tox", ".nox", "__pypackages__")


SOURCE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".go")
# JavaScript and TypeScript that Node runs only after the project's build step, which llmproof can't run yet, and
# what each is written in. They count as changes all the same: the check compares the change that was made, and
# names these files as not checked.
UNRUNNABLE = {".tsx": "JSX", ".jsx": "JSX", ".vue": "Vue", ".svelte": "Svelte"}


def _python_files(exclude=()) -> list[str]:
    """Pathspecs for the project's source files (Python, JavaScript, TypeScript, Go, and those in UNRUNNABLE),
    leaving out virtualenvs, installed packages, vendored code, build output and ``exclude`` folders."""
    return [*[f"*{suffix}" for suffix in (*SOURCE_SUFFIXES, *UNRUNNABLE)], *not_yours(exclude),
            ":(exclude,glob)**/*.min.js", ":(exclude,glob)**/*.d.ts"]


def not_yours(exclude=()) -> list[str]:
    """Pathspecs that leave out virtualenvs, installed packages, vendored code and ``exclude`` folders."""
    folders = [f.strip("/\\") for f in (*_TOP_LEVEL_EXCLUDES, *exclude) if f.strip("/\\")]
    return [*[f":(exclude,glob){f}/**" for f in folders], ":(exclude,glob)**/site-packages/**",
            ":(exclude,glob)**/node_modules/**", ":(exclude,glob)**/vendor/**"]


@dataclass
class Base:
    ref: str
    sha: str
    label: str  # plain words for the report


def resolve_base(root: Path, requested: str | None = None, exclude=(), matters: Callable[[str], bool] | None = None) -> Base:
    """What to compare against.

    --base wins. Otherwise uncommitted changes to source files, or to another file your code
    uses (``matters``, asked with the commit HEAD names), are compared with HEAD (the coding-agent
    case). A clean branch is compared with where it left main, and a clean main with its previous
    commit.
    """
    if requested:
        if requested.startswith("-"):  # would reach git as an option, not a revision
            raise GitError(f"'{requested}' is not a commit, branch or tag")
        try:
            sha = _commit(root, requested)
        except GitError:
            raise GitError(f"cannot find the base '{requested}' in this repository") from None
        return Base(requested, sha, f"{requested} ({sha[:7]})")
    try:
        head = _commit(root, "HEAD")
    except GitError:
        raise GitError("this repository has no commits yet; commit once so llmproof has a base to compare with") from None
    if git(root, "status", "--porcelain", "--untracked-files=normal", "--", *_python_files(exclude)).strip() \
            or matters is not None and matters(head):
        return Base("HEAD", head, f"HEAD ({head[:7]})")
    for candidate in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        try:
            other = _commit(root, candidate)
            fork = git(root, "merge-base", other, "HEAD").strip()
        except GitError:
            continue
        if fork and fork != head:
            return Base(candidate, fork, f"where this branch left {candidate} ({fork[:7]})")
    try:
        parent = _commit(root, "HEAD~1")
    except GitError:
        if touched_files(root, head, exclude):  # to files your code doesn't use: nothing to check, and no reason to stop
            return Base("HEAD", head, f"HEAD ({head[:7]})")
        raise GitError("nothing to compare: no uncommitted changes and HEAD has no parent commit") from None
    return Base("HEAD~1", parent, f"the previous commit ({parent[:7]})")


@dataclass
class ChangedFile:
    path: str  # repo-relative, posix, current version
    old_path: str | None  # repo-relative path at the base; None for a new file
    lines: set[int] = field(default_factory=set)  # added or changed lines, current numbering
    deletions: set[int] = field(default_factory=set)  # lines right after which old lines were removed

    @property
    def altered(self) -> bool:
        return bool(self.lines or self.deletions)

    def edits(self, start: int, end: int) -> bool:
        """Whether the change is within these lines, whose last closes what the first opens: lines gone after it are outside."""
        return any(start <= n <= end for n in self.lines) or any(start <= n < end for n in self.deletions)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _diff_path(text: str, prefix: str) -> str | None:
    text = text.rstrip("\t")
    if text == "/dev/null":
        return None
    if len(text) > 1 and text.startswith('"') and text.endswith('"'):
        # With core.quotePath=false git only quotes names holding quotes, backslashes or control characters.
        text = re.sub(r'\\(["\\tn])', lambda m: {"t": "\t", "n": "\n"}.get(m.group(1), m.group(1)), text[1:-1])
    return text[len(prefix):] if text.startswith(prefix) else text


def parse_diff(text: str) -> list[ChangedFile]:
    """Changed line numbers per file from ``git diff --unified=0`` output."""
    files: list[ChangedFile] = []
    current: ChangedFile | None = None
    old: str | None = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            current, old = None, None
        elif line.startswith("--- "):
            old = _diff_path(line[4:], "a/")
        elif line.startswith("+++ "):
            new = _diff_path(line[4:], "b/")
            current = ChangedFile(new, old) if new else None
            if current:
                files.append(current)
        elif line.startswith("@@") and current is not None:
            match = _HUNK.match(line)
            if not match:
                continue
            start, count = int(match.group(1)), int(match.group(2) or 1)
            if count == 0:
                current.deletions.add(start)
            else:
                current.lines.update(range(start, start + count))
    return files


def changed_files(root: Path, base_sha: str, exclude=()) -> list[ChangedFile]:
    """Source files that differ between ``base_sha`` and the working tree, including new untracked files."""
    specs = _python_files(exclude)
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "--unified=0", "-M", base_sha, "--", *specs)
    files = parse_diff(diff)
    for rel in git(root, "ls-files", "--others", "--exclude-standard", "--", *specs).splitlines():
        try:  # each line is a name, spaces and all (core.quotePath=false): " spaced.py" is a file of its own
            count = len((root / rel).read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeDecodeError):
            continue
        files.append(ChangedFile(rel, None, set(range(1, count + 1))))
    return files


def removed_files(root: Path, base_sha: str, exclude=()) -> list[str]:
    """Source files ``base_sha`` has and the working tree doesn't: deleted, or renamed, which takes the old name away."""
    names = git(root, "diff", "--no-ext-diff", "--no-renames", "--diff-filter=D", "--name-only", "-z", base_sha, "--",
                *_python_files(exclude))
    return [rel for rel in names.split("\0") if rel and not (root / rel).exists()]


def touched_files(root: Path, base_sha: str, exclude=()) -> set[str]:
    """Every file that differs between ``base_sha`` and the working tree, whatever it holds: changed, new or deleted."""
    specs = [".", *not_yours(exclude)]
    names = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base_sha, "--", *specs) + \
        git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *specs)
    return {rel for rel in names.split("\0") if rel}


def tracked(root: Path, path: str) -> bool:
    """Whether git tracks any file at or below ``path``."""
    try:
        return bool(git(root, "ls-files", "-z", "--", path).strip("\0"))
    except GitError:
        return False


def kept_secrets(root: Path) -> list[str]:
    """The files git keeps whose names say that they hold secrets: part of your project, whatever they are called."""
    try:
        listed = git(root, "ls-files", "-z").split("\0")
    except GitError:
        return []
    return [rel for rel in listed if rel and _files.private(rel)]


def holds_python(root: Path, folder: str) -> bool:
    """Whether git keeps a Python file anywhere in this folder."""
    try:
        return bool(git(root, "ls-files", "--", f"{folder}/*.py").strip())
    except GitError:
        return True


def ignored(root: Path, paths: list[str]) -> bool:
    """Whether git ignores any of these paths, whether it is there or not: what a tool makes usually is."""
    try:
        return bool(git(root, "check-ignore", "--", *paths).strip())
    except GitError:  # its answer when none of them is
        return False


def show(root: Path, sha: str, path: str) -> str:
    """The text of ``path`` at commit ``sha``."""
    return git(root, "show", f"{sha}:{path}")


WINDOWS_DEVICES = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                   | {f"{port}{n}" for port in ("COM", "LPT") for n in list("123456789") + ["¹", "²", "³"]})


def safe_parts(parts: tuple, windows: bool = os.name == "nt") -> bool:
    """Whether a path from a git tree stays inside the folder it is written to. Git allows names
    Windows reads differently: on Windows, a\\..\\..\\x.py climbs out, C: or file.py:stream names
    a drive or a hidden stream, and nul.py or CON is a device, not a file, so none of those is ever
    written there."""
    for part in parts:
        if part in ("", ".", "..") or part.lower() == ".git" or "\0" in part or "/" in part:
            return False
        if windows and ("\\" in part or ":" in part or part.rstrip(" .") != part
                        or part.split(".")[0].rstrip(" ").upper() in WINDOWS_DEVICES):
            return False
    return True


def _inside(target: Path, folder: Path) -> bool:
    try:
        target.resolve().relative_to(folder.resolve())
    except (ValueError, OSError):
        return False
    return True


LARGEST = 20_000_000  # bytes: a bigger file is left out of a copy of a commit


def export_tree(root: Path, sha: str, dest: Path, max_bytes: int = LARGEST) -> set[str]:
    """Write every file of commit ``sha`` into ``dest``, byte for byte as git stores it, and give the names of those left out.

    Every file comes along, not only Python files: an old version missing the templates or data it
    reads would behave differently for that reason alone. Blobs are read straight from the object
    store, so the working tree and the index are never touched, and export-ignore or export-subst
    attributes (which `git archive` applies) change nothing. Symbolic links, submodules, files over
    ``max_bytes`` and names this machine can't hold are left out.
    """
    dest.mkdir(parents=True, exist_ok=True)
    wanted, left_out = [], set()
    for record in git(root, "ls-tree", "-r", "-z", "--long", "--full-tree", sha).split("\0"):
        meta, _, name = record.partition("\t")
        fields = meta.split()
        left_out.add(name)
        if len(fields) != 4 or fields[1] != "blob" or fields[0] not in ("100644", "100755") or not fields[3].isdigit():
            continue
        parts = PurePosixPath(name).parts
        if int(fields[3]) <= max_bytes and safe_parts(parts):  # a name from / has the part "/", never safe
            wanted.append((fields[2], parts, fields[0] == "100755"))
    left_out.discard("")  # after the last record
    if not wanted:
        return left_out
    try:
        proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=str(root), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        raise GitError("git is not installed or not on PATH") from None
    assert proc.stdin is not None and proc.stdout is not None  # both are pipes: asked for above
    try:
        for blob, parts, executable in wanted:  # one object at a time, so neither pipe can fill up
            try:
                proc.stdin.write(blob.encode("ascii") + b"\n")
                proc.stdin.flush()
                header = proc.stdout.readline().split()
            except OSError:  # git ended before it answered: said below, as for an object it can't read
                header = []
            if len(header) != 3 or header[1] != b"blob":
                raise GitError(f"git cat-file could not read {'/'.join(parts)} at {sha[:7]}")
            data = proc.stdout.read(int(header[2]))
            proc.stdout.read(1)  # the newline after each object
            target = dest.joinpath(*parts)
            if not _inside(target, dest):
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if executable:
                    target.chmod(0o755)
                left_out.discard("/".join(parts))
            except OSError:
                continue  # a name this file system can't hold, such as aux.py on Windows
    finally:
        try:
            proc.stdin.close()  # what git never read is written again here, and fails again
        except OSError:
            pass
        proc.stdout.close()
        proc.wait(timeout=60)
    return left_out
