"""The speed benchmark: llmproof on llmshift at pinned commits, doing the same work every time.

    python benchmarks/speed.py edit|branch|hook|turn [--warm 3] [--label NAME] [--rev REV] [--no-corpus]

It needs a clone of llmshift (https://github.com/DeChuks-hub/llmshift) at $LLMPROOF_BENCH (default:
~/Documents/bench/llmshift) checked out at d57d29f, and a worktree of it at 9a36b94 beside it, named
llmshift-9a36b94. The cases:

- edit: one agent's edit, 9a36b94 against its parent;
- branch: the whole branch since 8efa417, at d57d29f;
- hook: the edit with the Claude Code hook's settings (150 inputs, 20 planted bugs, a 60 s budget);
- turn: the agent's next turn after the hook checked the edit: it adds benchmarks/turn/test_windows_rules.py to
  llmshift's tests, and the hook checks again. Warm, the check of the first turn runs first and isn't timed; cold,
  the second turn is checked from nothing. Each run's verdicts are compared with a full check of the same state:
  from nothing, with no budget;
- agent: the turn as the agent lives it, through `llmproof hook` and its 10 s budget (benchmarks/hook_driver.py).
  A run's time is how long the agent waited; the record adds when the check behind it, which went on in the
  background, was done.

A measurement is a cold run (no .llmproof folder), then --warm warm runs (only the map of which tests reach which
code kept, as a second run would see it), then a cold run again. Times are wall-clock seconds; the summary is the
median of the warm runs, and the two cold runs.

Every run's work is recorded: the functions checked, the inputs tried, each planted bug and its verdict, the
findings, and what was left unchecked. A run whose work differs from the first run's is marked, since a faster run
that checks less is no win. With the hook's budget the work done in time is the measure: how many of the planted
bugs got a verdict before the budget ran out. After the runs, the false-alarm corpus (tests/false_alarms) runs with
the same llmproof: a case that fails there is a false alarm.

Runs wait while Blender or ffmpeg renders, and a run that one started during is run again. They run below normal
priority. --rev times llmproof as committed at REV, so edits in progress never leak in; the default is the working
tree. The results are appended to benchmarks/speed-results.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

LLMPROOF = Path(__file__).resolve().parents[1]
BENCH = Path(os.environ.get("LLMPROOF_BENCH") or Path.home() / "Documents" / "bench" / "llmshift")
EDIT = BENCH.with_name(BENCH.name + "-9a36b94")
RESULTS = LLMPROOF / "benchmarks" / "speed-results.json"
HOOK = ["--examples", "150", "--max-mutants", "20", "--budget", "60"]  # `llmproof hook`'s defaults
CASES = {
    "edit": {"repo": EDIT, "head": "9a36b94", "base": "9a36b94~1", "args": []},
    "branch": {"repo": BENCH, "head": "d57d29f", "base": "8efa417", "args": []},
    "hook": {"repo": EDIT, "head": "9a36b94", "base": "9a36b94~1", "args": HOOK},
    "turn": {"repo": EDIT, "head": "9a36b94", "base": "9a36b94~1", "args": HOOK, "turn": True},
    # the turn as the agent lives it: `llmproof hook` with its 10 s budget; the check goes on in the background
    "agent": {"repo": EDIT, "head": "9a36b94", "base": "9a36b94~1", "args": HOOK, "turn": True, "agent": 10.0},
}
TURN_TEST = LLMPROOF / "benchmarks" / "turn" / "test_windows_rules.py"  # what the agent adds in its next turn
ADDED = "tests/test_windows_rules_turn.py"  # where it goes in llmshift, for the turn's check only
ATTEMPTS = 3  # tries per run when a render starts during it


def _git(*args: str, cwd: Path = LLMPROOF) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def _busy() -> str | None:
    """A render on this machine (the vr-promo film's Blender, then ffmpeg), which would make the times wrong."""
    if os.name != "nt":
        return None
    for image in ("blender.exe", "ffmpeg.exe"):
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"], capture_output=True, text=True)
        if image in out.stdout.lower():
            return image
    return None


class _Watch:
    """Notes, while a run goes, whether a render started."""

    def __init__(self) -> None:
        self.seen: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._look, daemon=True)
        self._thread.start()

    def _look(self) -> None:
        while self.seen is None and not self._stop.wait(10):
            self.seen = _busy()

    def stop(self) -> str | None:
        self._stop.set()
        self._thread.join()
        return self.seen


def _source(rev: str, scratch: Path) -> Path:
    """llmproof's src folder: the working tree's, or each file exactly as committed at ``rev``."""
    if not rev:
        return LLMPROOF / "src"
    for name in _git("ls-tree", "-r", "--name-only", rev, "src/llmproof").splitlines():
        dest = scratch / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(subprocess.run(["git", "-C", str(LLMPROOF), "show", f"{rev}:{name}"], capture_output=True,
                                        check=True).stdout)
    return scratch / "src"


def _prepare(repo: Path, warm: bool) -> None:
    state = repo / ".llmproof"
    if not warm:
        shutil.rmtree(state, ignore_errors=True)
    elif state.is_dir():
        for path in state.rglob("*"):
            if path.is_file() and path.name != "reach.json":
                path.unlink()


def _work(data: dict) -> dict:
    """What a run did, so that two runs doing the same work give the same."""
    stats = data.get("stats", {})
    return {"verdict": data.get("verdict"), "functions": stats.get("functions"), "inputs": stats.get("inputs"),
            "planted": sorted([p["file"], p["line"], p["op"], p["verdict"]] for p in data.get("planted", [])),
            "findings": sorted([f["kind"], f["function"], f["input"]] for f in data.get("findings", [])),
            "left out": sorted(n for n in data.get("notes", []) if "not checked" in n or "checked on" in n)}


def _check(case: dict, src: Path, scratch: Path, args: list) -> tuple[float, dict]:
    """One check of the case's repository, as it stands: its seconds, and its result."""
    out = scratch / f"result-{time.monotonic_ns()}.json"
    env = dict(os.environ, PYTHONPATH=str(src), PYTHONUTF8="1")
    argv = [sys.executable, "-m", "llmproof", "check", str(case["repo"]), "--base", case["base"],
            "--json-out", str(out), *args]
    started = time.monotonic()
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                          timeout=5400, creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    seconds = round(time.monotonic() - started, 1)
    if not out.exists():
        raise SystemExit(f"llmproof wrote no result (exit {done.returncode}):\n{done.stderr[-2000:]}")
    return seconds, json.loads(out.read_text(encoding="utf-8"))


def _hook(case: dict, src: Path) -> tuple[float, dict, float]:
    """`llmproof hook` as the agent's stop starts it (benchmarks/hook_driver.py): how long the agent waited, the
    result of the check behind it, and how long that check took to the end."""
    env = dict(os.environ, PYTHONPATH=str(src), PYTHONUTF8="1")
    argv = [sys.executable, str(LLMPROOF / "benchmarks" / "hook_driver.py"), str(case["repo"]), case["base"],
            str(case["agent"]), "--examples", HOOK[1], "--max-mutants", HOOK[3]]
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                          timeout=5400, creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    try:
        line = json.loads(done.stdout.strip().splitlines()[-1])
        data = json.loads(Path(line["result"]).read_text(encoding="utf-8"))
    except (IndexError, ValueError, TypeError, OSError):
        raise SystemExit(f"the hook wrote no result (exit {done.returncode}):\n{done.stderr[-2000:]}") from None
    return line["waited"], data, line["done"]


def _turned(case: dict):
    """The agent's next turn: the test it adds, in llmshift's tests, until the check of it is done."""
    added = case["repo"] / ADDED
    shutil.copyfile(TURN_TEST, added)
    return added


def run_once(case: dict, src: Path, warm: bool, scratch: Path) -> dict:
    for attempt in range(1, ATTEMPTS + 1):
        while _busy():
            time.sleep(30)
        _prepare(case["repo"], warm)
        added = None
        try:
            if case.get("turn"):  # a turn: warm, the check of the agent's first turn comes first (not timed)
                if warm:
                    _check(case, src, scratch, case["args"])
                added = _turned(case)
            watch = _Watch()
            if case.get("agent"):
                seconds, data, verdicts = _hook(case, src)
            else:
                (seconds, data), verdicts = _check(case, src, scratch, case["args"]), None
            render = watch.stop()
        finally:
            if added is not None:
                added.unlink(missing_ok=True)
        if render and attempt < ATTEMPTS:
            print(f"  {render} started during the run: running it again", flush=True)
            continue
        planted = data.get("planted", [])
        return {"seconds": seconds, "warm": warm, "disturbed by": render, "phases": data["stats"].get("phases", {}),
                "planted": len(planted), "with a verdict": sum(1 for p in planted if p["verdict"] != "unchecked"),
                "work": _work(data), **({"check done after": verdicts} if verdicts is not None else {})}
    raise AssertionError("unreachable")


def reference(case: dict, src: Path, scratch: Path) -> dict:
    """The turn's work as a full check gives it: from nothing, with no budget, every planted bug decided."""
    _prepare(case["repo"], warm=False)
    added = _turned(case)
    args = list(case["args"])
    if "--budget" in args:  # the flag and its value
        del args[args.index("--budget"):args.index("--budget") + 2]
    try:
        _, data = _check(case, src, scratch, args)
    finally:
        added.unlink(missing_ok=True)
    return _work(data)


def false_alarms(src: Path) -> dict:
    """K2: the false-alarm corpus, with the same llmproof. Each failing case is a false alarm (or an error)."""
    # pytest splits the value the way a shell would, so a Windows path's backslashes would go: forward slashes.
    # The project's own addopts already say -q, and -qq prints no summary to count from.
    done = subprocess.run([sys.executable, "-m", "pytest", "tests/test_false_alarms.py", "-o", "addopts=", "-q",
                           "-p", "no:randomly", "-p", "no:cacheprovider", "-o", f"pythonpath={src.as_posix()}",
                           "-k", "stays_fixed"],
                          cwd=LLMPROOF, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=dict(os.environ, PYTHONUTF8="1"), timeout=3600,
                          creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    counts = {word: int(n) for n, word in re.findall(r"(\d+) (passed|failed|error)", done.stdout)}
    return {"cases": counts.get("passed", 0) + counts.get("failed", 0) + counts.get("error", 0),
            "false alarms": counts.get("failed", 0) + counts.get("error", 0), "exit": done.returncode}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("case", choices=sorted(CASES))
    parser.add_argument("--warm", type=int, default=3, help="warm runs between the two cold ones (default: 3)")
    parser.add_argument("--label", default="", help="a name for this measurement in the results")
    parser.add_argument("--rev", default="", help="time llmproof as committed at REV (default: the working tree)")
    parser.add_argument("--no-corpus", action="store_true", help="skip the false-alarm corpus")
    args = parser.parse_args(argv)
    case = CASES[args.case]
    head = _git("rev-parse", "--short", "HEAD", cwd=case["repo"])
    if head != case["head"]:
        raise SystemExit(f"{case['repo']} is at {head}, not {case['head']}: the benchmark is pinned to it")
    llmproof = (_git("rev-parse", "--short", args.rev) if args.rev
                else _git("rev-parse", "--short", "HEAD") + ("+edits" if _git("status", "--porcelain", "src") else ""))
    with tempfile.TemporaryDirectory(prefix="llmproof-speed-") as folder:
        scratch = Path(folder)
        src = _source(args.rev, scratch)
        runs = []
        for warm in [False] + [True] * args.warm + [False]:
            runs.append(run_once(case, src, warm, scratch))
            print(f"  {'warm' if warm else 'cold'}: {runs[-1]['seconds']}s", flush=True)
        full = reference(case, src, scratch) if case.get("turn") else None
        corpus = None if args.no_corpus else false_alarms(src)
    for r in runs:
        r["same work"] = r["work"] == runs[0]["work"]
        if full is not None:  # a turn's planted bugs, each with the verdict a full check gives it
            r["same verdicts as a full check"] = r["work"]["planted"] == full["planted"]
    warm_times = [r["seconds"] for r in runs if r["warm"]]
    record = {
        "case": args.case, "label": args.label, "llmproof": llmproof, "llmshift": case["head"],
        "when": time.strftime("%Y-%m-%d %H:%M"), "cpus": os.cpu_count(),
        "cold first": runs[0]["seconds"], "warm median": statistics.median(warm_times) if warm_times else None,
        "cold last": runs[-1]["seconds"], "warm": warm_times,
        "same work in every run": all(r["same work"] for r in runs),
        "planted bugs with a verdict": [f"{r['with a verdict']}/{r['planted']}" for r in runs],
        "false-alarm corpus": corpus, "runs": runs,
    }
    if full is not None:
        record["full check"] = full
        record["same verdicts as a full check"] = [r["same verdicts as a full check"] for r in runs]
    if case.get("agent"):  # the agent's wait is "seconds"; the check behind it went on until this
        done = [r["check done after"] for r in runs if r["warm"]]
        record["check done: warm median"] = statistics.median(done) if done else None
        record["check done: cold"] = [runs[0]["check done after"], runs[-1]["check done after"]]
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else []
    results.append(record)
    RESULTS.write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    first = runs[0]["work"]
    print(f"{args.case}, llmproof {llmproof}: cold {record['cold first']}s, warm median {record['warm median']}s "
          f"{warm_times}, cold again {record['cold last']}s")
    print(f"  work: {first['functions']} functions, {first['inputs']} inputs, {runs[0]['planted']} planted bugs "
          f"({', '.join(record['planted bugs with a verdict'])} with a verdict), {len(first['findings'])} findings; "
          f"same in every run: {record['same work in every run']}")
    if full is not None:
        print(f"  the same verdicts as a full check, run by run: {record['same verdicts as a full check']}")
    if case.get("agent"):
        print(f"  the agent waited the times above; the check behind them was done after a warm median of "
              f"{record['check done: warm median']}s, cold {record['check done: cold']}")
    if corpus:
        print(f"  false-alarm corpus: {corpus['false alarms']} false alarms in {corpus['cases']} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
