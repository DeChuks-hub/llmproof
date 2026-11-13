"""C7: llmproof doesn't quietly start doing more work.

Wall time on shared CI machines varies by more than any slowdown worth catching, so this counts the work instead,
on a fixed project with one worker (so nothing depends on how fast the machine is): the processes a check starts,
the pytest runs among them and the tests they run, the harness runs, and the copies it makes of the project. A count
more than 20% above its record fails. So does a change in what the check finds, since a count means something only
for the same work: if a fix makes a count go down, or the work change on purpose, record the new numbers here.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

from llmproof import engine, sandbox
from llmproof.engine import Options, check

PRICE_TEST = "from calc import price\n\n\ndef test_price():\n    assert price(2, 1) == 2\n"
PRICE_OLD = "def price(cost: int, n: int) -> int:\n    return cost * n\n"
PRICE_NEW = ("def price(cost: int, n: int) -> int:\n    if n >= 10 and cost > 0:\n        return cost * n - n\n"
             "    return cost * n\n")
# Recorded on 13 November 2026, with llmproof at 904b38a, on Windows with Python 3.13.
WORK = {"verdict": "proven", "findings": [["changed", "price(3, 10)"], ["weak-tests", "price(3, 9)"]],
        "planted": {"caught": 2, "changes nothing": 3, "survived": 6}}
RECORDED = {"processes": 14, "pytest runs": 9, "tests run": 11, "harness runs": 4, "workspaces": 1,
            "copies of the old version": 1}


def _counting(monkeypatch) -> Counter:
    counts: Counter = Counter()
    real_run = sandbox.run

    def run(cmd, cwd, env, timeout):
        counts["processes"] += 1
        if len(cmd) > 1 and str(cmd[1]).endswith("llmproof_harness.py"):
            counts["harness runs"] += 1
        if "pytest" not in cmd:
            return real_run(cmd, cwd, env, timeout)
        counts["pytest runs"] += 1
        record = env.get("LLMPROOF_OUTCOMES")
        if not record:  # the plugin writes down each test it ran
            record = str(Path(env["LLMPROOF_TMP"]).parent / f"counted-{counts['pytest runs']}.json")
            env = dict(env, LLMPROOF_OUTCOMES=record)
        out = real_run(cmd, cwd, env, timeout)
        try:
            counts["tests run"] += len(json.loads(Path(record).read_text(encoding="utf-8"))["tests"])
        except (OSError, ValueError, KeyError):
            pass  # a run that ended before writing it down (a planted bug that hung a test)
        return out

    monkeypatch.setattr(sandbox, "run", run)
    workspace, export = sandbox.Workspace.__init__, engine._Run._export_base

    def made(self, *args, **kwargs):
        counts["workspaces"] += 1
        return workspace(self, *args, **kwargs)

    def copied(self, *args, **kwargs):
        counts["copies of the old version"] += 1
        return export(self, *args, **kwargs)

    monkeypatch.setattr(sandbox.Workspace, "__init__", made)
    monkeypatch.setattr(engine._Run, "_export_base", copied)
    return counts


def test_a_check_does_no_more_work_than_its_record(make_repo, monkeypatch):
    counts = _counting(monkeypatch)
    repo = make_repo({"calc.py": PRICE_OLD, "test_calc.py": PRICE_TEST}, {"calc.py": PRICE_NEW})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, session=False))
    work = {"verdict": result.verdict, "findings": sorted([f.kind, f.call] for f in result.findings),
            "planted": dict(sorted(Counter(p["verdict"] for p in result.planted).items()))}
    assert work == WORK, f"the check did different work; if that is meant, record it: {work}, {dict(counts)}"
    over = {name: (counts[name], recorded) for name, recorded in RECORDED.items()
            if counts[name] > math.floor(recorded * 1.2)}
    assert not over, f"more work than recorded (now, recorded): {over}; all counts now: {dict(counts)}"
