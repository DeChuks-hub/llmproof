"""Benchmark llmproof on patches whose correctness is known.

    python benchmarks/bench.py CASES.jsonl [--out results.jsonl] [--work DIR] [--timeout 900]

Each line of CASES.jsonl is one patch:

    {"id": "shop-1", "repo": "https://github.com/owner/project", "base": "<commit>",
     "patch": "patches/shop-1.diff", "expected": "buggy", "intent": "what the patch was for",
     "python": "/path/to/python-with-the-project's-dependencies", "tests": ["tests/test_shop.py"]}

``repo`` is a git URL or a local folder, ``patch`` a diff file (relative to CASES.jsonl), and
``expected`` is "buggy" (the patch passes its tests but is wrong) or "correct". ``intent``,
``python`` and ``tests`` are optional. For each case the runner clones the repository into a
work folder, checks out ``base``, applies the patch without committing, and runs
``llmproof check --json``. The summary counts what llmproof caught, what it missed, its false
alarms on correct patches, and the time per patch.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _run(cmd, cwd=None, timeout=600, env=None):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return None


def prepare(case: dict, cases_dir: Path, work: Path) -> Path:
    """A fresh checkout of the case's base commit with its patch applied (and not committed)."""
    target = work / case["id"]
    if not target.exists():
        source = case["repo"]
        local = (cases_dir / source) if not source.startswith(("http://", "https://", "git@")) else None
        done = _run(["git", "clone", "--quiet", "--no-hardlinks", str(local or source), str(target)], timeout=900)
        if done is None or done.returncode != 0:
            raise RuntimeError(f"could not clone {source}")
    for cmd in (["git", "checkout", "--quiet", "--force", case["base"]], ["git", "clean", "--quiet", "-fdx"]):
        done = _run(cmd, cwd=target)
        if done is None or done.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} failed: {(done.stderr if done else 'timeout').strip()}")
    patch = (cases_dir / case["patch"]).resolve()
    done = _run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=target)
    if done is None or done.returncode != 0:
        raise RuntimeError(f"the patch does not apply: {(done.stderr if done else 'timeout').strip()}")
    return target


def check(case: dict, repo: Path, timeout: float) -> dict:
    cmd = [sys.executable, "-m", "llmproof", "check", str(repo), "--json", "--quiet", "--base", "HEAD"]
    if case.get("intent"):
        cmd += ["--intent", case["intent"]]
    if case.get("python"):
        cmd += ["--python", case["python"]]
    if case.get("tests"):
        cmd += ["--tests", *case["tests"]]
    started = time.monotonic()
    done = _run(cmd, timeout=timeout, env=dict(os.environ, PYTHONUTF8="1"))
    seconds = round(time.monotonic() - started, 1)
    if done is None:
        return {"verdict": "timeout", "seconds": seconds}
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return {"verdict": "error", "seconds": seconds, "detail": (done.stderr or done.stdout)[-800:]}
    return {"verdict": data["verdict"], "seconds": seconds, "kinds": sorted({f["kind"] for f in data["findings"]}),
            "findings": len(data["findings"]), "notes": data["notes"][:5]}


def summarize(results: list[dict]) -> str:
    buggy = [r for r in results if r["expected"] == "buggy"]
    correct = [r for r in results if r["expected"] == "correct"]
    caught = sum(r["verdict"] == "proven" for r in buggy)
    alarms = sum(r["verdict"] == "proven" for r in correct)
    stopped = sum(r["verdict"] not in ("proven", "held") for r in results)
    times = [r["seconds"] for r in results if "seconds" in r]
    lines = [f"cases: {len(results)} ({len(buggy)} buggy, {len(correct)} correct, {stopped} did not finish)",
             f"buggy patches proven wrong: {caught} of {len(buggy)}",
             f"false alarms on correct patches: {alarms} of {len(correct)}"]
    if times:
        lines.append(f"time per patch: median {statistics.median(times):.1f}s, slowest {max(times):.1f}s")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark llmproof on patches whose correctness is known.")
    parser.add_argument("cases", help="JSON-lines file, one case per line")
    parser.add_argument("--out", default="results.jsonl", help="where to write one result per case")
    parser.add_argument("--work", help="folder for the checkouts (default: a temporary folder)")
    parser.add_argument("--timeout", type=float, default=900, help="seconds allowed per case (default: 900)")
    args = parser.parse_args(argv)
    cases_path = Path(args.cases).resolve()
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    work = Path(args.work or tempfile.mkdtemp(prefix="llmproof-bench-")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    results = []
    for case in cases:
        record = {"id": case["id"], "expected": case["expected"]}
        try:
            record.update(check(case, prepare(case, cases_path.parent, work), args.timeout))
        except RuntimeError as exc:
            record.update(verdict="error", detail=str(exc))
        results.append(record)
        print(json.dumps(record), flush=True)
    Path(args.out).write_text("".join(json.dumps(r) + "\n" for r in results), encoding="utf-8")
    print(summarize(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
