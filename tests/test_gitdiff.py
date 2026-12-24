"""G4: every path through gitdiff, the module that reads your repository: what changed, against what, and the old
version of every file. Each failure it can meet says what went wrong in words, never a traceback."""

from __future__ import annotations

import os
import subprocess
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
    with pytest.raises(gitdiff.GitError, match="^git is not installed or not on PATH$"):
        gitdiff.git(tmp_path, "status")
    monkeypatch.setattr(gitdiff.subprocess, "Popen", missing)
    repo_free = tmp_path / "dest"
    monkeypatch.setattr(gitdiff, "git", lambda root, *args: "100644 blob " + "a" * 40 + " 5\tm.py\0")
    with pytest.raises(gitdiff.GitError, match="^git is not installed or not on PATH$"):
        gitdiff.export_tree(tmp_path, "abc", repo_free)


def test_a_failing_git_command_is_named_with_the_last_line_git_wrote(tmp_path):
    # mutmut (run 50800189864): the command's name, git's last line and "no output" could each be lost unseen
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    said = subprocess.run(["git", "rev-parse", "--verify", "nowhere"], cwd=str(repo), capture_output=True, text=True)
    with pytest.raises(gitdiff.GitError) as loud:
        gitdiff.git(repo, "rev-parse", "--verify", "nowhere")
    assert str(loud.value) == f"git rev-parse failed: {said.stderr.strip().splitlines()[-1]}"
    with pytest.raises(gitdiff.GitError) as quiet:
        gitdiff.git(repo, "rev-parse", "--verify", "--quiet", "nowhere")
    assert str(quiet.value) == "git rev-parse failed: no output"


def test_what_git_keeps_is_not_guessed_where_git_cant_say(tmp_path):
    repo = _repo(tmp_path, {"app/m.py": "x = 1\n", "data/a.csv": "1\n", ".env.example": "KEY=\n", ".env": "KEY=1\n"})
    assert gitdiff.kept_secrets(repo) == [".env", ".env.example"] and gitdiff.tracked(repo, "data")
    assert gitdiff.holds_python(repo, "app") and not gitdiff.holds_python(repo, "data")
    away = tmp_path / "no-repository"
    away.mkdir()
    assert gitdiff.kept_secrets(away) == [] and not gitdiff.tracked(away, "data")
    assert gitdiff.holds_python(away, "data")  # so nothing is taken from under your code that may be part of it


def test_a_base_that_looks_like_an_option_is_refused(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    with pytest.raises(gitdiff.GitError, match="^'--output=/tmp/x' is not a commit, branch or tag$"):
        gitdiff.resolve_base(repo, "--output=/tmp/x")


def test_a_repository_without_commits_says_so(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-q")
    with pytest.raises(gitdiff.GitError, match="^this repository has no commits yet; commit once so llmproof has a base "
                                               "to compare with$"):
        gitdiff.resolve_base(repo)


def test_a_base_asked_for_is_named_with_its_short_sha_and_nothing_to_compare_is_said(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    assert gitdiff.resolve_base(repo, "main") == gitdiff.Base("main", head, f"main ({head[:7]})")
    with pytest.raises(gitdiff.GitError, match="^nothing to compare: no uncommitted changes and HEAD has no parent "
                                               "commit$"):
        gitdiff.resolve_base(repo)


def test_uncommitted_changes_are_compared_with_head_even_where_git_status_hides_new_files(tmp_path):
    # mutmut: without --untracked-files=normal, a project whose git status hides new files had its new file missed
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    git(repo, "config", "status.showUntrackedFiles", "no")
    head = git(repo, "rev-parse", "HEAD").strip()
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")
    assert gitdiff.resolve_base(repo) == gitdiff.Base("HEAD", head, f"HEAD ({head[:7]})")


def test_a_clean_branch_is_compared_with_where_it_left_main(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    fork = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "on the branch")
    assert gitdiff.resolve_base(repo) == gitdiff.Base("main", fork, f"where this branch left main ({fork[:7]})")


@pytest.mark.parametrize("main_line", ["origin/HEAD", "origin/main", "origin/master", "master"])
def test_a_clean_branch_is_compared_with_where_it_left_the_main_line_by_any_of_its_names(tmp_path, main_line):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})  # its branch is main: each name below comes before it
    fork = git(repo, "rev-parse", "HEAD").strip()
    if main_line == "master":
        git(repo, "branch", "-m", "main", "master")
    elif main_line == "origin/HEAD":  # the remote's default branch, whatever its name
        git(repo, "update-ref", "refs/remotes/origin/trunk", fork)
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    else:
        git(repo, "update-ref", f"refs/remotes/{main_line}", fork)
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "on the branch")
    label = f"where this branch left {main_line} ({fork[:7]})"
    assert gitdiff.resolve_base(repo) == gitdiff.Base(main_line, fork, label)


def test_an_uncommitted_change_llmproof_cant_run_is_still_the_change_compared(tmp_path):
    # Only the files llmproof runs counted, so an uncommitted React edit was passed over: the check compared the
    # previous commit instead and never named the edit. Now the edit is the change, and the check names it unchecked.
    repo = _repo(tmp_path, {"m.py": "x = 1\n", "src/App.tsx": "export const App = () => <h1>hi</h1>;\n"})
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    head = git(repo, "rev-parse", "HEAD").strip()
    (repo / "src" / "App.tsx").write_text("export const App = () => <h1>hello</h1>;\n", encoding="utf-8")
    assert gitdiff.resolve_base(repo) == gitdiff.Base("HEAD", head, f"HEAD ({head[:7]})")
    assert [(c.path, c.lines) for c in gitdiff.changed_files(repo, head)] == [("src/App.tsx", {1})]


def test_a_clean_main_is_compared_with_its_previous_commit(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "m.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    assert gitdiff.resolve_base(repo) == gitdiff.Base("HEAD~1", first, f"the previous commit ({first[:7]})")


def test_a_diff_with_a_quoted_name_and_a_line_it_cant_read(tmp_path):
    # git quotes a name holding a quote, a backslash or a control character, even with core.quotePath=false
    diff = ('diff --git "a/odd\\"name.py" "b/odd\\"name.py"\n--- "a/odd\\"name.py"\n+++ "b/odd\\"name.py"\n'
            "@@ this is no hunk header\n@@ -1 +1 @@\n-x = 1\n+x = 2\n")
    [changed] = gitdiff.parse_diff(diff)
    assert (changed.path, changed.old_path, changed.lines) == ('odd"name.py', 'odd"name.py', {1})


def test_a_quoted_name_holding_a_tab_or_a_newline_is_read_back_as_it_is():
    diff = ('diff --git "a/tab\\there.py" "b/tab\\there.py"\n--- "a/tab\\there.py"\n+++ "b/tab\\there.py"\n'
            '@@ -1 +1 @@\ndiff --git "a/new\\nline.py" "b/new\\nline.py"\n--- "a/new\\nline.py"\n'
            '+++ "b/new\\nline.py"\n@@ -2 +2 @@\n')
    assert [(c.path, c.lines) for c in gitdiff.parse_diff(diff)] == [("tab\there.py", {1}), ("new\nline.py", {2})]


def test_text_that_is_not_quite_a_diff_puts_no_line_in_the_wrong_file():
    diff = ("@@ -1 +1 @@\n"  # a hunk before any file
            "+++ b/new.py\n@@ -0,0 +1 @@\n"  # a file with no old name before it
            "diff --git a/bin.py b/bin.py\n@@ -5 +5 @@\n")  # a hunk with no file of its own
    [new] = gitdiff.parse_diff(diff)
    assert (new.path, new.old_path, new.lines) == ("new.py", None, {1})


def test_changes_are_read_whatever_the_name_or_the_bytes_and_a_deleted_file_is_no_change_to_check(tmp_path):
    # mutmut: with git's own quoting a name outside ASCII came back in octal escapes; with no error handler, a line
    # that isn't UTF-8 ended the read; and a deleted file's hunk was read as lines of no file at all
    repo = _repo(tmp_path, {"naïve.py": "x = 1\n", "latin.py": b"name = '\xe9'\n", "gone.py": "y = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    (repo / "naïve.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "latin.py").write_bytes(b"name = '\xe8'\n")
    (repo / "gone.py").unlink()
    changed = sorted((c.path, c.old_path, c.lines) for c in gitdiff.changed_files(repo, head))
    assert changed == [("latin.py", "latin.py", {1}), ("naïve.py", "naïve.py", {1})]


def test_new_files_count_in_every_language_llmproof_reads_and_installed_built_or_ignored_code_does_not(tmp_path):
    # mutmut: any of these names could be lost, and a new file's lines miscounted, and no test noticed
    repo = _repo(tmp_path, {"m.py": "x = 1\n", ".gitignore": "build/\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    sources = ["a.py", "b.js", "c.mjs", "d.cjs", "e.ts", "f.mts", "g.cts", "h.go", "café.py",
               "i.tsx", "j.jsx", "k.vue", "l.svelte"]  # these four llmproof can't run yet, and names as not checked
    left_out = [".venv/lib/x.py", "venv/x.py", "env/x.py", ".tox/x.py", ".nox/x.py", "node_modules/x/index.js",
                "__pypackages__/3.13/lib/x.py", "lib/site-packages/x.py", "web/node_modules/x.js", "third/vendor/x.go",
                "static/app.min.js", "types/index.d.ts", "build/gen.py", "generated/g.py", "X/x.py"]
    for rel in sources + left_out:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("one = 1\ntwo = 2\n", encoding="utf-8")
    changed = gitdiff.changed_files(repo, head, exclude=["/generated\\", "X/"])  # with a slash or two around
    assert {c.path: (c.old_path, c.lines) for c in changed} == {rel: (None, {1, 2}) for rel in sources}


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


@pytest.mark.parametrize("name", ["CON", "prn", "Aux.py", "nul.txt", "conin$", "CONOUT$", "COM1", "com9.py", "LPT1",
                                  "lpt9.txt", "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³", "con .py", "a.py.",
                                  "a.py ", "C:", "x.py:stream", "a\\..\\b.py"])
def test_a_name_windows_reads_as_a_device_a_drive_a_stream_or_a_climb_is_written_only_elsewhere(name):
    assert gitdiff.safe_parts(("src", name), windows=True) is False
    assert gitdiff.safe_parts(("src", name), windows=False) is True


@pytest.mark.parametrize("name", ["app.py", "COMX.py", "CONX.py", "com10.py", "console.py", "nul_handler.py", "MAX"])
def test_a_name_windows_reads_as_a_file_is_written_there(name):
    assert gitdiff.safe_parts(("src", name), windows=True) is True


@pytest.mark.parametrize("parts", [("a", "", "b.py"), (".", "b.py"), ("a", "..", "b.py"), (".git", "config"),
                                   ("src", ".Git"), ("a\0b.py",), ("a/b.py",), ("/", "etc", "x.py")])
def test_a_part_that_is_no_file_name_of_its_own_is_never_written(parts):
    assert gitdiff.safe_parts(parts, windows=False) is False


def test_names_are_read_as_this_machine_reads_them_unless_said_otherwise():
    assert gitdiff.safe_parts(("aux.py",)) is (os.name != "nt")


def test_a_path_outside_the_folder_is_never_inside_it(tmp_path):
    (tmp_path / "folder").mkdir()
    assert gitdiff._inside(tmp_path / "folder" / "x.py", tmp_path / "folder")
    assert not gitdiff._inside(tmp_path / "elsewhere.py", tmp_path / "folder")


def test_an_export_writes_each_file_as_git_stores_it_and_skips_what_it_cant(tmp_path, monkeypatch):
    # aside.py comes first in the tree, so a file left out there must not end the export
    repo = _repo(tmp_path, {"m.py": "x = 1\n", "run.sh": "#!/bin/sh\n", "aside.py": "y = 1\n", "full.py": "z = 1\n"})
    git(repo, "update-index", "--chmod=+x", "run.sh")
    git(repo, "commit", "-q", "-m", "executable")
    head = git(repo, "rev-parse", "HEAD").strip()
    real_inside = gitdiff._inside
    monkeypatch.setattr(gitdiff, "_inside", lambda target, dest: target.name != "aside.py" and real_inside(target, dest))
    real_write = Path.write_bytes

    def write(self, data):
        if self.name == "full.py":
            raise OSError("no room for this one")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    dest = tmp_path / "old"
    gitdiff.export_tree(repo, head, dest)
    assert sorted(p.name for p in dest.iterdir()) == ["m.py", "run.sh"]  # aside.py: outside; full.py: refused
    assert (dest / "m.py").read_bytes() == b"x = 1\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no executable bit")
def test_an_export_keeps_the_executable_bit_git_stores_and_gives_it_to_no_other_file(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n", "run.sh": "#!/bin/sh\n"})
    git(repo, "update-index", "--chmod=+x", "run.sh")
    git(repo, "commit", "-q", "-m", "executable")
    gitdiff.export_tree(repo, git(repo, "rev-parse", "HEAD").strip(), tmp_path / "old")
    assert (tmp_path / "old" / "run.sh").stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "old" / "m.py").stat().st_mode & 0o111 == 0


def test_an_export_makes_its_folders_writes_into_one_already_there_and_keeps_a_file_of_just_the_limit(tmp_path):
    repo = _repo(tmp_path, {"pkg/sub/deep.py": "x = 1\n", "big.py": "x = 12\n"})  # 6 bytes, and 7
    head = git(repo, "rev-parse", "HEAD").strip()
    dest = tmp_path / "work" / "old"
    for _ in range(2):  # the second time into the folder the first one made
        gitdiff.export_tree(repo, head, dest, max_bytes=6)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == ["pkg/sub/deep.py"]


def test_a_link_or_a_submodule_in_the_tree_is_left_out_and_the_files_after_it_still_come(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    blob = git(repo, "hash-object", "-w", "m.py").strip()
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},a-link")  # a symbolic link, first in the tree
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{first},b-sub")  # a submodule
    git(repo, "commit", "-q", "-m", "a link and a submodule")
    gitdiff.export_tree(repo, git(repo, "rev-parse", "HEAD").strip(), tmp_path / "old")
    assert sorted(p.name for p in (tmp_path / "old").iterdir()) == ["m.py"]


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


def test_git_ending_before_it_answers_stops_the_export_in_words(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"src/m.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    real = gitdiff.subprocess.Popen

    def ending(args, **kwargs):  # git cat-file, given an option it doesn't know, ends at once; ls-tree is left be
        return real([*args, "--no-such-option"] if "cat-file" in args else args, **kwargs)

    monkeypatch.setattr(gitdiff.subprocess, "Popen", ending)
    with pytest.raises(gitdiff.GitError, match=f"^git cat-file could not read src/m.py at {head[:7]}$"):
        gitdiff.export_tree(repo, head, tmp_path / "old")


def test_git_gone_before_a_name_reached_it_stops_the_export_in_words(tmp_path, monkeypatch):
    # It ended in BrokenPipeError: from the write, and again from closing the pipe
    repo = _repo(tmp_path, {"src/m.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()

    class Gone:
        """git cat-file --batch, gone before it read a name."""
        def __init__(self, *args, **kwargs):
            self.stdin, self.stdout = _ClosedPipe(), _Answers(b"")

        def wait(self, timeout=None):
            return 128

    listing = gitdiff.git(repo, "ls-tree", "-r", "-z", "--long", "--full-tree", head)
    monkeypatch.setattr(gitdiff, "git", lambda root, *args: listing)
    monkeypatch.setattr(gitdiff.subprocess, "Popen", Gone)
    with pytest.raises(gitdiff.GitError, match=f"^git cat-file could not read src/m.py at {head[:7]}$"):
        gitdiff.export_tree(repo, head, tmp_path / "old")


class _ClosedPipe:
    def write(self, data: bytes) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")

    def close(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")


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


@pytest.mark.parametrize("lines, deletions, inside", [
    ({3}, set(), True), ({5}, set(), True), ({2, 6}, set(), False), (set(), {3}, True), (set(), {4}, True),
    (set(), {5}, False),  # gone after its last line, a closing brace
    (set(), {2}, False), (set(), set(), False)])
def test_a_change_edits_a_function_where_a_line_in_it_is_new_or_gone(lines, deletions, inside):
    # In JavaScript and Go only new lines counted: a change that deleted a check at the top of a function was no change
    change = gitdiff.ChangedFile("a.ts", "a.ts", lines, deletions)
    assert change.edits(3, 5) is inside and change.altered is bool(lines or deletions)
