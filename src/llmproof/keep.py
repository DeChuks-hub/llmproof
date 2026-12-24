"""``llmproof keep``: move the proofs worth keeping into your test suite, so it grows with every catch.

The tests that pass on your code are worth keeping: they catch a bug your tests missed ("Your
tests miss a bug", "No test covers this change") or pin a change you asked for ("Your new test
can't fail"). Tests that fail on your code show a bug to fix, so they stay where they are.
"""

from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path

from . import render
from .render import MARKER

_KEEPABLE = ("catches_bug", "covers_change", "new_behaviour")


def keepable(findings_dir: Path) -> list[Path]:
    """Findings whose test passes on your code: test_<function>_<kind>[_2].py for the keepable kinds."""
    return sorted(p for p in findings_dir.glob("test_*.py")
                  if any(re.search(rf"_{kind}(_\d+)?$", p.stem) for kind in _KEEPABLE))


_ROOTS = re.compile(r"^for folder in reversed\((\[.*\])\):$", re.MULTILINE)


def _conftest(text: str, depth: int, earlier: str) -> str:
    """The findings' conftest.py for tests kept ``depth`` folders down: earlier ones start their imports there too."""
    found = [_ROOTS.search(one) for one in (text, earlier)]
    if all(found):
        roots = sorted({root for match in found if match for root in ast.literal_eval(match[1])})
        text = _ROOTS.sub(lambda _: f"for folder in reversed({roots!r}):", text)
    text = re.sub(r"Path\(__file__\)\.resolve\(\)\.parent / '[^']*'",
                  f"Path(__file__).resolve().parent / {'/'.join(['..'] * depth)!r}", text)
    return text.replace(MARKER, MARKER + " Kept by llmproof keep.")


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
    earlier = conftest.read_text(encoding="utf-8") if conftest.exists() else ""
    if not dry_run and (findings / "conftest.py").exists() and (not earlier or MARKER in earlier[:300]):  # never one of yours
        # The findings folder sits at .llmproof/findings; the kept tests sit at dest: fix the path to the project.
        text = _conftest((findings / "conftest.py").read_text(encoding="utf-8"), len(Path(dest).parts), earlier)
        if text != earlier:
            conftest.write_text(text, encoding="utf-8")
            written.append(conftest)
        beside = target / render.PROGRAMS
        if any(render.asks(path.read_text(encoding="utf-8")) for path in files) and (
                not beside.exists() or MARKER in beside.read_text(encoding="utf-8")[:300]):
            beside.write_text(render.programs(), encoding="utf-8")
            written.append(beside)
    return written
