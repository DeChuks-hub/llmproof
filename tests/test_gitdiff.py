"""G4: every path through gitdiff, the module that reads your repository: what changed, against what, and the old
version of every file. Each failure it can meet says what went wrong in words, never a traceback."""

from __future__ import annotations

from pathlib import Path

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


def test_an_untracked_file_whose_name_starts_with_a_space_is_checked_too(tmp_path):
    # Each name git listed was stripped of spaces, so " spaced.py" became "spaced.py", which isn't there: its
    # change was left out without a word.
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    (repo / " spaced.py").write_text("y = 1\n", encoding="utf-8")
    head = git(repo, "rev-parse", "HEAD").strip()
    assert [c.path for c in gitdiff.changed_files(repo, head)] == [" spaced.py"]
