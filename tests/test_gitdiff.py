"""G4: every path through gitdiff, the module that reads your repository: what changed, against what, and the old
version of every file. Each failure it can meet says what went wrong in words, never a traceback."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import git
from llmproof import gitdiff


def _repo(tmp_path: Path, files: dict) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    return repo


def test_git_missing_is_said_in_words(tmp_path, monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(gitdiff.subprocess, "run", missing)
    with pytest.raises(gitdiff.GitError, match="git is not installed"):
        gitdiff.git(tmp_path, "status")
    monkeypatch.setattr(gitdiff.subprocess, "Popen", missing)
    repo_free = tmp_path / "dest"
    monkeypatch.setattr(gitdiff, "git", lambda root, *args: "100644 blob " + "a" * 40 + " 5\tm.py\0")
    with pytest.raises(gitdiff.GitError, match="git is not installed"):
        gitdiff.export_tree(tmp_path, "abc", repo_free)


def test_a_base_that_looks_like_an_option_is_refused(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    with pytest.raises(gitdiff.GitError, match="is not a commit"):
        gitdiff.resolve_base(repo, "--output=/tmp/x")


def test_a_repository_without_commits_says_so(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-q")
    with pytest.raises(gitdiff.GitError, match="no commits yet"):
        gitdiff.resolve_base(repo)


def test_a_clean_branch_is_compared_with_where_it_left_main(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    fork = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "on the branch")
    base = gitdiff.resolve_base(repo)
    assert (base.ref, base.sha) == ("main", fork) and "where this branch left main" in base.label


def test_a_clean_main_is_compared_with_its_previous_commit(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    base = gitdiff.resolve_base(repo)
    assert (base.ref, base.sha) == ("HEAD~1", first) and base.label.startswith("the previous commit")


def test_a_diff_with_a_quoted_name_and_a_line_it_cant_read(tmp_path):
    # git quotes a name holding a quote, a backslash or a control character, even with core.quotePath=false
    diff = ('diff --git "a/odd\\"name.py" "b/odd\\"name.py"\n--- "a/odd\\"name.py"\n+++ "b/odd\\"name.py"\n'
            "@@ this is no hunk header\n@@ -1 +1 @@\n-x = 1\n+x = 2\n")
    [changed] = gitdiff.parse_diff(diff)
    assert (changed.path, changed.old_path, changed.lines) == ('odd"name.py', 'odd"name.py', {1})


def test_an_untracked_file_that_isnt_text_is_left_out(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")
    (repo / "binary.py").write_bytes(b"\xff\xfe\x00 not utf-8")
    head = git(repo, "rev-parse", "HEAD").strip()
    assert [c.path for c in gitdiff.changed_files(repo, head)] == ["new.py"]


def test_an_untracked_file_whose_name_starts_with_a_space_is_checked_too(tmp_path):
    # Each name git listed was stripped of spaces, so " spaced.py" became "spaced.py", which isn't there: its
    # change was left out without a word.
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    (repo / " spaced.py").write_text("y = 1\n", encoding="utf-8")
    head = git(repo, "rev-parse", "HEAD").strip()
    assert [c.path for c in gitdiff.changed_files(repo, head)] == [" spaced.py"]


def test_a_path_outside_the_folder_is_never_inside_it(tmp_path):
    (tmp_path / "folder").mkdir()
    assert gitdiff._inside(tmp_path / "folder" / "x.py", tmp_path / "folder")
    assert not gitdiff._inside(tmp_path / "elsewhere.py", tmp_path / "folder")


def test_an_export_writes_each_file_as_git_stores_it_and_skips_what_it_cant(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"m.py": "x = 1\n", "run.sh": "#!/bin/sh\n", "skip.py": "y = 1\n", "full.py": "z = 1\n"})
    git(repo, "update-index", "--chmod=+x", "run.sh")
    git(repo, "commit", "-q", "-m", "executable")
    head = git(repo, "rev-parse", "HEAD").strip()
    real_inside = gitdiff._inside
    monkeypatch.setattr(gitdiff, "_inside", lambda target, dest: target.name != "skip.py" and real_inside(target, dest))
    real_write = Path.write_bytes

    def write(self, data):
        if self.name == "full.py":
            raise OSError("no room for this one")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    dest = tmp_path / "old"
    gitdiff.export_tree(repo, head, dest)
    assert sorted(p.name for p in dest.iterdir()) == ["m.py", "run.sh"]  # skip.py: outside; full.py: refused
    assert (dest / "m.py").read_bytes() == b"x = 1\n"


def test_an_export_with_nothing_to_write_writes_nothing(tmp_path):
    repo = _repo(tmp_path, {"big.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    gitdiff.export_tree(repo, head, tmp_path / "old", max_bytes=1)  # every file is over the limit
    assert list((tmp_path / "old").iterdir()) == []


def test_an_object_git_cant_read_stops_the_export_in_words(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()

    class Broken:
        """git cat-file --batch, answering 'missing' for every object."""
        def __init__(self, *args, **kwargs):
            self.stdin = open(os.devnull, "wb")
            self.stdout = _Answers(b"0000000000000000000000000000000000000000 missing\n")

        def wait(self, timeout=None):
            return 0

    listing = gitdiff.git(repo, "ls-tree", "-r", "-z", "--long", "--full-tree", head)
    monkeypatch.setattr(gitdiff, "git", lambda root, *args: listing)  # the tree as git lists it, before Popen is faked
    monkeypatch.setattr(gitdiff.subprocess, "Popen", Broken)
    with pytest.raises(gitdiff.GitError, match="could not read m.py"):
        gitdiff.export_tree(repo, head, tmp_path / "old")


class _Answers:
    def __init__(self, data: bytes):
        self.data = data

    def readline(self) -> bytes:
        line, _, self.data = self.data.partition(b"\n")
        return line + b"\n"

    def read(self, n: int) -> bytes:
        out, self.data = self.data[:n], self.data[n:]
        return out

    def close(self) -> None:
        pass
