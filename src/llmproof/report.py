"""Reports a check's result: plain text for people, Markdown for pull requests, JSON fix packets for agents."""

from __future__ import annotations

import re
from dataclasses import asdict

from . import __version__
from .engine import Result, plural
from .outcomes import present


def _tried(result: Result) -> str:
    s = result.stats
    parts = [plural(s.inputs, "input")]
    if s.mutants:
        parts.append(f"{plural(s.mutants, 'planted bug')} ({s.killed} caught by your tests)")
    return " and ".join(parts)


def summary(result: Result) -> str:
    """One line: the verdict, and what it rests on."""
    if result.stopped:
        return f"STOPPED: {result.stopped}"
    if not result.changed:
        return f"HELD: nothing to check; no Python functions changed since {result.base}."
    seconds = f"{result.stats.seconds:.1f}s"
    if result.findings:
        return (f"PROVEN: {plural(len(result.findings), 'proof')}, each a test llmproof ran. "
                f"Tried {_tried(result)} in {seconds}.")
    return (f"HELD: no proof of a bug. Tried {_tried(result)} in {seconds}. "
            "That is a measured absence, not a guarantee.")


def _suspect(f) -> str:
    return f"{f.suspect['file']}:{f.suspect['line']}  {f.suspect['code']}" if f.suspect else ""


def text(result: Result) -> str:
    if result.stopped:
        return summary(result) + "\n"
    lines = [f"llmproof {__version__}: {plural(len(result.changed), 'changed function')}, compared with {result.base}"]
    if result.intent_sources:
        lines.append(f"intent from: {', '.join(result.intent_sources)}")
    for n, f in enumerate(result.findings, 1):
        rows = [*f.facts] + ([("suspect", _suspect(f))] if f.suspect else []) + \
               [("test", f.test_file), ("run", f.command), ("checked", f.checked)]
        width = max(len(label) for label, _ in rows)
        lines += ["", f"{n}. {f.title}: {f.function}  ({f.file}:{f.line})"]
        lines += [f"   {label.ljust(width)}  {value}" for label, value in rows]
    if result.intended:
        lines += ["", "Asked for, so not counted (the intent names these functions):"]
        lines += [f"   {i['function']}: {i['call']} {i['before']} before; now it {present(i['now'])}"
                  for i in result.intended]
    lines += ["", summary(result)]
    if any(f.kind == "changed" for f in result.findings):
        lines.append("If a behaviour change is what you wanted, delete its test or say so with --intent. "
                     "Every other proof is a bug or a gap in your tests.")
    lines += [f"note: {note}" for note in result.notes]
    return "\n".join(lines) + "\n"


def _code(text: str) -> str:
    """An inline code span that survives any backticks inside it, safe in a table cell.

    Everything that comes from the code under test goes in one of these, so a value like
    '@someone' or '<b>' in a test cannot mention people or change the comment's layout.
    """
    text = " ".join(str(text).split()).replace("|", "\\|")
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") or not text else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _fence(text: str, language: str = "") -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{language}\n{text.rstrip()}\n{ticks}"


def markdown(result: Result) -> str:
    """A pull-request comment: the verdict first, then each finding with its test folded underneath."""
    verdict, _, rest = summary(result).partition(": ")
    out = [f"### llmproof: {verdict}", "", rest.replace("@", "&#64;")]
    if result.stopped:
        return "\n".join(out) + "\n"
    out += ["", f"{plural(len(result.changed), 'changed function')}, compared with {_code(result.base)}."]
    for n, f in enumerate(result.findings, 1):
        out += ["", f"#### {n}. {f.title}: {_code(f.function)} ({_code(f'{f.file}:{f.line}')})", "",
                "| | |", "|---|---|"]
        out += [f"| {label} | {_code(value)} |" for label, value in f.facts]
        if f.suspect:
            out.append(f"| suspect | {_code(_suspect(f))} |")
        out += [f"| checked | {_code(f.checked)} |", "",
                f"<details><summary>The test, {_code(f.test_file)}</summary>", "", _fence(f.test_source, "python"),
                "", "</details>", "", f"Run it: {_code(f.command)}"]
    if result.intended:
        out += ["", "Asked for, so not counted: the intent names these functions.", ""]
        out += [f"- {_code(i['function'])}: {_code(i['call'])} {_code(i['before'])} before, now "
                f"{_code(present(i['now']))}" for i in result.intended]
    if result.notes:
        out += ["", "<details><summary>Notes</summary>", ""] + [f"- {_code(note)}" for note in result.notes]
        out += ["", "</details>"]
    return "\n".join(out) + "\n"


def to_json(result: Result) -> dict:
    return {"schema": 2, "tool": "llmproof", "version": __version__, "verdict": result.verdict,
            "summary": summary(result), "base": result.base, "stopped": result.stopped,
            "changed": result.changed, "intent_sources": result.intent_sources,
            "findings": [f.to_json() for f in result.findings], "intended": result.intended,
            "stats": asdict(result.stats), "notes": result.notes}
