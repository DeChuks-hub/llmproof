"""The public benchmark: llmproof on SWE-bench patches that pass the official tests but are wrong.

PatchDiff ("Are 'Solved Issues' in SWE-bench Really Solved Correctly?", Wang et al., 2025) ran
three agents' plausible patches, the ones SWE-bench Verified counts as solved, against all of
their projects' developer tests and against differential tests. Its released results say which of
those patches are wrong. This script takes a sample of them, each with its accepted fix as the
correct case, and runs llmproof on both in SWE-bench's own containers.

    python swebench.py fetch DIR                 the published results and the dataset (cloud only)
    python swebench.py explore DIR               print what the results hold
    python swebench.py select DIR --count N      choose the patches: pilot.json on stdout
    python swebench.py matrix PILOT              the GitHub Actions matrix for them
    python swebench.py check ID PILOT BUNDLE OUT run llmproof on one patch and its fix (needs Docker)
    python swebench.py summary DIR               the table, from every check's result.json

Only the standard library: it runs on a fresh machine before anything is installed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

PATCHDIFF = "https://zenodo.org/records/17074796/files/PatchDiff_0908.7z?download=1"
PREDS = "https://raw.githubusercontent.com/ZJU-CTAG/PatchDiff/main/data/tool_results/{tool}/all_preds.jsonl"
TOOLS = ("20241029_OpenHands-CodeAct-2.1-sonnet-20241022_verified",
         "20241221_codestory_midwit_claude-3-5-sonnet_swe-search", "20250110_learn_by_interact_claude3.5")
ROWS = ("https://datasets-server.huggingface.co/rows?dataset=princeton-nlp%2FSWE-bench_Verified&config=default"
        "&split=test&offset={offset}&length=100")


def _get(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=300) as response, open(dest, "wb") as fh:  # noqa: S310 (fixed URLs)
        while chunk := response.read(1 << 20):
            fh.write(chunk)
    return dest


def fetch(folder: Path) -> None:
    """PatchDiff's released results, the three agents' patches, and SWE-bench Verified."""
    archive = _get(PATCHDIFF, folder / "patchdiff.7z")
    subprocess.run(["7z", "x", "-y", f"-o{folder / 'patchdiff'}", str(archive)], check=True,
                   stdout=subprocess.DEVNULL)
    for tool in TOOLS:
        _get(PREDS.format(tool=tool), folder / "preds" / f"{tool}.jsonl")
    rows = []
    for offset in range(0, 500, 100):
        with urllib.request.urlopen(ROWS.format(offset=offset), timeout=120) as response:  # noqa: S310
            rows += [r["row"] for r in json.load(response)["rows"]]
    (folder / "verified.json").write_text(json.dumps(rows), encoding="utf-8")
    print(f"fetched {len(rows)} SWE-bench Verified instances and the PatchDiff results")


def explore(folder: Path) -> None:
    """What the released results hold: the folders, and the start of every small text file."""
    base = folder / "patchdiff"
    for path in sorted(base.rglob("*")):
        depth = len(path.relative_to(base).parts)
        if path.is_dir() and depth <= 4:
            files = sum(1 for p in path.iterdir() if p.is_file())
            print(f"{'  ' * depth}{path.name}/  ({files} files)")
    shown = 0
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.suffix in (".json", ".jsonl", ".csv", ".txt", ".md") and shown < 40:
            shown += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            print(f"\n=== {path.relative_to(base)} ({path.stat().st_size} bytes)\n{text[:600]}")


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "fetch":
        fetch(Path(rest[0]))
    elif command == "explore":
        explore(Path(rest[0]))
    else:
        sys.exit(f"unknown command {command!r}")
