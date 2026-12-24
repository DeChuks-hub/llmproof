"""Reports a check's result: plain text for people, Markdown for pull requests, JSON fix packets for agents."""

from __future__ import annotations

import html
import re
from dataclasses import asdict

from . import __version__
from .engine import TITLES, Finding, Result, count_changed, plural
from .history import fingerprint
from .jsengine import written_in
from .outcomes import present


def _counted(result: Result) -> str:
    return count_changed(len(result.changed), len(result.modules), len(result.callers), len(result.files))


def _tried(result: Result) -> str:
    s = result.stats
    parts = [plural(s.inputs, "input")]
    if s.mutants:
        skipped = f", {s.skipped} changed no result" if getattr(s, "skipped", 0) else ""
        unchecked = f", {s.unchecked} left unchecked" if getattr(s, "unchecked", 0) else ""
        parts.append(f"{plural(s.mutants, 'planted bug')} ({s.killed} caught by your tests{skipped}{unchecked})")
    elif s.tests:
        parts.append(f"your {plural(s.tests, 'test')}")
    return " and ".join(parts)


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def plain(value) -> str:
    """One line a terminal shows as it is. Control characters (escape codes, carriage returns) become visible,
    and line breaks become spaces, so text from the project can't restyle the terminal, write to its
    clipboard, or start a line of its own (a GitHub Actions workflow command, say)."""
    return _CONTROL.sub(lambda m: " " if m.group() in "\n\r\t" else f"\\x{ord(m.group()):02x}", str(value))


def summary(result: Result, quote=plain) -> str:
    """One line: the verdict, and what it rests on. ``quote`` marks up the parts that come from the project."""
    if result.stopped:
        return f"STOPPED: {quote(result.stopped)}"
    if not (result.changed or result.modules or result.callers or result.files):
        unrunnable, kinds = result.stats.unrunnable, written_in(result.stats.unrunnable)
        if unrunnable:
            return (f"HELD: nothing llmproof can check yet changed since {quote(result.base)}; "
                    f"{plural(len(unrunnable), 'changed file')}{f' in {kinds}' if kinds else ''} "
                    f"{'was' if len(unrunnable) == 1 else 'were'} not checked (see the notes).")
        return (f"HELD: nothing to check; no Python, JavaScript, TypeScript or Go functions changed since "
                f"{quote(result.base)}.")
    seconds = f"{result.stats.seconds:.1f}s"
    counted = result.counted_task_checks
    failing = (f"{plural(len(counted), 'task check')} that {'fails' if len(counted) == 1 else 'fail'} on your change "
               "(--count-task-checks)") if counted else ""
    if counted and not result.findings:
        return f"PROVEN: {failing}, each run twice on each version. Tried {_tried(result)} in {seconds}."
    if not result.findings and not result.stats.functions and not result.stats.mutants:
        which = "the changed function" if len(result.changed) == 1 else f"any of the {len(result.changed)} changed functions"
        ran, covering = result.stats.tests, result.stats.covering
        if not result.changed:
            outside = [*result.modules, *result.files]
            where = ", ".join(quote(name) for name in outside[:3]) + (", ..." if len(outside) > 3 else "")
            said = f"HELD: the change is outside functions, in {where}, so llmproof couldn't call it"
            return (f"{said}. Your {plural(ran, 'test')} ran, and none shows that the change broke it. That is a measured "
                    "absence, not a guarantee.") if ran else (f"{said}, and no test of yours ran on it: see the notes.")
        if ran and covering:
            return (f"HELD: llmproof could not run {which} itself; the notes say why. Your {plural(ran, 'test')} ran, "
                    f"{covering} of them through {'it' if len(result.changed) == 1 else 'them'}, and none shows that the "
                    "change broke it.")
        none = f", and none of your {plural(ran, 'test')} runs {'it' if len(result.changed) == 1 else 'them'}" if ran else ""
        return f"HELD: llmproof could not run {which}{none}, so nothing was checked; the notes say why."
    if result.findings:
        return (f"PROVEN: {plural(len(result.findings), 'proof')}, each a test llmproof ran"
                f"{', and ' + failing if failing else ''}. Tried {_tried(result)} in {seconds}.")
    return (f"HELD: no proof of a bug. Tried {_tried(result)} in {seconds}. "
            "That is a measured absence, not a guarantee.")


def spent(result: Result) -> str:
    """Where the time went, phase by phase in the order they ran: "inputs 3.1s, baseline 12.0s, ..."."""
    return ", ".join(f"{plain(name)} {seconds:.1f}s" for name, seconds in result.stats.phases.items())


def _suspect(f) -> str:
    return f"{f.suspect['file']}:{f.suspect['line']}  {f.suspect['code']}" if f.suspect else ""


def text(result: Result) -> str:
    """The report for people, in a terminal: every value from the project on one line, shown as it is."""
    if result.stopped:
        return summary(result) + "\n"
    lines = [f"llmproof {__version__}: {_counted(result)}, "
             f"compared with {plain(result.base)}"]
    if result.intent_sources:
        lines.append(f"intent from: {plain(', '.join(result.intent_sources))}")
    for n, f in enumerate(result.findings, 1):
        rows = [*f.facts] + ([("suspect", _suspect(f))] if f.suspect else []) + \
               [("test", f.test_file), ("run", f.command), ("checked", f.checked)]
        rows = [(plain(label), plain(value)) for label, value in rows]
        width = max(len(label) for label, _ in rows)
        lines += ["", f"{n}. {plain(f.title)}: {plain(f.function)}  ({plain(f.file)}:{f.line})"]
        lines += [f"   {label.ljust(width)}  {value}" for label, value in rows]
    for heading, items in (("Asked for, so not counted (the intent names these functions):", _asked_for(result)),
                           ("Crashes this change fixes, so not counted:", _fixed(result))):
        lines += ["", heading] if items else []
        lines += [plain(f"   {i['function']}: {i['call']} {i['before']} before; now it {present(i['now'])}{_via(i)}") for i in items]
    lines += [plain(line) for line in _task_check_lines(result.task_checks)]
    lines += [plain(line) for line in _task_example_lines(result.task_examples)]
    lines += ["", summary(result)]
    if any(f.kind == "breaks" for f in result.findings):
        lines.append("If a change that breaks one of your tests is what you wanted, update that test.")
    if any(f.kind == "changed" for f in result.findings):
        lines.append("If a behaviour change is what you wanted, delete its test or say so with --intent. "
                     "Every other proof is a bug or a gap in your tests.")
    if result.stats.phases:
        lines.append(f"time: {spent(result)}")
    lines += [f"note: {plain(note)}" for note in result.notes]
    return "\n".join(lines) + "\n"


def _task_check_lines(checks: dict | None, quote=str, bullet: str = "   ") -> list[str]:
    """What the agent's task checks did (--task-checks), under their own heading: never mixed with the proofs."""
    if not checks:
        return []
    agent = quote(checks.get("agent") or "your agent")
    if checks.get("state") != "ran":
        return ["", f"Task checks: {quote(checks.get('why') or 'not run')}"]
    count = "They count: --count-task-checks." if checks.get("counted") else \
        "Not proof on their own: a model's reading of a task can be wrong."
    again = " (the same task as before, so the same checks)" if checks.get("cached") else ""
    lines = ["", f"Task checks: {agent} wrote {plural(int(checks.get('written') or 0), 'check')} from the intent, "
                 f"without seeing the change{again}. {count}"]
    for item in checks.get("failing") or []:
        before = {"passed": "; it passed on the old code", "failed": "; it fails on the old code too"}.get(
            item.get("old"), "")
        lines += [f"{bullet}fails on your change: {quote(item.get('test'))}{before}",  # then what failed, under it
                  f"{'  ' + bullet if bullet.strip() else bullet + '  '}{quote(item.get('failure'))}"]
    confirmed = len(checks.get("confirmed") or [])
    if confirmed:
        lines.append(f"{bullet}{plural(confirmed, 'check')} {'confirms' if confirmed == 1 else 'confirm'} the task: "
                     f"{'it fails' if confirmed == 1 else 'they fail'} on the old code and "
                     f"{'passes' if confirmed == 1 else 'pass'} on yours")
    for item in checks.get("unfit") or []:
        lines.append(f"{bullet}doesn't fit your code: {quote(item.get('test'))} ({quote(item.get('why'))})")
    for item in checks.get("blocked") or []:
        lines.append(f"{bullet}blocked: {quote(item.get('test'))} tried {quote(item.get('why'))}, which a task check "
                     "may not do")
    left = int(checks.get("left_out") or 0)
    if left:
        lines.append(f"{bullet}{left} left out: {'it passes' if left == 1 else 'they pass'} on both versions, or "
                     "didn't do the same thing twice")
    if checks.get("folder") and (checks.get("failing") or confirmed):
        lines.append(f"{bullet}run them: {quote('python -m pytest ' + str(checks['folder']))}")
    return lines


def _task_example_lines(found: dict | None, quote=str, bullet: str = "   ") -> list[str]:
    """What the intent's example gave on each version (--task-examples), under its own heading: never counted."""
    if not found:
        return []
    if found.get("state") != "ran":
        return ["", f"Task examples: {quote(found.get('why') or 'not run')}"]
    count, stated = int(found.get("lines") or 0), int(found.get("stated") or 0)
    sources = [str(s) for s in found.get("sources") or []]
    named = " and ".join(_PARTS.get(s, "the intent") for s in sources) or "the intent"
    lines = ["", f"Task examples: llmproof ran the {'examples' if len(sources) > 1 else 'example'} in {named} "
                 f"({plural(count, 'line')}; {stated} {'shows' if stated == 1 else 'show'} an output) twice on each "
                 "version. Reported, not counted: an example can show what another version gave."]

    def place(item: dict) -> str:  # which part of the intent a line is in, when there is more than one
        where = f" of {_PARTS.get(str(item.get('where')), 'the intent')}" if len(sources) > 1 else ""
        return f"line {int(item.get('line') or 0)}{where}"

    blocked = found.get("blocked")
    if isinstance(blocked, dict) and blocked:
        return lines + [f"{bullet}blocked: {place(blocked)} tried {quote(blocked.get('why'))}, which an example may "
                        "not do, so nothing in it was judged"]
    lines += [f"{bullet}{quote(said)}" for said in found.get("stopped") or []]
    left = int(found.get("left_out") or 0)
    if left:
        lines.append(f"{bullet}{plural(left, 'line')} {'is' if left == 1 else 'are'} not Python 3, so "
                     f"{'it was' if left == 1 else 'they were'} left out")

    def line(item: dict, said: str) -> str:
        source = str(item.get("source") or "").strip().splitlines() or [""]
        shown = source[0][:60] + (" ..." if len(source) > 1 or len(source[0]) > 60 else "")
        return f"{bullet}{place(item)}, {quote(shown)}: " + said.format(
            **{k: quote(_cut(item.get(k))) for k in ("shown", "old", "new")})

    lines += [line(item, "gives {new}, as the intent shows; the old code gave {old}")
              for item in list(found.get("confirmed") or [])[:5]]
    lines += [line(item, "still gives {old}; the intent shows {shown}")
              for item in list(found.get("unchanged") or [])[:5]]
    lines += [line(item, "gives {new}, not what the intent shows ({shown}); the old code gave {old}")
              for item in list(found.get("differs") or [])[:5]]
    for name, one, many in (("as_shown", "shows what the old code gives", "show what the old code gives"),
                            ("unfit", "uses a name neither version has", "use a name neither version has"),
                            ("unsteady", "didn't give the same output twice on one version, so it isn't judged",
                             "didn't give the same output twice on one version, so they aren't judged")):
        n = int(found.get(name) or 0)
        if n:
            lines.append(f"{bullet}{plural(n, 'line')} {one if n == 1 else many}")
    if found.get("leaves_it"):
        lines.append(f"{bullet}nothing in the example gives a different output on your code, though it shows one the "
                     "old code doesn't give: the change may not do what the task asks")
    elif not found.get("changed") and not found.get("stopped") and int(found.get("unsteady") or 0) < count:
        lines.append(f"{bullet}nothing in the example gives a different output on your code")
    return lines


_PARTS = {"--intent": "--intent", "commit messages": "the commit messages", "pull request": "the pull request"}


def _cut(value, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + " ..."


def _asked_for(result: Result) -> list[dict]:
    return [i for i in result.intended if not i.get("fixed")]


def _fixed(result: Result) -> list[dict]:
    return [i for i in result.intended if i.get("fixed")]


def _via(item: dict, quote=str) -> str:
    """Why a change in a function the intent doesn't name was asked for: a function it names calls it, or a function
    of yours hands it a setting the intent names. For a crash that the change ends, how often it was met."""
    if item.get("fixed"):
        return f" (on {item['fixed']:,} of {item['compared']:,} inputs tried)"
    if item.get("setting"):
        return f" ({quote(item['via'])} hands it {quote(item['setting'])}, which the intent names)"
    return f" (through {quote(item['via'])}, which the intent names)" if item.get("via") else ""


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


COMMENT_MARKER = "<!-- llmproof -->"
COMMENT_LIMIT = 60000  # GitHub refuses comments over 65536 characters


def comment(result: Result) -> str:
    """The Markdown for a pull-request comment, marked so a later run updates it, and short enough to post."""
    text = markdown(result)
    if len(text) > COMMENT_LIMIT:
        text = markdown(result, with_tests=False)
    if len(text) > COMMENT_LIMIT:  # cut at a line's end: a code span cut short never closes, and what follows is Markdown
        text = text[: text.rfind("\n", 0, COMMENT_LIMIT) + 1] + "\n(The rest is in the job's report.json.)\n"
    return f"{COMMENT_MARKER}\n{text}"


def _label(text: str) -> str:
    """A fact's label as plain words: nothing GitHub would read as Markdown, HTML, a mention or a link."""
    return re.sub(r"[^A-Za-z0-9 ,'-]", "", str(text)) or "-"


def markdown(result: Result, with_tests: bool = True) -> str:
    """A pull-request comment: the verdict first, then each finding with its test folded underneath. Text from
    the project (or from a report a stranger's pull request may have written) only ever goes in code spans
    and fenced blocks; titles and labels are llmproof's own words."""
    verdict, _, rest = summary(result, quote=_code).partition(": ")
    out = [f"### llmproof: {verdict}", "", rest]
    if result.stopped:
        return "\n".join(out) + "\n"
    out += ["", f"{_counted(result)}, compared with {_code(result.base)}."]
    for n, f in enumerate(result.findings, 1):
        out += ["", f"#### {n}. {TITLES.get(f.kind, 'Finding')}: {_code(f.function)} ({_code(f'{f.file}:{f.line}')})",
                "", "| | |", "|---|---|"]
        out += [f"| {_label(label)} | {_code(value)} |" for label, value in f.facts]
        if f.suspect:
            out.append(f"| suspect | {_code(_suspect(f))} |")
        out += [f"| checked | {_code(f.checked)} |", ""]
        if with_tests and f.test_source:  # a test of yours (breaks) is run by its id: no test of llmproof's
            # an HTML block, up to the blank line after it: backticks make no code span there, so the name is
            # escaped as HTML, on one line
            out += [f"<details><summary>The test, <code>{html.escape(' '.join(str(f.test_file).split()))}</code>"
                    "</summary>", "",
                    _fence(f.test_source, "javascript" if f.test_file.endswith(".mjs") else "python"), "",
                    "</details>", ""]
        out.append(f"Run it: {_code(f.command)}")
    for heading, items in (("Asked for, so not counted: the intent names these functions.", _asked_for(result)),
                           ("Crashes this change fixes, so not counted:", _fixed(result))):
        out += ["", heading, ""] if items else []
        out += [f"- {_code(i['function'])}: {_code(i['call'])} {_code(i['before'])} before, now "
                f"{_code(present(i['now']))}{_via(i, _code)}" for i in items]
    out += _task_check_lines(result.task_checks, quote=_code, bullet="- ")
    out += _task_example_lines(result.task_examples, quote=_code, bullet="- ")
    notes = result.notes + ([f"time: {spent(result)}"] if result.stats.phases else [])
    if notes:
        out += ["", "<details><summary>Notes</summary>", ""] + [f"- {_code(note)}" for note in notes]
        out += ["", "</details>"]
    return "\n".join(out) + "\n"


def _text(value, limit: int) -> str:
    return "" if value is None else str(value)[:limit]


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _texts(value, count: int, limit: int) -> list:
    """A list of texts read back: anything else is no list, and an entry that is no text is left out."""
    return [_text(v, limit) for v in value[:count] if isinstance(v, str)] if isinstance(value, list) else []


def _task_checks(data: dict) -> dict:
    """The task checks' part of a report read back: each field checked and cut to length, as for the rest."""
    def items(name: str, fields: tuple) -> list:
        return [{f: _text(item.get(f), 500) for f in fields} for item in list(data.get(name) or [])[:12]
                if isinstance(item, dict)]
    return {"agent": _text(data.get("agent"), 40), "state": _text(data.get("state"), 20),
            "why": _text(data.get("why"), 500), "written": int(_number(data.get("written"))),
            "confirmed": [_text(c, 200) for c in list(data.get("confirmed") or [])[:12]],
            "failing": items("failing", ("test", "failure", "old", "file", "command")),
            "unfit": items("unfit", ("test", "why")), "blocked": items("blocked", ("test", "why")),
            "left_out": int(_number(data.get("left_out"))),
            "counted": data.get("counted") is True, "folder": _text(data.get("folder"), 200),
            "cached": data.get("cached") is True}


def _task_examples(data: dict) -> dict:
    """The task examples' part of a report read back: each field checked and cut to length, as for the rest."""
    def items(name: str) -> list:
        return [{"line": int(_number(item.get("line"))), "where": _text(item.get("where"), 20),
                 **{f: _text(item.get(f), 300) for f in ("source", "shown", "old", "new")}}
                for item in list(data.get(name) or [])[:12] if isinstance(item, dict)]
    blocked = _object(data.get("blocked"))
    return {"state": _text(data.get("state"), 20), "why": _text(data.get("why"), 500),
            "lines": int(_number(data.get("lines"))), "stated": int(_number(data.get("stated"))),
            "confirmed": items("confirmed"), "unchanged": items("unchanged"), "differs": items("differs"),
            "as_shown": int(_number(data.get("as_shown"))), "unsteady": int(_number(data.get("unsteady"))),
            "unfit": int(_number(data.get("unfit"))), "left_out": int(_number(data.get("left_out"))),
            "changed": data.get("changed") is True,
            "leaves_it": data.get("leaves_it") is True,
            "blocked": {"line": int(_number(blocked.get("line"))), "where": _text(blocked.get("where"), 20),
                        "why": _text(blocked.get("why"), 100)} if blocked else None,
            "stopped": [_text(s, 100) for s in list(data.get("stopped") or [])[:2]],
            "file": _text(data.get("file"), 200),
            "sources": [_text(s, 20) for s in list(data.get("sources") or [])[:3]]}


def from_json(data) -> Result:
    """A result read back from llmproof's JSON, for rendering a comment in a separate, trusted job.

    The JSON may come from a job that ran a stranger's pull request, so nothing in it is trusted:
    every field is type-checked and cut to length, and the renderer puts it all in code spans.
    """
    if not isinstance(data, dict) or data.get("tool") != "llmproof":
        raise ValueError("not an llmproof report")
    result = Result(base=_text(data.get("base"), 200), stopped=_text(data.get("stopped"), 500) or None,
                    changed=[_text(c, 300) for c in list(data.get("changed") or [])[:200]],
                    modules=_texts(data.get("modules"), 200, 300),
                    callers=_texts(data.get("callers"), 200, 300),
                    files=_texts(data.get("files"), 200, 300),
                    notes=[_text(n, 500) for n in list(data.get("notes") or [])[:20]],
                    intent_sources=[_text(s, 40) for s in list(data.get("intent_sources") or [])[:5]])
    for item in list(data.get("intended") or [])[:20]:
        if isinstance(item, dict):
            result.intended.append({**{k: _text(item.get(k), 500)
                                       for k in ("function", "call", "before", "now", "matched", "via", "setting")},
                                    **{k: int(_number(item.get(k))) for k in ("fixed", "compared")}})
    if isinstance(data.get("task_checks"), dict):
        result.task_checks = _task_checks(data["task_checks"])
    if isinstance(data.get("task_examples"), dict):
        result.task_examples = _task_examples(data["task_examples"])
    stats = _object(data.get("stats"))
    for name, value in asdict(result.stats).items():
        if isinstance(value, (int, float)):  # the counts and the time; each other stat is read below, by its own type
            setattr(result.stats, name, _number(stats.get(name)))
    phases = _object(stats.get("phases"))
    result.stats.phases = {_text(name, 20): _number(seconds) for name, seconds in list(phases.items())[:12]}
    unwritten = _object(stats.get("unwritten"))
    result.stats.unwritten = {_text(name, 60): _number(count) for name, count in list(unwritten.items())[:12]}
    result.stats.related_files = _texts(stats.get("related_files"), 100, 300)
    result.stats.related_unrun = _texts(stats.get("related_unrun"), 100, 300)
    result.stats.unrunnable = _texts(stats.get("unrunnable"), 100, 300)
    left_out = _object(stats.get("left_out"))  # each failing test left out -> why: a reason that is no text, left out
    result.stats.left_out = {_text(nodeid, 300): _text(why, 200) for nodeid, why in list(left_out.items())[:100]
                             if isinstance(why, str)}
    for f in list(data.get("findings") or [])[:20]:
        if not isinstance(f, dict):
            continue
        test = _object(f.get("test"))
        raw = f.get("suspect")
        suspect = raw if isinstance(raw, dict) else None
        facts = [(_text(x.get("label"), 40), _text(x.get("text"), 2000))
                 for x in list(f.get("facts") or [])[:12] if isinstance(x, dict)]
        result.findings.append(Finding(
            _text(f.get("kind"), 40), _text(f.get("function"), 300), _text(f.get("file"), 300),
            int(_number(f.get("line"))), TITLES.get(_text(f.get("kind"), 40), "Finding"), _text(f.get("input"), 2000), facts,
            _text(f.get("expected"), 2000), _text(f.get("actual"), 2000),
            None if suspect is None else {"file": _text(suspect.get("file"), 300),
                                          "line": int(_number(suspect.get("line"))),
                                          "code": _text(suspect.get("code"), 500)},
            _text(test.get("file"), 300), _text(test.get("name"), 200), _text(test.get("source"), 20000),
            _text(test.get("command"), 400), _text(f.get("checked"), 300)))
    return result


SARIF_RULES = {  # kind -> (level in code scanning, what it means)
    "breaks": ("error", "One of your tests passes on the base version and fails on the change. If the change is "
                        "what you wanted, update the test; otherwise it is a regression."),
    "caller": ("error", "Code the change didn't touch uses a name it removed, or calls a function in a way its new version "
                        "doesn't take: it works on the base version and not on the change."),
    "changed": ("warning", "The changed code gives a different result than the base version on this input. If "
                           "that is what you wanted, say so with --intent; otherwise it is a regression."),
    "law": ("error", "The base version kept a law on every input tried (applied again to its result it changed "
                     "nothing; a partner function undid it; objects built alike were equal; equal objects hashed "
                     "alike; the order of two arguments made no difference; it left its arguments alone), and the "
                     "changed code breaks it."),
    "crash": ("error", "The changed code raises an exception on an input its type hints allow."),
    "contract": ("error", "The changed code returns a value of a type its annotation does not allow."),
    "cant-fail": ("warning", "A new test passes on the old code too, so it cannot catch the change it was "
                             "written for."),
    "weak-tests": ("warning", "llmproof planted a small bug in the changed lines, and your tests still passed. "
                              "The test llmproof wrote catches it: keep it with llmproof keep."),
    "untested": ("note", "No test runs the changed line. The test llmproof wrote covers it."),
}


def sarif(result: Result) -> dict:
    """SARIF 2.1.0 for GitHub code scanning: one result per finding, at its suspect line, with the
    input that breaks the code and the command that runs its test."""
    kinds = list(SARIF_RULES)
    rules = [{"id": kind, "name": TITLES[kind].replace(" ", "").replace("'", ""),
              "shortDescription": {"text": TITLES[kind]}, "fullDescription": {"text": SARIF_RULES[kind][1]},
              "defaultConfiguration": {"level": SARIF_RULES[kind][0]},
              "helpUri": "https://github.com/DeChuks-hub/llmproof#what-it-finds",
              "properties": {"tags": ["correctness", "llmproof"]}} for kind in kinds]
    results = []
    for f in result.findings:
        where = f.suspect or {"file": f.file, "line": f.line}
        message = f"{f.title}: {f.function}, on {f.call}."
        if f.expected or f.actual:
            message += f" Expected {f.expected}; got {f.actual}."
        message += f" Proof: {f.command} ({f.checked})."
        results.append({
            "ruleId": f.kind, "ruleIndex": kinds.index(f.kind) if f.kind in kinds else 0,
            "level": SARIF_RULES.get(f.kind, ("warning",))[0], "message": {"text": message},
            "locations": [{"physicalLocation": {"artifactLocation": {"uri": str(where["file"]), "uriBaseId": "%SRCROOT%"},
                                                "region": {"startLine": max(1, int(where["line"] or 1))}}}],
            "partialFingerprints": {"llmproofFinding/v1": fingerprint(f)},
            "properties": {"input": f.call, "expected": f.expected, "actual": f.actual, "checked": f.checked,
                           "test": {"file": f.test_file, "name": f.test_name, "command": f.command}}})
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": "llmproof", "version": __version__, "rules": rules,
                                          "informationUri": "https://github.com/DeChuks-hub/llmproof"}},
                      "invocations": [{"executionSuccessful": not result.stopped,
                                       **({"toolExecutionNotifications": [{"message": {"text": result.stopped}}]}
                                          if result.stopped else {})}],
                      "results": results}]}


def to_json(result: Result) -> dict:
    return {"schema": 2, "tool": "llmproof", "version": __version__, "verdict": result.verdict,
            "summary": summary(result), "base": result.base, "stopped": result.stopped,
            "changed": result.changed, "modules": result.modules, "callers": result.callers, "files": result.files,
            "intent_sources": result.intent_sources,
            "findings": [f.to_json() for f in result.findings], "intended": result.intended,
            "stats": asdict(result.stats), "notes": result.notes, "planted": result.planted,
            "task_checks": result.task_checks, "task_examples": result.task_examples}
