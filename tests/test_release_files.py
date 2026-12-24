"""What a release would ship (T13), checked against the built files whose folder LLMPROOF_DIST names.

    python -m build --outdir dist . && LLMPROOF_DIST=dist python -m pytest tests/test_release_files.py
"""

from __future__ import annotations

import os
import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from llmproof import __version__

DIST = os.environ.get("LLMPROOF_DIST")
pytestmark = pytest.mark.skipif(not DIST, reason="set LLMPROOF_DIST to a folder of built release files")
NEVER = (".llmproof/", "node_modules/", ".venv/", "__pycache__/", ".git/", ".env", ".pyc", "CLAUDE.md", ".claude/")
# Credentials in a known format. The tests build their fake tokens while they run, so none is written down anywhere.
TOKENS = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|sk-ant-[A-Za-z0-9_\-]{20,}"
                    r"|sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
                    r"|AIza[0-9A-Za-z_\-]{35}|(?:AKIA|ASIA)[0-9A-Z]{16})\b"
                    r"|-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40,}")


def _built(suffix: str) -> Path:
    found = sorted(Path(DIST).glob(f"*{suffix}"))
    assert len(found) == 1, found
    return found[0]


def _contents(path: Path) -> dict:
    """Each file a release file holds, by its path inside the project: {path: bytes}."""
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as wheel:
            return {name: wheel.read(name) for name in wheel.namelist()}
    with tarfile.open(path) as sdist:
        return {m.name.split("/", 1)[1]: sdist.extractfile(m).read() for m in sdist.getmembers()
                if m.isfile() and "/" in m.name}


def test_the_wheel_holds_llmproof_and_its_harnesses_and_nothing_else():
    names = set(_contents(_built(".whl")))
    assert {"llmproof/_harness.py", "llmproof/_files.py", "llmproof/_programs.py", "llmproof/_shapes.py", "llmproof/_plugin.py",
            "llmproof/_pytest_main.py",
            "llmproof/_jsharness.mjs", "llmproof/_jsresolve.mjs", "llmproof/_jsguard.mjs", "llmproof/_goparse.go"} <= names
    assert all(n.startswith(("llmproof/", f"llmproof-{__version__}.dist-info/")) for n in names), sorted(names)


def test_the_source_archive_holds_the_code_its_tests_and_its_documents():
    names = set(_contents(_built(".tar.gz")))
    for needed in ("pyproject.toml", "README.md", "LICENSE", "CHANGELOG.md", "src/llmproof/engine.py",
                   "tests/test_security.py", "tests/false_alarms/README.md"):
        assert needed in names, needed


@pytest.mark.parametrize("suffix", [".whl", ".tar.gz"])
def test_no_release_file_holds_local_state_or_a_credential(suffix):
    for name, data in _contents(_built(suffix)).items():
        assert not any(part in name for part in NEVER), name
        assert not TOKENS.search(data.decode("utf-8", "replace")), name
