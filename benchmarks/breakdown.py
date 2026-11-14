"""Where a check's time goes: every process llmproof starts, and its own costs in between.

    python benchmarks/breakdown.py edit|hook|turn [--rev REV] [--cold] [--out FILE]

It runs one check of a speed.py case (see speed.py for the llmshift clone it needs) in this process, warm by default
(only the map of which tests reach which code kept; for a turn, the check of the agent's first turn before it, as
speed.py's warm turn has it, and not recorded), and records every process llmproof starts: the phase it starts
in, its kind, its seconds, its exit, and for a pytest run the tests it ran and their seconds as pytest timed them.
The rest of a process's time is outside the tests: starting, imports, collection, exit, and removing its temporary
folder. It also times job objects, stopping runs, removing folders, the workspace and the old version's export. The
table goes to the terminal, and everything it was made from to --out (default: breakdown.json).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import speed  # noqa: E402

PHASE = ["(none)"]  # the phase the check is in now, innermost last
_lock = threading.Lock()


def _instrument(engine, sandbox) -> tuple[list, dict]:
    processes: list = []
    timers: dict = {}
    real_clock = engine._Clock.__call__

    def clock(self, name):
        inner = real_clock(self, name)

        class Phase:
            def __enter__(self_):
                PHASE.append(name)
                return inner.__enter__()

            def __exit__(self_, *exc):
                PHASE.pop()
                return inner.__exit__(*exc)
        return Phase()

    engine._Clock.__call__ = clock

    def timed(owner, name: str, label: str) -> None:
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            started = time.monotonic()
            try:
                return real(*args, **kwargs)
            finally:
                spent = time.monotonic() - started
                with _lock:
                    t = timers.setdefault(label, {"calls": 0, "seconds": 0.0, "by phase": {}})
                    t["calls"] += 1
                    t["seconds"] += spent
                    t["by phase"][PHASE[-1]] = round(t["by phase"].get(PHASE[-1], 0.0) + spent, 3)
        setattr(owner, name, wrapper)

    real_run = sandbox.run

    def run(cmd, cwd, env, timeout):
        kind, phase, record = _kind(cmd, env), PHASE[-1], None
        if "pytest" in cmd and not env.get("LLMPROOF_OUTCOMES"):  # pytest's own timing of each test
            record = Path(env["LLMPROOF_TMP"]).parent / f"breakdown-{time.monotonic_ns()}.json"
            env = dict(env, LLMPROOF_OUTCOMES=str(record))
        elif env.get("LLMPROOF_OUTCOMES"):
            record = Path(env["LLMPROOF_OUTCOMES"])
        started = time.monotonic()
        out = real_run(cmd, cwd, env, timeout)
        entry = {"phase": phase, "kind": kind, "seconds": round(time.monotonic() - started, 3), "code": out.code,
                 "timed out": out.timed_out}
        if kind == "shared session":
            job = json.loads(Path(env["LLMPROOF_SWITCH"]).read_text(encoding="utf-8"))
            entry["bugs"] = len(job["runs"])
            try:
                entry["verdicts"] = json.loads(Path(job["progress"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entry["verdicts"] = {}
        if record is not None and record.exists():
            tests = json.loads(record.read_text(encoding="utf-8")).get("tests", {})
            entry["tests"] = len(tests)
            entry["test seconds"] = round(sum(t.get("seconds", 0.0) for t in tests.values()), 3)
            # pytest writes the record as its session ends: what comes after is exit, and removing the run's folder
            entry["after the session"] = round(time.time() - record.stat().st_mtime, 3)
        with _lock:
            processes.append(entry)
        return out

    sandbox.run = run
    timed(sandbox, "_windows_job", "job objects: create and assign")
    timed(sandbox, "_stop", "stopping runs")
    timed(sandbox, "remove_tree", "removing folders (each run's temporary folder, and others)")
    timed(sandbox, "_remove_workspace", "removing the workspace")
    timed(sandbox.Workspace, "__init__", "making the workspace")
    timed(engine._Run, "_export_base", "exporting the old version")
    return processes, timers


def _kind(cmd, env) -> str:
    if len(cmd) > 1 and str(cmd[1]).endswith("llmproof_harness.py"):
        try:
            job = json.loads(Path(cmd[2]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            job = {}
        return "harness, with a planted bug" if job.get("override") else "harness"
    if "pytest" not in cmd:
        return Path(str(cmd[0])).name
    if env.get("LLMPROOF_TRACE"):
        return "your tests, recording lines"
    if env.get("LLMPROOF_SWITCH"):
        return "shared session"
    if env.get("LLMPROOF_MUTANT"):
        return "a planted bug's own run" if "-x" in cmd else "your tests on the old code"
    return "a proof's test"


def table(data: dict) -> str:
    procs = data["processes"]
    lines = [f"{data['case']}, llmproof {data['llmproof']}, {'cold' if data['cold'] else 'warm'}: {data['seconds']} s "
             f"on {data['cpus']} CPUs, {len(procs)} processes, {len(data['findings'])} findings",
             "phases: " + ", ".join(f"{k} {v} s" for k, v in data["phases"].items()), "",
             "| phase | process | count | process-seconds | median | tests | test seconds | outside the tests |",
             "|---|---|---|---|---|---|---|---|"]
    groups: dict = defaultdict(list)
    for p in procs:
        groups[(p["phase"], p["kind"])].append(p)
    for (phase, kind), items in groups.items():
        known = [p for p in items if "test seconds" in p]
        outside = sum(p["seconds"] - p["test seconds"] for p in known)
        lines.append(f"| {phase} | {kind} | {len(items)} | {sum(p['seconds'] for p in items):.1f} | "
                     f"{statistics.median(p['seconds'] for p in items):.1f} | "
                     f"{sum(p['tests'] for p in known) if known else '-'} | "
                     f"{sum(p['test seconds'] for p in known):.1f} | "
                     f"{f'{outside:.1f} ({outside / len(known):.1f} each)' if known else '-'} |")
    sessions = [p for p in procs if p["kind"] == "shared session"]
    if sessions:
        lines += ["", "shared sessions: " + "; ".join(
            f"{p['seconds']:.1f} s for {p['bugs']} bugs ({sum(1 for v in p['verdicts'].values() if v == 'killed')} caught)"
            for p in sessions)]
    lines += ["", "llmproof's own costs:"] + [f"- {label}: {t['calls']} calls, {t['seconds']:.2f} s" for label, t in
                                               data["timers"].items()]
    phase = [p for p in procs if p["phase"] == "planted bugs"]
    if phase:
        busy = sum(p["seconds"] for p in phase)
        lines.append(f"\nplanted bugs: {data['phases'].get('planted bugs', 0)} s, {busy:.1f} process-seconds: "
                     f"{busy / max(data['phases'].get('planted bugs', 1), 1):.1f} processes running at once on average")
    verdicts: dict = defaultdict(int)
    for p in data["planted"]:
        verdicts[p["verdict"]] += 1
    lines.append("planted bugs' verdicts: " + ", ".join(f"{n} {v}" for v, n in verdicts.items()))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("case", choices=["edit", "hook", "turn"])
    parser.add_argument("--rev", default="", help="profile llmproof as committed at REV (default: the working tree)")
    parser.add_argument("--cold", action="store_true", help="start without the .llmproof folder")
    parser.add_argument("--full", action="store_true",
                        help="no budget: every planted bug decided, as speed.py's full check and the hook's background "
                             "check have it")
    parser.add_argument("--out", default="breakdown.json", help="where the measurements go (default: breakdown.json)")
    args = parser.parse_args(argv)
    case = speed.CASES[args.case]
    with tempfile.TemporaryDirectory(prefix="llmproof-breakdown-") as folder:
        src = speed._source(args.rev, Path(folder))
        sys.path.insert(0, str(src))
        from llmproof import engine, sandbox  # the version being profiled

        processes, timers = _instrument(engine, sandbox)
        state = case["repo"] / ".llmproof"
        if args.cold:
            shutil.rmtree(state, ignore_errors=True)
        else:
            speed._prepare(case["repo"], warm=True)
        options = engine.Options(path=str(case["repo"]), base=case["base"])
        for flag, value in zip(case["args"][::2], case["args"][1::2]):
            name = flag.lstrip("-").replace("-", "_")
            setattr(options, name, type(getattr(options, name))(value))
        if args.full:
            options.budget = 0.0
        added = None
        try:
            if case.get("turn"):  # the agent's next turn: warm, its first turn's check comes first, unrecorded
                if not args.cold:
                    engine.check(dataclasses.replace(options), say=lambda message: None)
                    processes.clear()
                    timers.clear()
                added = speed._turned(case)
            started = time.monotonic()
            result = engine.check(options, say=lambda message: None)
        finally:
            if added is not None:
                added.unlink(missing_ok=True)
        data = {"case": args.case, "llmproof": args.rev or "working tree", "cold": args.cold,
                "seconds": round(time.monotonic() - started, 1), "cpus": os.cpu_count(),
                "phases": result.stats.phases, "planted": result.planted, "timers": timers, "processes": processes,
                "findings": [[f.kind, f.function, f.call] for f in result.findings]}
    Path(args.out).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(table(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
