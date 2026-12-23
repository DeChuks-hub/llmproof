"""``llmproof watch``: check again every time you save a Python file. Stop it with Ctrl+C.

By default it skips planted bugs so each check takes seconds, not minutes; ``--mutants`` turns
them back on. Each run prints one verdict line and the title of every finding.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import replace
from pathlib import Path

from . import gitdiff, report
from .engine import Options, check


def snapshot(root: Path, out: str) -> dict:
    """Modification times of the project's Python files (what git sees, minus llmproof's own folder)."""
    try:
        files = gitdiff.git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py").splitlines()
    except gitdiff.GitError:
        return {}
    state: dict[str, int | None] = {}
    for rel in files:
        if rel.startswith(out.strip("/") + "/"):
            continue
        try:
            state[rel] = os.stat(root / rel).st_mtime_ns
        except OSError:
            state[rel] = None
    return state


def finding_line(f) -> str:
    """One finding, as watch prints it: plain text, whatever the project's names and values hold."""
    return f"  - {report.plain(f.title)}: {report.plain(f.function)} ({report.plain(f.file)}:{f.line})  {report.plain(f.command)}\n"


def watch(options: Options, interval: float = 1.5, runs: int | None = None, out=sys.stdout) -> int:
    root = gitdiff.repo_root(Path(options.path).resolve())
    options = replace(options, path=str(root))
    last, done = None, 0
    out.write(f"llmproof is watching {root} (Ctrl+C stops it)\n")
    if not options.mutants and not options.own_tests:
        out.write("It doesn't run your tests: llmproof check does.\n")
    out.flush()
    while runs is None or done < runs:
        state = snapshot(root, options.out)
        if state != last:
            last = state
            result = check(options)
            done += 1
            stamp = time.strftime("%H:%M:%S")
            out.write(f"\n[{stamp}] {report.summary(result)}\n")
            for f in result.findings:
                out.write(finding_line(f))
            out.flush()
            last = snapshot(root, options.out)  # the check itself writes only into .llmproof/
        else:
            time.sleep(interval)
    return 0
