"""A check that picks up where the last one stopped, kept in .llmproof/session.sqlite.

A branch with more changed functions than one run checks (--max-functions), or a run that --budget
stopped early, leaves the rest for the next run. That run checks only what is left and reports
everything found so far. A session belongs to one state of your code: change a changed file, a
test, the base or an option that changes results, and the next run starts a new session.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA = "1"
# Options that change what a check finds. The rest (--budget, --jobs, --max-functions, where the
# report goes) change only how much is checked at once, or how fast, so a session survives them.
RESULT_OPTIONS = ("python", "examples", "seed", "mutants", "max_mutants", "mutants_per_function", "intent",
                  "shrink", "call_timeout", "function_budget", "tests", "suite_timeout", "memory_mb")


def key(version: str, base_sha: str, state: str, options) -> str:
    """Which session a run belongs to: llmproof's version, the base, your files, the options above."""
    chosen = {name: getattr(options, name, None) for name in RESULT_OPTIONS}
    text = json.dumps([version, base_sha, state, chosen], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Session:
    """The functions checked so far in one session, with what was found in them."""

    def __init__(self, path: Path, key: str):
        self.path, self.key = path, key
        self.done: dict[str, dict] = {}  # function -> {"findings": [...], "intended": [...]}
        self.runs: list[dict] = []  # the stats of each earlier run in this session
        with self._db() as db:
            db.execute("DELETE FROM done WHERE session != ?", (key,))  # one session at a time
            db.execute("DELETE FROM runs WHERE session != ?", (key,))
            for name, findings, intended in db.execute(
                    "SELECT function, findings, intended FROM done WHERE session = ?", (key,)):
                self.done[name] = {"findings": json.loads(findings), "intended": json.loads(intended)}
            self.runs = [json.loads(stats) for (stats,) in
                         db.execute("SELECT stats FROM runs WHERE session = ? ORDER BY at", (key,))]

    @contextlib.contextmanager
    def _db(self):
        """One transaction, on a connection closed afterwards: Windows can't remove a file left open."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS done (session TEXT, function TEXT, findings TEXT, "
                           "intended TEXT, PRIMARY KEY (session, function))")
                db.execute("CREATE TABLE IF NOT EXISTS runs (session TEXT, at REAL, stats TEXT)")
                found = db.execute("SELECT value FROM meta WHERE name = 'schema'").fetchone()
                if found is None or found[0] != SCHEMA:  # written by another version of llmproof: start over
                    db.execute("DELETE FROM done")
                    db.execute("DELETE FROM runs")
                    db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (SCHEMA,))
                yield db
        finally:
            db.close()

    def record(self, functions: list[str], findings: list, intended: list, stats) -> None:
        """Remember ``functions`` as checked, with the findings and asked-for changes in them, and the run."""
        with self._db() as db:
            for name in functions:
                mine = [dataclasses.asdict(f) for f in findings if f.function == name]
                theirs = [i for i in intended if i.get("function") == name]
                db.execute("INSERT OR REPLACE INTO done VALUES (?, ?, ?, ?)",
                           (self.key, name, json.dumps(mine), json.dumps(theirs)))
                self.done[name] = {"findings": mine, "intended": theirs}
            db.execute("INSERT INTO runs VALUES (?, ?, ?)", (self.key, time.time(), json.dumps(dataclasses.asdict(stats))))
