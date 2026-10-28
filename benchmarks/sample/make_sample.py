"""Build the offline sample: a small project and three patches whose correctness is known.

    python benchmarks/sample/make_sample.py      # writes benchmarks/sample/build/
    python benchmarks/bench.py benchmarks/sample/build/cases.jsonl

The patches are the kind an AI agent writes. Each one passes the project's own tests.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"

SOURCE = '''def shipping(weight_kg: float, express: bool = False) -> float:
    """Shipping cost: 5.0 up to 2 kg, then 1.5 per extra kg; express doubles it."""
    cost = 5.0 if weight_kg <= 2 else 5.0 + (weight_kg - 2) * 1.5
    return round(cost * (2 if express else 1), 2)


def initials(name: str) -> str:
    """'Ada Lovelace' -> 'AL'."""
    return "".join(part[0].upper() for part in name.split())
'''

TESTS = '''from shop import initials, shipping


def test_shipping():
    assert shipping(1.0) == 5.0
    assert shipping(4.0) == 8.0


def test_initials():
    assert initials("Ada Lovelace") == "AL"
'''

PATCHES = {
    # The flat-rate limit moved from 2 kg to 1 kg: a 1.5 kg parcel now costs 4.25, less than the
    # flat rate. The tests weigh 1 kg and 4 kg, which cost the same either way.
    "boundary": ("buggy", "Tidy up the shipping calculation",
                 "    cost = 5.0 if weight_kg <= 2 else 5.0 + (weight_kg - 2) * 1.5\n",
                 "    cost = 5.0 if weight_kg <= 1 else 5.0 + (weight_kg - 2) * 1.5\n"),
    # Express used to double the price; now it adds 2.0, which the tests never check.
    "express": ("buggy", "Simplify express pricing",
                "    return round(cost * (2 if express else 1), 2)\n",
                "    return round(cost + (2.0 if express else 0), 2)\n"),
    # A real refactor: the same behaviour, written differently.
    "refactor": ("correct", "Refactor initials into a loop",
                 '    return "".join(part[0].upper() for part in name.split())\n',
                 '    letters = []\n    for part in name.split():\n        letters.append(part[0].upper())\n'
                 '    return "".join(letters)\n'),
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=llmproof bench", "-c", "user.email=bench@example.invalid",
                           "-c", "commit.gpgsign=false", *args], cwd=str(repo), check=True, capture_output=True,
                          text=True).stdout


def _remove(folder: Path) -> None:
    """Delete a folder holding a git repository: git marks its object files read-only, which Windows honours."""
    if not folder.exists():
        return
    for path in folder.rglob("*"):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(folder)


def main() -> None:
    _remove(BUILD)
    repo = BUILD / "project"
    repo.mkdir(parents=True)
    (repo / "shop.py").write_text(SOURCE, encoding="utf-8")
    (repo / "test_shop.py").write_text(TESTS, encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "The shop")
    base = git(repo, "rev-parse", "HEAD").strip()
    cases = []
    for name, (expected, intent, old, new) in PATCHES.items():
        (repo / "shop.py").write_text(SOURCE.replace(old, new), encoding="utf-8")
        (BUILD / f"{name}.diff").write_text(git(repo, "diff"), encoding="utf-8")
        git(repo, "checkout", "--quiet", "--", "shop.py")
        cases.append({"id": name, "repo": "project", "base": base, "patch": f"{name}.diff",
                      "expected": expected, "intent": intent})
    (BUILD / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
    print(f"wrote {len(cases)} cases to {BUILD / 'cases.jsonl'}")


if __name__ == "__main__":
    main()
