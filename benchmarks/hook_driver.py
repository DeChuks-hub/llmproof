"""The Claude Code hook, as an agent's stop starts it, for speed.py's `agent` case.

    python benchmarks/hook_driver.py REPO BASE BUDGET [--examples N] [--max-mutants N]

It runs `llmproof hook` on REPO (checked against BASE, which the hook otherwise works out for itself) with a budget
of BUDGET seconds, and prints one line of JSON: how long the agent waited for the hook's answer, the answer, and how
long the check behind it took to the end (the hook's background check). The llmproof it runs is the one on
PYTHONPATH, as speed.py sets it.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import time
from pathlib import Path

from llmproof import hook
from llmproof.engine import Options

LIMIT = 1800.0  # seconds to wait for the background check


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("repo")
    parser.add_argument("base")
    parser.add_argument("budget", type=float)
    parser.add_argument("--examples", type=int, default=150)
    parser.add_argument("--max-mutants", type=int, default=20)
    args = parser.parse_args()
    event = json.dumps({"hook_event_name": "Stop", "cwd": args.repo, "stop_hook_active": False, "session_id": "speed"})
    said = io.StringIO()
    started = time.monotonic()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        code = hook.run(event, Options(base=args.base, budget=args.budget, examples=args.examples,
                                       max_mutants=args.max_mutants))
    waited = time.monotonic() - started
    job = hook.latest_job(Path(args.repo))
    while job is not None and not job.result.exists() and time.monotonic() - started < LIMIT:
        time.sleep(0.1)
    print(json.dumps({"waited": round(waited, 1), "answer": code, "done": round(time.monotonic() - started, 1),
                      "result": str(job.result) if job is not None else None}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
