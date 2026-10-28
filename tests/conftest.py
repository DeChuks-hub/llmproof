"""Shared helpers: small throwaway git repositories to run llmproof on."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_ci_event(monkeypatch):
    """In GitHub Actions the pull request being tested would be read as intent; tests set their own."""
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-c", "user.name=llmproof tests", "-c", "user.email=tests@example.invalid",
                           "-c", "commit.gpgsign=false", *args], cwd=str(repo), check=True, capture_output=True,
                          text=True)
    return proc.stdout


def write(repo: Path, files: dict) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def make_repo(tmp_path):
    """make_repo(base_files, changed_files) -> a repo with one commit and the changes left uncommitted."""

    def make(files: dict, changes: dict | None = None, name: str = "repo") -> Path:
        repo = tmp_path / name
        repo.mkdir()
        write(repo, files)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "base")
        write(repo, changes or {})
        return repo

    return make
