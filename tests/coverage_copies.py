"""Count what the harness and the pytest plugin ran in each check's workspace as their originals' lines (G4).

A check runs them as copies, bin/llmproof_harness.py and bin/llmproof_plugin.py in its workspace (with
bin/llmproof_files.py and bin/llmproof_programs.py, the view of your files and the stand-ins for programs both use, and
bin/llmproof_pytest.py, which starts pytest), in processes of their own. Coverage measures the copies under their own names,
which its [paths] setting can't map back: it maps folders, never file names. This folds them into src/llmproof's _harness.py,
_files.py, _programs.py, _plugin.py and _pytest_main.py, keeps only
this repository's llmproof (a project a test checked may hold an llmproof of its own), and lists every module, so one that
nothing ran counts as untested.

    python tests/coverage_copies.py [DATA_FILE]    (default: .coverage, rewritten in place)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from coverage import CoverageData

SRC = Path(__file__).resolve().parents[1] / "src" / "llmproof"
COPIES = {"llmproof_harness.py": "_harness.py", "llmproof_files.py": "_files.py", "llmproof_programs.py": "_programs.py",
          "llmproof_shapes.py": "_shapes.py",
          "llmproof_plugin.py": "_plugin.py", "llmproof_pytest.py": "_pytest_main.py"}


def fold(measured: CoverageData, src: Path = SRC) -> dict[str, set[int]]:
    """{each module of ``src``: the lines that ran}, the workspace copies' lines counted as their originals'."""
    lines: dict[str, set[int]] = {str(src / py.name): set() for py in src.glob("*.py")}
    for path in measured.measured_files():
        folder, name = os.path.split(path)
        if os.path.normcase(folder) == os.path.normcase(str(src)):
            target = str(src / name)
        elif name in COPIES and os.path.basename(folder) == "bin":
            target = str(src / COPIES[name])
        else:
            continue
        lines.setdefault(target, set()).update(measured.lines(path) or ())
    return lines


def main(data_file: str = ".coverage", src: Path = SRC) -> None:
    measured = CoverageData(basename=data_file)
    measured.read()
    lines = fold(measured, src)
    measured.erase()
    folded = CoverageData(basename=data_file)
    folded.add_lines({path: sorted(found) for path, found in lines.items()})
    folded.write()


if __name__ == "__main__":
    main(*sys.argv[1:2])
