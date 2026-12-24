"""What this machine lacks and your code has where it runs for real: a program, a package, a file, an environment variable, an
answer at the keyboard, or from a program (llmproof starts none, and lets your code reach none that runs: _programs.py).

The harness records what each call asked for and went without (_harness.Lacks). A result that came of that says nothing about
the change, unless the other version asked for the same (outcomes.same_outcome). Here is how the engine tells which environment
variables a result rests on, and how a note names what was missing. Nothing here runs any of your code.
"""

from __future__ import annotations

import collections
import json
import re
from collections.abc import Collection, Iterable

from .outcomes import told

VARIABLE = re.compile(r"[A-Za-z_]\w*", re.ASCII)  # a name every system takes
FIRST, SECOND = 41300, 52400  # an environment variable's made-up value is one of the numbers from here on: valid as a port,
# too small to fill the memory, and long enough that a result rarely holds one by chance


def stand_ins(names: list[str], start: int) -> dict[str, str]:
    """A number of its own for each of these environment variables."""
    return {name: str(start + n) for n, name in enumerate(names)}


def each(outcome: dict | None) -> list[dict]:
    """A call's outcome, or the outcome of every call in a sequence of them (_harness.run_sequence)."""
    return [] if outcome is None else outcome["steps"] if outcome["k"] == "seq" else [outcome]


def _said(outcome: dict) -> str:
    """What a call did, as text: how it ended, what it returned or raised, what it left in its arguments, and the programs it asked
    for."""
    text = json.dumps({**{key: outcome.get(key) for key in ("k", "r", "x", "msg", "m")}, "told": told(outcome)}, sort_keys=True)
    return re.sub(r"0x[0-9a-fA-F]+", "0x", text)  # where in memory an object is


def rests_on(bare: dict, first: dict | None, second: dict | None, numbers: dict[str, str], needed: Collection[str],
             may: set[str]) -> set[str] | None:
    """Which environment variables that aren't set a call's result rests on, from the same call with each set to a number of its
    own (first; numbers: the number -> the variable) and to another one (second). None when only the second can say. needed: those
    your code reads as if they were always there (os.environ["X"]). may: those this call may have read.

    An error that goes away, or changes, was for want of one. In what a call returned, the number stands where None or "" did.
    Where your code puts something of its own there (os.environ.get("REGION") or "eu"), or only looks whether the variable is
    set, what it does without it is what it is meant to do, and compared like anything else."""
    if bare["k"] == "raise":
        return may if first is None or _said(first) != _said(bare) else set()
    if first is None or first["k"] != "ok":  # it goes on to do something else, and your code either caught the error or
        return may & set(needed)             # looked for the variable first
    filled, empty = _said(first), _said(bare)
    parts = re.split(f"({'|'.join(numbers)})", filled)
    if len(parts) > 1:
        shown = [numbers[number] for number in parts[1::2]]
        between = re.fullmatch("(.*?)".join(map(re.escape, parts[::2])), empty, re.DOTALL) if len(shown) <= 20 else None
        return {name for name, put in zip(shown, between.groups()) if put in ("", "None")} if between else set(shown)
    if filled == empty:
        return set()
    if second is None:
        return None
    return may if _said(second) != filled else set()  # made out of its value (a hash), or a flag: any value does the same


# ---------------------------------------------------------------- what a note says

_NEEDS = {
    "program": "the program {}, which isn't on this machine or failed",
    "answer": "an answer from the program {}, which llmproof doesn't start",
    "package": "the package {}, which isn't installed here",
    "library": "the library {}, which isn't on this machine",
    "graphics card": "a graphics card, which this machine lacks or which isn't set up here",
    "machine": "an answer from {}, which llmproof doesn't let your code reach",
    "service": "the service at {}, which llmproof doesn't let your code reach",
    "application": "the application {}, which llmproof doesn't let your code reach",
    "device": "{}, which llmproof doesn't let your code reach",
    "database": "the database {}, which has no tables here",
    "keyboard": "an answer at the keyboard, which a check can't give",
    "arguments": "a command-line argument, which a call isn't given",
    "time zones": "the time zone database, which isn't installed here (tzdata)",
    "locale": "a locale this machine doesn't have",
    "display": "a display, which a check doesn't have",
    "browser": "{}, which only a browser has",
    "context": "a web framework's {} context, which a call alone isn't given",
    "message": "what takes messages at {}, which llmproof doesn't let your code reach",
    "link": "the link {} to a file or a folder, which llmproof doesn't make",
    "permission": "what Node's permission model keeps from it ({})",
    "large file": "the file {}, which is too big for llmproof to copy",
    "attached": "a database whose name only the statement works out ({}), which llmproof can't copy",
    "kept file": "the file {}, which llmproof keeps from your code, as it may hold secrets or is too big to copy",
    "shared file": "the file {}, which another process your code started may have changed",
}


BEYOND = ("service", "application", "device", "display")  # what your machine may have, and a call on made-up values never gets


def named(calls: Iterable[Iterable], hidden: Collection[str] = ()) -> str:
    """What calls went without, for a note: "the program ffprobe, which isn't on this machine or failed". calls: the [kind,
    name] pairs of each. The two that most of them lack are named. hidden: the variables llmproof keeps from your code."""
    counts: collections.Counter = collections.Counter()  # variables, however many, are one thing
    unset: collections.Counter = collections.Counter()
    for lacks in calls:
        unset.update(name for kind, name in lacks if kind == "variable")
        counts.update({(kind, "" if kind == "variable" else name) for kind, name in lacks})
    said = []
    for kind, name in sorted(counts, key=lambda key: (-counts[key], key))[:2]:
        if kind == "variable":
            said.append(variables(sorted(unset, key=lambda one: (-unset[one], one)), hidden))
        else:
            said.append(_file(name, kind) if kind in ("file", "project file") else _NEEDS[kind].format(name))
    return ", or ".join(said)


def variables(names: list[str], hidden: Collection[str] = ()) -> str:
    """Environment variables that aren't set, for a note, or those llmproof hides, with how to let them through."""
    known = {name.upper() for name in hidden}
    kept = [name for name in names if name.upper() in known]
    listed = kept or names
    one = len(listed) == 1
    text = " and ".join(listed) if len(listed) < 3 else f"{', '.join(listed[:2])} and {len(listed) - 2} more"
    text = f"the environment variable{'' if one else 's'} {text}, which "
    if not kept:
        return text + f"{'isn' if one else 'aren'}'t set here"
    return text + (f"llmproof hides from your code as {'it looks like a secret' if one else 'they look like secrets'} ("
                   f"{' '.join(f'--keep-env {name}' for name in kept[:3])} lets {'it' if one else 'them'} through)")


def _file(name: str, kind: str) -> str:
    if name.startswith(("~/", "/")) or name[1:2] == ":":
        return f"the file {name}, which isn't on this machine"
    return f"the file {name}, which {'git ignores and ' if kind == 'project file' else ''}isn't in your project"
