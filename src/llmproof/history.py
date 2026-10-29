"""The score: what llmproof caught over time, and how much of it got fixed.

Every check appends one line to ``.llmproof/history.jsonl``. A finding that was there in one run
and is gone in a later run of the same function counts as fixed. ``llmproof stats`` reads it all:

    llmproof caught 11 bugs in the last 7 days; 9 of them are fixed.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

FILE = "history.jsonl"


def plural(n: int, word: str) -> str:
    return f"{n} {word if n == 1 else word + 's'}"
KEEP = 5000  # lines; older ones are dropped


def fingerprint(f) -> str:
    """Which finding this is, across runs: its kind, function and input."""
    return hashlib.sha256(f"{f.kind}|{f.function}|{f.call}".encode("utf-8")).hexdigest()[:16]


def record(root: Path, out: str, result, now: float | None = None) -> None:
    """Append this run to the history. A history that cannot be written only costs the score."""
    if result.stopped or not result.changed:
        return
    entry = {"time": round(now if now is not None else time.time()), "verdict": result.verdict,
             "checked": sorted(result.changed),
             "findings": [{"id": fingerprint(f), "kind": f.kind, "function": f.function} for f in result.findings]}
    path = Path(root) / out / FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines = (lines + [json.dumps(entry)])[-KEEP:]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def summary(root: Path, out: str = ".llmproof", days: float = 7, now: float | None = None) -> str:
    """'llmproof caught 11 bugs in the last 7 days; 9 of them are fixed.' and the runs behind it."""
    path = Path(root) / out / FILE
    try:
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        entries = []
    since = (now if now is not None else time.time()) - days * 86400
    entries = [e for e in entries if isinstance(e, dict) and e.get("time", 0) >= since]
    if not entries:
        return f"llmproof has no checks recorded in the last {days:g} days."
    first_seen: dict[str, dict] = {}
    fixed: set[str] = set()
    for entry in entries:
        present = {f["id"] for f in entry.get("findings", [])}
        for f in entry.get("findings", []):
            first_seen.setdefault(f["id"], f)
            fixed.discard(f["id"])  # it came back
        for fid, f in first_seen.items():
            if fid not in present and f["function"] in entry.get("checked", []):
                fixed.add(fid)
    bugs = len(first_seen)
    runs = len(entries)
    held = sum(1 for e in entries if e.get("verdict") == "held")
    head = (f"llmproof caught {plural(bugs, 'bug')} in the last {days:g} days; "
            f"{len(fixed)} of them {'is' if len(fixed) == 1 else 'are'} fixed.") if bugs else \
        f"llmproof caught no bugs in the last {days:g} days."
    return f"{head}\n{plural(runs, 'check')}, {held} of them HELD (no proof of a bug)."
