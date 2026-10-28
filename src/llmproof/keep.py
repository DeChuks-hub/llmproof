"""``llmproof keep``: move the proofs worth keeping into your test suite, so it grows with every catch.

The tests that pass on your code are worth keeping: they catch a bug your tests missed ("Your
tests miss a bug", "No test covers this change") or pin a change you asked for ("Your new test
can't fail"). Tests that fail on your code show a bug to fix, so they stay where they are.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .render import MARKER

_KEEPABLE = ("catches_bug", "covers_change", "new_behaviour")


def keepable(findings_dir: Path) -> list[Path]:
    """Findings whose test passes on your code: test_<function>_<kind>[_2].py for the keepable kinds."""
    return sorted(p for p in findings_dir.glob("test_*.py")
                  if any(re.search(rf"_{kind}(_\d+)?$", p.stem) for kind in _KEEPABLE))


def keep(root: Path, out: str = ".llmproof", dest: str = "tests/llmproof", dry_run: bool = False) -> list[Path]:
    """Copy the keepable tests into ``dest`` (with the conftest.py that lets them import the project)."""
    findings = Path(root) / out / "findings"
    files = keepable(findings)
    if not files:
        return []
    target = Path(root) / dest
    written = []
    for path in files:
        copy = target / path.name
        n = 2
        while copy.exists():
            copy = target / f"{path.stem}_{n}.py"
            n += 1
        written.append(copy)
        if not dry_run:
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)
    conftest = target / "conftest.py"
    if not dry_run and not conftest.exists() and (findings / "conftest.py").exists():
        text = (findings / "conftest.py").read_text(encoding="utf-8")
        # The findings folder sits at .llmproof/findings; the kept tests sit at dest: fix the path to the project.
        depth = len(Path(dest).parts)
        text = re.sub(r"Path\(__file__\)\.resolve\(\)\.parent / '[^']*'",
                      f"Path(__file__).resolve().parent / {'/'.join(['..'] * depth)!r}", text)
        conftest.write_text(text.replace(MARKER, MARKER + " Kept by llmproof keep."), encoding="utf-8")
        written.append(conftest)
    return written
