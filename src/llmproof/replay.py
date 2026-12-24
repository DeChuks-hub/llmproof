"""``llmproof replay``: run earlier findings' tests again, against your code as it is now.

llmproof keeps every finding it proves, with the input that broke the code, in
.llmproof/session.sqlite. The next check tries those inputs first, so a bug found once is found again
however the other inputs change. ``llmproof replay`` runs their tests again and says which bugs are
still there and which are gone. It replays the findings whose test fails on the code that has the
bug (a behaviour change, a broken law, a crash, a wrong return type); the others are tests to keep
(``llmproof keep``).
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import gitdiff, render, sandbox
from . import session as session_mod

REPLAYABLE = ("caller", "changed", "law", "crash", "contract")


@dataclass
class Replayed:
    function: str
    title: str
    test_file: str  # where llmproof wrote it again, relative to the repository
    status: str  # "still fails", "passes now" or "did not run"
    finding: str  # the finding's id, for asking about it again


def _matches(which: str, entry: dict) -> bool:
    f = entry["finding"]
    stem = Path(f.get("test_file", "")).stem
    return (which in (stem, stem + ".py", entry["function"], entry["function"].rpartition(".")[2])
            or (len(which) >= 6 and entry["id"].startswith(which)))


def _clear(folder: Path) -> None:
    for path in folder.glob("*.py"):
        try:
            if render.MARKER in path.read_text(encoding="utf-8")[:300] or path.name == "conftest.py":
                path.unlink()
        except (OSError, UnicodeDecodeError):
            continue


def replay(root: Path, which=(), out: str = ".llmproof", python: str | None = None) -> tuple[list[Replayed], str | None]:
    """The remembered findings matching ``which`` (all, if empty), each test run again: (results, problem)."""
    if gitdiff.tracked(root, out):
        return [], f"git tracks files in {out}/, so llmproof does not trust the findings remembered there"
    try:
        entries = session_mod.past(root / out / "session.sqlite")
    except (sqlite3.Error, ValueError) as exc:
        return [], f"could not read the findings remembered in {out}/session.sqlite: {exc}"
    chosen = [e for e in entries if e["kind"] in REPLAYABLE and e["finding"].get("test_source")
              and (not which or any(_matches(w, e) for w in which))]
    if not chosen:
        if which:
            return [], "no remembered finding matches " + ", ".join(which)
        return [], "llmproof remembers no finding to replay here yet: llmproof check keeps each one it proves"
    folder = root / out / "replay"
    folder.mkdir(parents=True, exist_ok=True)
    _clear(folder)
    (folder / "conftest.py").write_text(
        render.conftest(os.path.relpath(root, folder), sorted({e["import_root"] for e in chosen})), encoding="utf-8")
    files: dict[str, dict] = {}
    for entry in chosen:
        stem = Path(entry["finding"].get("test_file") or "test_finding").stem
        path, n = folder / f"{stem}.py", 2
        while path.relative_to(root).as_posix() in files:  # two findings of one name, from different runs
            path, n = folder / f"{stem}_{n}.py", n + 1
        path.write_text(entry["finding"]["test_source"], encoding="utf-8")
        if render.asks(entry["finding"]["test_source"]):
            (folder / render.PROGRAMS).write_text(render.programs(), encoding="utf-8")
        files[path.relative_to(root).as_posix()] = entry
    ws = sandbox.Workspace()
    try:
        record = ws.file("outcomes")
        home = ws.home(root, sorted({e["import_root"] for e in chosen}), gitdiff.kept_secrets(root))
        cmd = [sandbox.find_python(root, python), "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:randomly",
               "-p", "no:cacheprovider", "-c", str(ws.dir / "pytest.ini"), "--rootdir", str(root),
               "--confcutdir", str(folder), *[str(root / rel) for rel in files]]
        sandbox.run(cmd, ws.scratch(), ws.env({"LLMPROOF_OUTCOMES": str(record), "LLMPROOF_NO_NETWORK": "1",
                                               "LLMPROOF_HOME": str(ws.file("home", home))}), 60 + 15 * len(files))
        try:
            tests = json.loads(record.read_text(encoding="utf-8"))["tests"]
        except (OSError, ValueError, KeyError):
            tests = {}
    finally:
        ws.cleanup()
    results = []
    for rel, entry in files.items():
        ran = [t for nodeid, t in tests.items() if nodeid.split("::")[0] == rel]
        mine = [t["outcome"] for t in ran]
        status = "still fails" if "failed" in mine else "passes now" if mine and set(mine) == {"passed"} else "did not run"
        changes, inner = sorted({name for t in ran for name in t.get("wrote", ())}), "".join(t.get("folder", "") for t in ran[:1])
        if changes or inner:  # an earlier version's, which didn't say so: run by hand, it leaves your files as they are too
            path = root / rel
            path.write_text(render.with_constants(path.read_text(encoding="utf-8"), changes, inner), encoding="utf-8")
        f = entry["finding"]
        results.append(Replayed(entry["function"], f.get("title", entry["kind"]), rel, status, entry["id"]))
    return results, None


def text(results: list[Replayed]) -> str:
    """The replay as people read it: one line per finding, then what it means."""
    width = max(len(r.test_file) for r in results)
    lines = [f"llmproof replay: {len(results)} earlier finding{'s' if len(results) != 1 else ''}, "
             "run again on your code as it is now", ""]
    lines += [f"  {r.status.ljust(11)}  {r.test_file.ljust(width)}  {r.title}: {r.function}" for r in results]
    still = sum(r.status == "still fails" for r in results)
    gone = sum(r.status == "passes now" for r in results)
    lines.append("")
    if still:
        lines.append(f"{still} still fail{'s' if still == 1 else ''}: what {'it' if still == 1 else 'they'} found "
                     f"is still there. Run one with: python -m pytest "
                     f"{next(r.test_file for r in results if r.status == 'still fails')}")
    if gone:
        lines.append(f"{gone} pass{'es' if gone == 1 else ''} now: what {'it' if gone == 1 else 'they'} found is gone.")
    return "\n".join(lines) + "\n"
