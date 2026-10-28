"""Reports a check's result: plain text for people, JSON for tools and coding agents."""

from __future__ import annotations

from dataclasses import asdict

from . import __version__
from .engine import Result, plural


def summary(result: Result) -> str:
    if result.stopped:
        return f"llmproof could not run: {result.stopped}"
    if not result.changed:
        return f"Nothing to check: no Python functions changed since {result.base}."
    s = result.stats
    tried = [plural(s.inputs, "input")]
    if s.mutants:
        tried.append(f"{plural(s.mutants, 'planted bug')} ({s.killed} caught by your tests)")
    if result.findings:
        return f"{plural(len(result.findings), 'proof')} found. Tried {' and '.join(tried)} in {s.seconds:.1f}s."
    return f"No proof of a bug found. Tried {' and '.join(tried)} in {s.seconds:.1f}s. This is evidence, not a guarantee."


def text(result: Result) -> str:
    if result.stopped:
        return summary(result) + "\n"
    lines = [f"llmproof {__version__}: checked {plural(len(result.changed), 'changed function')} against {result.base}"]
    for n, f in enumerate(result.findings, 1):
        rows = [*f.facts, ("test", f.test_file), ("run", f.command), ("checked", f.checked)]
        width = max(len(label) for label, _ in rows)
        lines += ["", f"{n}. {f.title}: {f.function}  ({f.file}:{f.line})"]
        lines += [f"   {label.ljust(width)}  {value}" for label, value in rows]
    lines += ["", summary(result)]
    if any(f.kind == "changed" for f in result.findings):
        lines.append("If a behaviour change is what you wanted, delete its test. "
                     "Every other proof is a bug or a gap in your tests.")
    lines += [f"note: {note}" for note in result.notes]
    return "\n".join(lines) + "\n"


def to_json(result: Result) -> dict:
    return {"schema": 1, "tool": "llmproof", "version": __version__, "verdict": result.verdict,
            "base": result.base, "stopped": result.stopped, "changed": result.changed,
            "findings": [f.to_json() for f in result.findings], "stats": asdict(result.stats),
            "notes": result.notes, "summary": summary(result)}
