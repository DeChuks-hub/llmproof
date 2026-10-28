"""Reads what changed: the git diff against a base commit, and the base version of the code."""

from __future__ import annotations

import re
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


class GitError(RuntimeError):
    """A git command failed; the message says which and why."""


def git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=str(root), capture_output=True,
                              stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise GitError("git is not installed or not on PATH") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise GitError(f"git {args[0]} failed: {detail[-1] if detail else 'no output'}")
    return proc.stdout


def repo_root(path: Path) -> Path:
    try:
        return Path(git(path, "rev-parse", "--show-toplevel").strip())
    except GitError:
        raise GitError(f"{path} is not inside a git repository") from None


def _commit(root: Path, ref: str) -> str:
    return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


# Folders that hold installed packages, not the project's code: if a project forgot to
# gitignore its virtualenv, thousands of site-packages files must not count as "new".
_TOP_LEVEL_EXCLUDES = (".venv", "venv", "env", ".tox", ".nox", "node_modules", "__pypackages__")


def _python_files(exclude=()) -> list[str]:
    """Pathspecs for the project's Python files, leaving out virtualenvs and ``exclude`` folders."""
    folders = [f.strip("/\\") for f in (*_TOP_LEVEL_EXCLUDES, *exclude) if f.strip("/\\")]
    return ["*.py", *[f":(exclude,glob){f}/**" for f in folders], ":(exclude,glob)**/site-packages/**"]


@dataclass
class Base:
    ref: str
    sha: str
    label: str  # plain words for the report


def resolve_base(root: Path, requested: str | None = None, exclude=()) -> Base:
    """What to compare against.

    --base wins. Otherwise uncommitted Python changes are compared with HEAD (the
    coding-agent case). A clean branch is compared with where it left main, and a
    clean main with its previous commit.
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
    if git(root, "status", "--porcelain", "--untracked-files=normal", "--", *_python_files(exclude)).strip():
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
        raise GitError("nothing to compare: no uncommitted changes and HEAD has no parent commit") from None
    return Base("HEAD~1", parent, f"the previous commit ({parent[:7]})")


@dataclass
class ChangedFile:
    path: str  # repo-relative, posix, current version
    old_path: str | None  # repo-relative path at the base; None for a new file
    lines: set[int] = field(default_factory=set)  # added or changed lines, current numbering
    deletions: set[int] = field(default_factory=set)  # lines right after which old lines were removed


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
    """Python files that differ between ``base_sha`` and the working tree, including new untracked files."""
    specs = _python_files(exclude)
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "--unified=0", "-M", base_sha, "--", *specs)
    files = parse_diff(diff)
    for rel in git(root, "ls-files", "--others", "--exclude-standard", "--", *specs).splitlines():
        rel = rel.strip()
        if not rel:
            continue
        try:
            count = len((root / rel).read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeDecodeError):
            continue
        files.append(ChangedFile(rel, None, set(range(1, count + 1))))
    return files


def show(root: Path, sha: str, path: str) -> str:
    """The text of ``path`` at commit ``sha``."""
    return git(root, "show", f"{sha}:{path}")


_EXPORT_SUFFIXES = {".py", ".pyi", ".json", ".toml", ".yaml", ".yml", ".txt", ".csv", ".cfg", ".ini", ".typed"}


def export_tree(root: Path, sha: str, dest: Path) -> None:
    """Write the base commit's Python files (and small data files they may read) into ``dest``.

    Streams ``git archive`` so the working tree and the index are never touched.
    """
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(["git", "archive", "--format=tar", sha], cwd=str(root), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                if not member.isfile() or PurePosixPath(member.name).suffix.lower() not in _EXPORT_SUFFIXES:
                    continue
                parts = PurePosixPath(member.name).parts
                if member.name.startswith("/") or ".." in parts:
                    continue
                target = dest.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is not None:
                    target.write_bytes(source.read())
    finally:
        _, err = proc.communicate()
    if proc.returncode != 0:
        raise GitError(f"git archive failed: {err.decode('utf-8', 'replace').strip()}")
