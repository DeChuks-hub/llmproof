"""Whether two statements ask a database the same, though they are written otherwise.

Laid out on more lines, in capitals or not, with a comment, or with its values handed over beside it in place of being written into it:
``cur.execute(f"SELECT * FROM users WHERE name = '{name}'")`` and ``cur.execute("select * from users where name = ?", (name,))`` ask
the same of any name but one with a quote in it, and there the first one is broken, or an injection.

A statement is compared by its words (_words), each value in it by its text. Where one has a value written in that the other hands over, or
one with a quote in it, no quotes count (_bare). Values and arguments come as canon records them (_harness.canon): {"t": [{"v": "a"}, {"v": 3}]}.
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

_STARTS = re.compile(r"(?:\s|--[^\n]*\n|/\*.*?\*/)*(?:select|insert|update|delete|with|replace|create|alter|drop|merge|truncate|pragma|begin|"
                     r"commit|rollback|explain|call|values|grant|revoke|vacuum|set|show)\b", re.IGNORECASE | re.DOTALL)
_WORD = re.compile(r"""(?P<beside>\s+|--[^\n]*|/\*.*?\*/)|(?P<text>'(?:[^']|'')*')|(?P<name>"(?:[^"]|"")*"|`[^`]*`|\[[A-Za-z_][\w ]*\])|(?P<cast>::)|
                       (?P<place>%\(\w+\)s|%s|\?\d*|[:$@]\w+)|(?P<number>\d+(?:\.\d+)?)|(?P<word>\w+)|(?P<sign><=|>=|<>|!=|\|\||.)""",
                   re.DOTALL | re.VERBOSE)
BROKEN = object()  # a statement with a quote that never ends: what was written into it had one


class Statement(NamedTuple):
    """What a call asks a database."""
    words: list  # its words (_words), each value where its place is
    bare: list  # the ways it reads with no quotes, whether a value is written in, in quotes or not, or handed over (_bare)
    places: int  # how many values it is handed beside it


def statement(args: list, named: dict):
    """The SQL statement a call is given first (Statement); BROKEN; or None where it is given none."""
    text = args[0] if args else next((named[name] for name in ("sql", "query", "statement") if name in named), {})
    said = text.get("v")
    if not isinstance(said, str) or not _STARTS.match(said):
        return None
    rest = [value for value in (*args[1:], *(value for value in named.values() if value is not text)) if value != {"v": None}]
    words = _words(said)
    if words is None:
        return BROKEN
    values = _values(words, rest)
    if values is None:  # as they are, after it
        return Statement([*words, *(("beside", json.dumps(value, sort_keys=True)) for value in rest)], [], len(rest))
    turn = iter(values)
    return Statement([("value", next(turn)) if kind == "place" else (kind, word) for kind, word in words], _bare(said, values), len(values))


def _words(said: str) -> list | None:
    """A statement word by word: ("word", "select"), ("value", "a"), ("place", "?"). None where a quote in it never ends."""
    out = []
    for found in _WORD.finditer(said):
        kind, word = found.lastgroup, found.group()
        if kind == "beside":
            continue
        if kind == "sign" and word in "'\"`":
            return None
        if kind == "text":
            out.append(("value", word[1:-1].replace("''", "'").replace("%%", "%")))
        elif kind == "number":
            out.append(("value", _number(word)))
        elif kind == "place":
            out.append(("place", word))
        else:  # a name in quotes is that name
            out.append(("word", (word[1:-1] if kind == "name" else "<>" if word == "!=" else word).lower()))
    while out and out[-1] == ("word", ";"):
        out.pop()
    return out


def _number(text: str) -> str:
    """A number as short as it goes: 2.50 is 2.5, and 3.0 is 3. Any other text is as it was."""
    return text.rstrip("0").rstrip(".") if re.fullmatch(r"-?\d+\.\d+", text) else text


def _bare(said: str, values: list[str]) -> list[list[str]]:
    """The words of a statement with its values written in, and no quotes, nor the comma a tuple of one value ends with: ``IN {tuple(ids)}``.
    Two readings, each value as it is and as Python writes it, where that differs: a line's end is ``\\n`` in a tuple."""
    return [_read(said, texts) for texts in (values, [repr(value) for value in values]) if texts is values or any("\\" in text for text in texts)]


def _read(said: str, values: list[str]) -> list[str]:
    """The words of a statement with these texts in the place of its values."""
    turn, comma = iter(values), None  # comma: where the statement's last word is, if that is a comma of its own, and no value
    parts: list[str] = []
    for found in _WORD.finditer(said):
        kind, word = found.lastgroup, found.group()
        if kind != "beside":
            if word == ")" and comma is not None:
                parts[comma] = " "
            comma = len(parts) if word == "," else None
        parts.append(" " if kind == "beside" else next(turn) if kind == "place" else word)
    text = "".join(parts).replace("%%", "%").lower().rstrip("; \n")
    return [_number(word) for word in re.findall(r"\d+(?:\.\d+)?|\w+|[^\w\s'\"`]", text)]


def _values(words: list, rest: list) -> list[str] | None:
    """The text of the value for each place in a statement: by turn, by number or by name. None where the values don't go with the places."""
    places = [word for kind, word in words if kind == "place"]
    if not places and not rest:
        return []
    if len(rest) != 1:  # none, or each value an argument of its own: conn.fetch("... $1", name)
        held = {"t": rest}
    else:
        held = rest[0] if {"t", "l", "d"} & {*rest[0]} else {"t": rest}
    (kind, values), = held.items()
    if kind == "d":
        by_name = {key["v"]: _text(value) for key, value in values if isinstance(key.get("v"), str)}
        asked = [re.sub(r"\W|(?<=\))s$", "", word) for word in places]
        return [by_name[name] for name in asked] if all(name in by_name for name in asked) else None
    numbered = [int(word[1:]) - 1 for word in places if word[1:].isdigit()]
    if numbered and len(numbered) == len(places) and all(0 <= at < len(values) for at in numbered):
        return [_text(values[at]) for at in numbered]
    return [_text(value) for value in values] if not numbered and len(places) == len(values) else None


def _text(value: dict) -> str:
    """A value as an f-string would write it."""
    (kind, val), = value.items()
    return re.sub(r",\)$", ")", str(_held(value))) if kind in ("l", "t", "d") else str(val) if kind in ("v", "frac", "date", "path") else \
        _number(str(val)) if kind in ("f", "dec") else val.replace("T", " ") if kind == "dt" else json.dumps(value, sort_keys=True)


def _held(value: dict):
    """A list, a tuple or a dict of plain values, from its record."""
    (kind, val), = value.items()
    if kind == "d":
        return {str(_held(name)): _held(one) for name, one in val}
    if kind in ("l", "t"):
        return [_held(one) for one in val] if kind == "l" else tuple(map(_held, val))
    return float(val) if kind == "f" else val


def same(a, b) -> bool:
    """Whether two statements (statement) ask the same. What a broken one asks, nobody can tell. Where one has a value written in that the other
    hands over, how it is written is no matter: ``id = {id}`` asks for a column of that name when it is a text, which is what the change mends."""
    if a is BROKEN or b is BROKEN or a.words == b.words:
        return True
    mended = a.places != b.places or any(kind == "value" and "'" in word for kind, word in (*a.words, *b.words))
    return mended and any(one == other for one in a.bare for other in b.bare)
