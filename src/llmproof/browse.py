"""``llmproof browse``: page through the last check's findings, one at a time.

Every check keeps its result, with secret-looking values already hidden, in .llmproof/last.json.
``browse`` shows one finding at a time and lets you read its test, run it, or move on. Without a
terminal to answer (in CI, or piped), it prints them all, like ``llmproof check`` did.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

from . import gitdiff, report, sandbox

PROMPT = "[n]ext  [p]revious  [t]est  [r]un it  [q]uit > "


def load(root: Path, out: str = ".llmproof"):
    """The last check's result, or (None, why not)."""
    if gitdiff.tracked(root, out):
        return None, f"git tracks files in {out}/, so llmproof does not trust the result kept there"
    try:
        return report.from_json(json.loads((root / out / "last.json").read_text(encoding="utf-8"))), None
    except FileNotFoundError:
        return None, "no check has run here yet: run llmproof check first"
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        return None, f"could not read {out}/last.json: {exc}"


def page(result, n: int) -> str:
    """Finding ``n`` (from 0), as `llmproof check` prints it, with where it sits among the rest."""
    f = result.findings[n]
    rows = [*f.facts] + ([("suspect", f"{f.suspect['file']}:{f.suspect['line']}  {f.suspect['code']}")]
                         if f.suspect else []) + [("test", f.test_file), ("run", f.command), ("checked", f.checked)]
    rows = [(report.plain(label), report.plain(value)) for label, value in rows]
    width = max(len(label) for label, _ in rows)
    lines = [f"[{n + 1}/{len(result.findings)}] {report.plain(f.title)}: {report.plain(f.function)}  "
             f"({report.plain(f.file)}:{f.line})"]
    return "\n".join(lines + [f"   {label.ljust(width)}  {value}" for label, value in rows]) + "\n"


def _run_test(root: Path, out: str, rel: str, python: str | None) -> str:
    """Run one finding's test in a fresh process: what pytest says, in a line or two."""
    path = (root / rel).resolve()
    findings = (root / out / "findings").resolve()
    try:
        sandbox.own_folder(root, out)  # a link or junction in it could point the test anywhere
    except OSError:
        return f"{report.plain(rel)} is not a test file llmproof wrote here, so it was not run\n"
    if path.parent != findings or path.suffix != ".py" or not path.is_file() or sandbox.is_link(root / rel):
        return f"{report.plain(rel)} is not a test file llmproof wrote here, so it was not run\n"
    ws = sandbox.Workspace()
    try:
        run = sandbox.run([sandbox.find_python(root, python), "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "--rootdir", str(root), "--confcutdir", str(findings), str(path)],
                          ws.scratch(), ws.env({"LLMPROOF_NO_NETWORK": "1"}), 120)
    finally:
        ws.cleanup()
    last = [line for line in run.output.splitlines() if line.strip()][-1:] or ["no output"]
    verdict = "fails: what it found is still there" if run.code == 1 else "passes: what it found is gone" \
        if run.code == 0 else f"could not run (pytest exit code {run.code})"
    return f"{verdict}  ({last[0].strip()})\n"


def browse(root: Path, out: str = ".llmproof", ask: Callable[[str], str] = input,
           write: Callable[[str], object] = sys.stdout.write, python: str | None = None,
           interactive: bool | None = None) -> int:
    result, problem = load(root, out)
    if result is None:
        write(f"llmproof: {problem}\n")
        return 2
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not result.findings or not interactive:
        write(report.text(result))
        return 0
    write(f"llmproof browse: {len(result.findings)} findings from the last check, compared with {result.base}\n\n")
    n = 0
    while True:
        write(page(result, n))
        try:
            answer = ask(PROMPT).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return 0
        write("\n")
        if answer in ("q", "quit"):
            return 0
        if answer in ("", "n", "next"):
            n = (n + 1) % len(result.findings)
        elif answer in ("p", "prev", "previous"):
            n = (n - 1) % len(result.findings)
        elif answer.isdigit() and 1 <= int(answer) <= len(result.findings):
            n = int(answer) - 1
        elif answer in ("t", "test"):
            write(result.findings[n].test_source.rstrip() + "\n\n")
        elif answer in ("r", "run"):
            write(_run_test(root, out, result.findings[n].test_file, python) + "\n")
        else:
            write("n, p, a number, t, r or q\n\n")
