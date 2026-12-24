"""What a change outside the functions llmproof can call reaches: a constant, an import, a helper the module keeps to itself.

llmproof calls what a JavaScript or TypeScript module gives out. A change to anything else in it shows only through those
functions, so each one that uses what changed is run on both versions too. A module's statements are told apart by how they are
laid out, as every formatter has them: one starts where a line does, and what is inside it is indented. Where that goes wrong,
a function too many is run, and none is blamed for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_NAME = r"[A-Za-z_$][\w$]*"
_WORD = re.compile(rf"(?<![\w$])(?<![^.]\.){_NAME}")  # a name, and no member's: rates in ...rates, and not in shop.rates
_INSIDE = " \t})]>|&?:.,;*/"  # how a line starts that goes on with the statement above it, or is a comment
_LEAD = r"(?:export\s+)?(?:default\s+)?"
_MADE = re.compile(rf"{_LEAD}(?:(?:async\s+)?function\b\s*\*?|(?:abstract\s+)?class\b|(?:const\s+)?enum\b|namespace\b)\s*({_NAME})?")
_SET = re.compile(rf"{_LEAD}(?:const|let|var)\s+(.*)", re.S)
_BROUGHT = re.compile(r"import\s+(?!type\s+[\w${*])([^'\"]*?)\s*(?:from\b|=)")
_SILENT = re.compile(  # what does nothing as the module loads: types, what it gives out by name, and directives like "use client"
    r"import\s+type\s+[\w${*]|import\s*['\"]|['\"]|export\s*(?:type\s*)?[{*]|(?:module\.)?exports\s*=\s*(?:\{|[\w$]+\s*;?\s*$)"
    rf"|{_LEAD}(?:interface|type)\s+{_NAME}|{_LEAD}declare\b|export\s+default\s+[\w$]+\s*;?\s*$")


@dataclass(frozen=True)
class Piece:
    """One statement at the top level of a module."""

    start: int
    end: int
    code: str  # without the lines that hold a comment alone, and however it is laid out
    names: frozenset  # those it makes, or works on: a statement that is no declaration changes what it names


def pieces(text: str) -> list[Piece]:
    lines = text.splitlines()
    starts: list[int] = []
    commented, code = False, []
    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        alone = commented or stripped.startswith(("//", "/*"))
        commented = (commented or stripped.startswith("/*")) and "*/" not in stripped
        if alone or not stripped:
            continue
        code.append(n)
        if line[0] not in _INSIDE and not (starts and _only_decorators(lines[starts[-1] - 1:n - 1])):
            starts.append(n)
    held = []
    for start, after in zip(starts, [*starts[1:], len(lines) + 1]):
        own = [n for n in code if start <= n < after]
        held.append((start, own[-1], " ".join(" ".join(lines[n - 1].split()) for n in own)))
    declared = {name for _, _, said in held for name in _made(said)}
    return [Piece(start, end, said, frozenset(_made(said) or _named(said, declared))) for start, end, said in held]


def _only_decorators(lines: list[str]) -> bool:
    return bool(lines) and lines[0].startswith("@") and all(line.startswith(("@", " ", "\t", ")", "}")) or not line for line in lines)


def _made(code: str) -> list[str]:
    """The names that a declaration, or an import, makes."""
    code = re.sub(r"^(?:@[\w$.]+(?:\([^()]*(?:\([^()]*\)[^()]*)*\))?\s*)+", "", code)  # its decorators
    if _SILENT.match(code):
        return []
    brought = _BROUGHT.match(code)
    if brought:
        parts = re.split(r"[{},]", brought.group(1))
        named = [re.split(r"\s+as\s+", part.strip())[-1] for part in parts if not re.match(r"\s*type\s+[\w$]", part)]
        return [name for name in named if re.fullmatch(_NAME, name)]
    made = _MADE.match(code)
    if made:
        return [made.group(1)] if made.group(1) else []
    variables = _SET.match(code)
    found: list[str] = []
    for part in _apart(variables.group(1)) if variables else []:
        if part[:1] in ("{", "["):  # const { a, b: c } = ..: every name in it
            found += _WORD.findall(part[:closing(part)])
        else:
            first = re.match(rf"{_NAME}(?=\s*(?:[=:!;]|$))", part)
            found += [first.group()] if first else []
    return found


def _named(code: str, declared: set[str]) -> set[str]:
    """What a statement that declares nothing works on, of what the module declares: RATES, in RATES.eur = 1.1."""
    return set() if _SILENT.match(code) else {name for name in _WORD.findall(code) if name in declared}


def _apart(text: str) -> list[str]:
    """The variables that one statement declares, each with its type and value."""
    parts, start, depth, quote, valued, i = [], 0, 0, "", False, 0
    while i < len(text):
        c = text[i]
        if quote:
            i += c == "\\"
            quote = "" if c == quote else quote
        elif c in "\"'`":
            quote = c
        elif c in "([{" or (c == "<" and not valued):  # Record<string, number>, in a type
            depth += 1
        elif c in ")]}" or (c == ">" and not valued and text[i - 1:i] != "="):
            depth -= 1
        elif c == "=" and not depth:
            valued = True
        elif c == "," and not depth:
            parts.append(text[start:i].strip())
            start, valued = i + 1, False
        i += 1
    return [*parts, text[start:].strip()]


def closing(text: str) -> int:
    """Just past the bracket that closes the one a text starts with."""
    depth = 0
    for i, c in enumerate(text):
        depth += (c in "([{") - (c in ")]}")
        if not depth:
            return i + 1
    return len(text)


def _uses(code: str, names: set[str]) -> str | None:
    return next((name for name in _WORD.findall(code) if name in names), None)


def reached(old: str, new: str, callables: list[dict], change) -> tuple[dict[str, str], list[str]]:
    """({function: what it uses that the change altered}, what it altered that none of them uses), of the functions a module
    gives out. ``callables``: those, each with its name, kind and lines. ``change``: the lines it is on (gitdiff.ChangedFile).
    A function that the change edits is compared by itself, so what uses it isn't here."""
    before, now, lines = pieces(old), pieces(new), new.splitlines()
    was = {p.code for p in before}
    given = {name for p in now for name in p.names}

    def held(p: Piece) -> list[dict]:
        return [c for c in callables if p.start <= c["start"] <= p.end]

    def edited(c: dict) -> bool:
        return change.edits(c["start"], c["end"])

    def between(p: Piece, mine: list[dict]) -> bool:  # in a class, and in none of its functions that llmproof can call
        inside = {n for c in mine for n in range(c["start"], c["end"] + 1)}
        return any(p.start <= n <= p.end and n not in inside and _codes(lines[n - 1]) for n in change.lines) or any(
            p.start <= n < p.end and not any(c["start"] <= n < c["end"] for c in mine) for n in change.deletions)

    found: dict[str, str] = {}
    altered = []  # the names of each statement that changed, or is gone
    for p in now:
        mine = held(p)
        if p.code in was or not p.names:
            continue
        if not mine:
            altered.append(p.names)
        elif between(p, mine):  # a class's field, or a method it keeps to itself
            for c in mine:
                if not edited(c):
                    found.setdefault(c["name"], sorted(p.names)[0])
    altered += [frozenset(gone) for gone in ({name for name in p.names if name not in given} for p in before) if gone]
    loose = []
    for names in altered:
        spread = {name: name for name in names}  # each name that rests on what changed
        size = 0
        while size < len(spread):
            size = len(spread)
            for p in now:
                if p.names and not p.names <= spread.keys() and not held(p) and _uses(p.code, set(spread)):
                    spread.update((name, name) for name in p.names if name not in spread)
        users = {}
        for p in now:
            mine = held(p)
            methods = {n for c in mine if c["kind"] in ("method", "static") for n in range(c["start"], c["end"] + 1)}
            shared = _uses(" ".join(lines[n - 1] for n in range(p.start, p.end + 1) if n not in methods), set(spread) - p.names) \
                if methods else None  # a class's fields and its constructor: every method finds what they leave
            for c in mine:
                used = _uses(" ".join(lines[c["start"] - 1:c["end"]]), set(spread)) or shared
                if used:
                    users[c["name"]] = used
        found.update((name, used) for name, used in users.items() if name not in found)
        if not users:
            loose += sorted(names)[:1]
    return {c["name"]: found[c["name"]] for c in callables if c["name"] in found and not edited(c)}, list(dict.fromkeys(loose))


def _codes(line: str) -> bool:
    """Whether a line holds more than a comment."""
    return bool(line.strip()) and not line.strip().startswith(("//", "/*", "*"))
