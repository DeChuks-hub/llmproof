"""Comparing what code did on the same input, and saying it in plain words."""

from __future__ import annotations

import collections
import csv
import json
import math
import re
import shlex
from pathlib import Path
from typing import Callable

from . import told as told_mod
from . import varying
from .inuse import its_own
from .told import CUT

# Errors that code raises by accident, not on purpose. A crash with one of these on an
# input that matches every type hint is a bug report the developer cannot argue with.
ACCIDENTAL_ERRORS = {("builtins", n) for n in ("IndexError", "KeyError", "ZeroDivisionError", "AttributeError",
                                                  "TypeError", "UnboundLocalError", "NameError", "AssertionError",
                                                  "StopIteration")} | {("decimal", "DivisionByZero")}


def _close(x: float, y: float) -> bool:
    if math.isnan(x) and math.isnan(y):  # nan is close to nothing, itself included; both nan is one result
        return True
    return math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12)  # an infinity is close only to itself


def by_key(pairs: list) -> dict[str, dict]:
    """What a recorded dict holds, by the text of each key. A key left out of it (told.CUT) is none: all of them read alike, and the sort put
    them where another has its place."""
    return {json.dumps(key): one for key, one in pairs if key != CUT}


def in_part(recorded: dict) -> bool:
    """Whether a dict, or an object with its attributes, was too large to record whole. What it lacks may be among what was left out."""
    (kind, val), = recorded.items()
    held = val[2] if kind == "o" else val[3] if kind == "exc" and len(val) > 3 else recorded
    return held == CUT or held is not None and any(key == CUT for key, _ in held.get("d", ()))


def attributes(recorded: dict) -> dict[str, dict] | None:
    """What a recorded object of a class holds, by attribute; None for any other value, or where no more than its class is known."""
    (kind, val), = recorded.items()
    held = val[2] if kind in ("o", "dc") else val[3] if kind == "exc" and len(val) > 3 else None  # what it holds is known of your errors alone
    if kind != "dc":
        return {str(name.get("v")): one for name, one in held["d"] if name != CUT} if held and "d" in held else None
    return held


def outside(recorded, yours: Callable[[str], bool]):
    """A recording without what objects of your classes keep to themselves (its_own): what code outside the class goes by. ``yours``: whether
    a module, by its name, is one of yours. The private attributes of a library's object stay: its code is the same in both versions, so it
    was handed something else."""
    if isinstance(recorded, list):
        return [outside(one, yours) for one in recorded]
    if not isinstance(recorded, dict):
        return recorded
    (kind, val), *more = recorded.items() or [("", None)]
    if more or not isinstance(val, list):
        return {name: outside(one, yours) for name, one in recorded.items()}
    if (kind in ("o", "dc") or kind == "exc" and len(val) > 3) and yours(val[0]):
        *first, held = val
        if kind == "dc":
            val = [*first, {name: one for name, one in held.items() if not its_own(name)}]
        elif held and "d" in held:
            val = [*first, {"d": [[name, one] for name, one in held["d"] if name == CUT or not its_own(str(name.get("v")))]}]
    val = [outside(one, yours) for one in val]
    return {kind: sorted(val, key=_text_of) if kind in ("s", "fs", "d") else val}  # as they are recorded, in order


def _text_of(recorded) -> str:
    return json.dumps(recorded, sort_keys=True)


def only_inside(a: dict, b: dict, declared: bool, yours: Callable[[str], bool]) -> bool:
    """Whether two outcomes that differ (same_outcome) do so only in what objects keep to themselves (outside). What that comes to, calls
    of their classes tell (inuse.asked)."""
    before, after = ({**one, **{name: outside(one[name], yours) for name in ("r", "m") if name in one}} for one in (a, b))
    return same_outcome(before, after, declared) is not False


_KEPT = {"t": "l", "fs": "s"}  # in a private attribute, a tuple does for a list


def _sort(recorded: dict) -> str:
    """What sort of thing a private attribute holds. One that a change turned from None or a list into something else says how the class
    keeps what it knows, and not that it knows something else."""
    (kind, val), = recorded.items()
    if kind == "v":
        return "f" if type(val) is int else type(val).__name__  # 2 does for 2.0
    return f"{val[0]}.{val[1]}" if kind in ("o", "dc", "nt", "exc") else _KEPT.get(kind, kind)


def _same_object(a: dict, b: dict, private: bool) -> bool:
    """Whether code that reads the first of two objects finds the same in the second: they are of one class, and hold the same under each
    name that the first has. One more attribute breaks nothing that was there. A private one is the class's own affair: it may go, or be
    kept in another way (_sort), and only something else in the same place counts."""
    (one,), (two,) = a.values(), b.values()
    if one[:2] != two[:2] or CUT in (one[2], two[2]):
        return one[:2] == two[:2]
    mine, theirs, unsaid = attributes(a), attributes(b), in_part(b)
    if mine is None or theirs is None:
        return mine is theirs
    for name, value in mine.items():
        own = private or name.startswith("_")
        if name not in theirs:
            if not own and not unsaid:
                return False
        elif not same_value(value, theirs[name], own):
            return False
    return True


def same_value(a: dict, b: dict, private: bool = False) -> bool:
    """Whether code that reads the first of two recorded values finds the same in the second: as Python's ``==`` would see them (floats with
    a tiny tolerance), and of an object what it holds, where ``==`` often sees another object and nothing more (_same_object). ``private``:
    they are what a private attribute holds."""
    (ka, va), = a.items()
    (kb, vb), = b.items()
    if CUT in (a, b) or private and _sort(a) != _sort(b):
        return True
    if "cycle" in (ka, kb):  # an object, or a list, that holds itself: compared where it does
        kind = kb if ka == "cycle" else ka
        return kind in ("l", "t", "d") or kind in ("o", "dc", "cycle") and va[:2] == vb[:2]
    if ka in ("o", "dc") and kb in ("o", "dc"):  # [module, class, attributes, or None when only the class is known]
        return _same_object(a, b, private)
    if ka == "t" and kb == "nt":  # (1, 2) that is a Pair(1, 2) now
        kb, vb = "t", vb[2]
    if private:
        ka, kb = _KEPT.get(ka, ka), _KEPT.get(kb, kb)
    if varying.VARIES in (ka, kb):  # it differs from call to call in one of the versions, or in both, or is worded for a reader
        return varying.same(varying.stays(a), varying.stays(b))
    if ka != kb:
        if {ka, kb} == {"v", "f"}:  # 2 == 2.0
            number = va if ka == "v" else vb
            other = float(vb if ka == "v" else va)
            return isinstance(number, int) and _close(float(number), other)
        return False
    if ka == "f":
        return _close(float(va), float(vb))
    if ka in ("s", "fs") and CUT in (*va, *vb):  # which of them were left out, nobody knows
        return len(va) == len(vb)
    if ka in ("l", "t", "s", "fs", "it"):
        return len(va) == len(vb) and all(same_value(x, y, private) for x, y in zip(va, vb))
    if ka == "d" and (in_part(a) or in_part(b)):
        mine, theirs = by_key(va), by_key(vb)
        return len(va) == len(vb) and all(same_value(one, theirs[key], private) for key, one in mine.items() if key in theirs)
    if ka == "d":
        return len(va) == len(vb) and all(same_value(k1, k2) and same_value(v1, v2, private)
                                          for (k1, v1), (k2, v2) in zip(va, vb))
    if ka == "new":  # a call that makes an object: [module, class, {argument: value}]
        return va[:2] == vb[:2] and set(va[2]) == set(vb[2]) and all(same_value(va[2][k], vb[2][k]) for k in va[2])
    if ka == "exc":  # [module, class, text, and of an error of yours what it holds]
        return va[:3] == vb[:3] and (min(len(va), len(vb)) < 4 or _same_object(a, b, private))
    if ka == "nt":
        return va[:2] == vb[:2] and len(va[2]) == len(vb[2]) and all(same_value(x, y, private) for x, y in zip(va[2], vb[2]))
    if ka == "trunc":
        return True
    if ka in ("nd", "ng"):  # [dtype, (shape,) values]: floats in an array as floats anywhere
        return va[:-1] == vb[:-1] and same_value(va[-1], vb[-1])
    if ka == "calls":  # a Mock's [count, [[args, kwargs], ...], and of a method llmproof made what it gives, if that was told something]
        if told_mod.new(va) or told_mod.new(vb):
            return True
        gives, others = (calls[2].get("gives") if len(calls) > 2 else None for calls in (va, vb))
        return told_mod.same_calls(va, vb, same_value) and told_mod.awaited(va) == told_mod.awaited(vb) and (
            gives is None or others is None or same_value(gives, others))
    return va == vb


def _same_mutations(a, b) -> bool:
    a, b = a or {}, b or {}
    return set(a) == set(b) and all(same_value(a[k], b[k]) for k in a)


def same_outcome(a: dict | None, b: dict | None, declared: bool = True) -> bool | None:
    """Whether two outcomes show the same behaviour; None when they cannot be compared.

    ``a`` is the reference (the old code, or your current code when checking a
    mutant). On inputs whose types were guessed rather than declared, the
    reference raising an error means the input was probably invalid, so the
    pair is not compared. Nor is one where a version went without something this
    machine lacks that the other never asked for (missing): of a result that rests
    on what a program would have said, only the commands are compared.
    """
    if a is None or b is None or a["k"] in ("skip", "timeout") or b["k"] in ("skip", "timeout"):
        return None
    lost = missing(a, b)
    if any(kind != ANSWER for kind, *_ in lost) or not declared and a["k"] == "raise" and not rests(a):
        return None
    if asks_otherwise(a, b):
        return False
    if lost:
        return None
    if a["k"] != b["k"]:
        return False
    if a["k"] == "raise":  # the same error, and the callbacks it was handed called alike before it (its retries)
        return a["x"] == b["x"] and same_error(a, b) and _same_mutations(a.get("m"), b.get("m")) and same_printed(a.get("out", ""), b.get("out", "")) and not files_apart(a, b)
    alike, then, now = same_value(a["r"], b["r"]), a.get("m"), b.get("m")
    if alike and _same_mutations(then, now):
        return same_printed(a.get("out", ""), b.get("out", "")) and not files_apart(a, b)
    return None if told_mod.left_out(then, now, same_value) or alike and told_mod.elsewhere(then, now, same_value) else False


def same_error(a: dict, b: dict) -> bool:
    """Whether the code that catches the first of two errors of a class finds the same in the second: what each holds by attribute, its
    words aside (_harness._carried). One more attribute breaks nothing."""
    return "e" not in a or "e" not in b or same_value(a["e"], b["e"])


_NUMBER = re.compile(r"(?<![\w.])-?\d+\.\d+(?:e[-+]?\d+)?(?![\w.])")
_BRACES = re.compile(r"\{[^{}]*\}")


def same_printed(a: str | None, b: str | None) -> bool:
    """Whether two calls printed the same (_harness.Printed): None, what no two calls print alike, says nothing. A number written out in
    full may differ in its last digits, as sums made in another order do, a set or a dict in the order of its parts, and a line in
    the blanks at its end, which nobody sees."""
    if a is None or b is None or a == b:
        return True
    a, b = (re.sub(r"[ \t]+(?=\n|$)", "", text) for text in (a, b))
    if a == b:
        return True
    if "{" in a and "{" in b:
        a, b = _parts_in_order(a), _parts_in_order(b)
    if _NUMBER.sub("0", a) != _NUMBER.sub("0", b):
        return False
    return all(x == y or max(len(x), len(y)) >= 14 and _close(float(x), float(y)) for x, y in zip(_NUMBER.findall(a), _NUMBER.findall(b)))


def _parts_in_order(text: str) -> str:
    """A text with the parts of each {...} in it in the order of the alphabet."""
    while (inner := _BRACES.search(text)) is not None:
        parts = sorted(part.strip() for part in inner[0][1:-1].split(","))
        text = f"{text[:inner.start()]}\0{', '.join(parts)}\1{text[inner.end():]}"
    return text


_A_LOG = re.compile(r"\.log(?:\.\d+)?$", re.IGNORECASE)


def files_apart(a: dict, b: dict) -> list[str]:
    """The files that one of two calls left otherwise than the other did (_files.View.contents), by name. Where the second's function also
    writes files that the first's never does ("adds"), a cache say, those take nothing away and don't count. Nor does a log."""
    then, now = a.get("files") or {}, b.get("files") or {}
    names = [*then, *(name for name in now if name not in then and not b.get("adds"))]
    return [name for name in names if not _A_LOG.search(name) and not _same_file(name, then.get(name), now.get(name))]


def _same_file(name: str, a: list | None, b: list | None) -> bool:
    if a == b:
        return True
    if a is None or b is None or a[0] != "text" or b[0] != "text":
        return a is not None and b is not None and "other" in (a[0], b[0]) and "gone" not in (a[0], b[0])
    return _same_text(name, a[1].rstrip(), b[1].rstrip())


def _same_text(name: str, a: str, b: str) -> bool:
    """Whether two files say the same: JSON by its values, a table by its cells, any other text as same_printed reads it."""
    if same_printed(a, b):
        return True
    if name.lower().endswith((".csv", ".tsv")):
        try:
            one, other = ([*csv.reader(text.splitlines(), delimiter="\t" if name.lower().endswith(".tsv") else ",")] for text in (a, b))
            return same_printed(json.dumps(one), json.dumps(other))
        except csv.Error:
            return False
    try:
        one, other = json.loads(a), json.loads(b)
    except ValueError:
        return False
    return isinstance(one, (dict, list)) and same_printed(json.dumps(one, sort_keys=True), json.dumps(other, sort_keys=True))


ANSWER = "answer"  # the kind of lack that is what a program would have said or written: llmproof starts none (_programs.py)


def rests(outcome: dict) -> bool:
    """Whether what a call did rests on what a program would have said: its commands are known only up to there."""
    return any(kind == ANSWER for kind, *_ in outcome.get("lacks") or ())


def missing(a: dict, b: dict) -> list:
    """What one of two calls did what it did for want of, and the other never asked for, as [kind, name] pairs: a program,
    a file, an environment variable (_harness.Lacks). Where the code runs for real it is there, so the two can't be
    compared. Where both asked for it, each went without, and what differs is what the code does then. What a program would
    have said is always missing: who asked for it says nothing about what the code does with it."""
    found = [lack for one, other in ((a, b), (b, a)) for lack in one.get("lacks") or ()
             if lack[0] == ANSWER or lack not in (other.get("asked") or ())]
    unsaid = a.get("unsaid") or "", b.get("unsaid") or ""  # what the module of each looked at as it loaded
    return found if unsaid[0] == unsaid[1] else [*found, [ANSWER, unsaid[0] or unsaid[1]]]


# ---------------------------------------------------------------- the programs a call asked for

# What Python's own library does as well as a program would: a change from one to the other changes nothing. The first only look, or
# make what does no harm
_MILD = {"mkdir", "md", "touch", "cat", "type", "echo", "printf", "ls", "dir", "grep", "head", "tail", "wc", "sort", "uniq", "cut",
         "awk", "date", "pwd", "basename", "dirname", "realpath", "readlink", "stat", "du", "df", "test", "[", "true", "sleep",
         "clear", "cls", "pause", "md5sum", "sha1sum", "sha256sum", "shasum", "diff", "cmp", "env", "which", "whoami", "hostname"}
_PYTHONS_TOO = {"rm", "rmdir", "rd", "del", "erase", "cp", "copy", "xcopy", "robocopy", "mv", "move", "ren", "ln", "chmod", "chown",
                "find", "sed", "tee", "tar", "zip", "unzip", "gzip", "gunzip", "curl", "wget"}
# Words that say a program does something, and not just tells: `git push`, `docker rm`, `curl -X POST`
_ACTS = {"add", "apply", "build", "checkout", "chmod", "chown", "clean", "clone", "commit", "copy", "cp", "create", "dd", "delete",
         "deploy", "destroy", "disable", "down", "drop", "enable", "exec", "import", "init", "install", "kill", "link", "load", "mail",
         "make", "merge", "mount", "move", "mv", "notify-send", "patch", "post", "prune", "publish", "pull", "push", "put", "reboot",
         "rebase", "reload", "remove", "rename", "reset", "restart", "restore", "revert", "rm", "rmdir", "rmi", "rsync", "run", "save",
         "scale", "scp", "send", "sendmail", "set", "shutdown", "start", "stash", "stop", "submit", "switch", "sync", "tag", "terminate",
         "umount", "uninstall", "unlink", "unset", "up", "update", "upgrade", "upload", "write"}
_IN_ORDER = {"find", "convert", "magick", "mogrify", "ffmpeg", "sox", "test", "["}  # programs that do what their words say in turn
_SIGNALS = {"1": "HUP", "2": "INT", "3": "QUIT", "6": "ABRT", "9": "KILL", "10": "USR1", "12": "USR2", "15": "TERM", "18": "CONT",
            "19": "STOP"}
_OPENS = {"xdg-open", "open", "start"}


def _words(command: str) -> tuple[str, list[str]]:
    """The folder a command runs in ("": your project's own) and its words, alike however your code gives them."""
    text, written, said = command.partition(" <<< ")
    try:
        words = shlex.split(text)
    except ValueError:  # a text cut short
        return "", [command]
    folder = ""
    if len(words) > 3 and words[0] == "cd" and words[2] == "&&":
        folder, words = words[1], words[3:]
    program = re.fullmatch(r"(py)(?:thon)?w?[\d.]*|(pip)[\d.]+|(node)js", words[0]) if words else None
    if program:
        words = ["python" if program[1] else program[2] or program[3], *words[1:]]
    if words[:2] == ["python", "-m"] and len(words) > 2:
        words = words[2:]
    elif words[:1] == ["docker-compose"]:
        words = ["docker", "compose", *words[1:]]
    elif words[:2] == ["git", "-C"] and len(words) > 3:
        folder, words = f"{folder}/{words[2]}".lstrip("/"), ["git", *words[3:]]
    elif words[:1] == ["kill"] and len(words) > 1:
        sign = re.fullmatch(r"-(?:SIG)?(\w+)", words[1])
        words = ["kill", f"-{_SIGNALS.get(sign[1], sign[1])}", *words[2:]] if sign else ["kill", "-TERM", *words[1:]]
    elif words and words[0] in _OPENS:
        words = ["open", *(words[1:-3] if words[-3:] == ["in", "a", "browser"] else words[1:])]
    parted: list[str] = []
    for word in words:
        value = re.fullmatch(r"(--[\w-]+)=(.*)|(-[A-Za-z])(\d+)", word, re.DOTALL)
        parted += [part for part in value.groups() if part is not None] if value else [word]
    return folder, [*parted, *([f"<<<{said}"] if written else [])]


def _alike(one: tuple[str, list[str]], other: tuple[str, list[str]]) -> bool:
    """Whether two commands may well be one, its flags given another way: in another order, a short one by its long name, several
    in one word. A program reads them as it likes, so nobody can tell. Not where it does what they say in turn."""
    if one == other:
        return True
    if one[0] != other[0] or not one[1] or one[1][:1] != other[1][:1] or one[1][0] in _IN_ORDER:
        return False
    first, second = _by_letters(one[1], other[1]), _by_letters(other[1], one[1])
    if sorted(first) == sorted(second) and _free(first) == _free(second):
        return True
    return _with_flags(first) == _with_flags(second)


def _by_letters(words: list[str], other: list[str]) -> list[str]:
    """A command's words, each flag that the other command hasn't as its letters: -am as -a and -m, --all as -a where that one has
    an -a that this one hasn't."""
    letters = {f"-{letter}" for word in other if re.fullmatch(r"-[A-Za-z]+", word) and word not in words for letter in word[1:]}
    found: list[str] = []
    for word in words:
        if word in other or not re.fullmatch(r"--?[A-Za-z][\w-]*", word):
            found.append(word)
        elif word.startswith("--"):
            found.append(word[1:3] if word[1:3] in letters else word)
        else:
            found += [f"-{letter}" for letter in word[1:]]
    return found


def _free(words: list[str]) -> list[str]:
    return [word for word in words if word[:1] != "-"]


def _with_flags(words: list[str]) -> tuple:
    """Each flag with the word after it, which may be its value, and the words that come after none."""
    pairs: collections.Counter = collections.Counter()
    free = []
    for before, word, after in zip(["", *words], words, [*words[1:], "-"]):
        if word[:1] == "-":
            pairs[word, after if after[:1] != "-" else ""] += 1
        elif before[:1] != "-":
            free.append(word)
    return pairs, free


def told(outcome: dict) -> list[str]:
    """The commands a call gave other programs, none of which started."""
    return (outcome.get("ran") or {}).get("told") or []


def is_a_call(command: str) -> bool:
    """Whether it is what a package was to do to your machine, as the call of it (pyautogui.click(10, 20)), and no program's command."""
    return re.match(r"[\w.]+\(", command) is not None and command.endswith(")")


def looked(outcome: dict) -> list[str]:
    """And those of programs that only look, which did start, where they are here."""
    return (outcome.get("ran") or {}).get("looked") or []


def how(outcome: dict) -> set[str]:
    """How your code gave them (_harness._ran)."""
    return {*((outcome.get("ran") or {}).get("how") or ())}


def repeats(a: dict, b: dict) -> bool:
    """Whether a call did the same thing again, as far as anyone can tell: where it rests on what a program would have said, it
    asked for the same ones."""
    return same_outcome(a, b) is True or rests(a) and rests(b) and told(a) == told(b)


def questions(outcome: dict) -> list[str]:
    """The commands whose answer the call read, and which may do nothing but give it, as far as your code's own words say:
    `docker ps`, and not `docker rm`. A word the caller gave says nothing: `ffprobe dd` is about a file called dd."""
    ran = outcome.get("ran") or {}
    given = ran.get("given") or ()
    return [command for command in ran.get("read") or ()
            if not _ACTS.intersection(word.lstrip("-").lower() for word in _words(command)[1][:6] if word not in given)]


def asks_otherwise(a: dict, b: dict) -> bool | None:
    """Whether two calls plainly ask for different programs, or ask one for something else. ``a`` is the reference, as in
    same_outcome. The same thing said another way isn't: Python's own library in a program's place, no shell where one read the
    command, another name for a program or a flag. None where nobody can tell: a question put otherwise may well get the same
    answer (questions)."""
    if told(a) == told(b):
        return False if told(a) else None
    was, is_ = how(a), how(b)
    if "others" in was | is_ or "package" in was ^ is_:  # a process of its own, or a package, asks in its own way
        return None
    before, now = ([_words(command) for command in (sorted if "thread" in was | is_ else list)(told(side))] for side in (a, b))
    for side, outcome in ((before, a), (now, b)):
        for question in map(_words, questions(outcome)):
            if question in side:
                side.remove(question)
    wrote = {*(b.get("wrote") or ())} - {*(a.get("wrote") or ())}
    for group, harmless in ((_MILD, True), (_PYTHONS_TOO, bool(a.get("wrote")))):
        counts = [sum(words[0] in group for _, words in side) for side in (before, now)]
        if counts[0] > counts[1] or counts[0] < counts[1] and harmless:
            before, now = ([one for one in side if one[1][0] not in group] for side in (before, now))
    known = min((len(side) for side, outcome in ((before, a), (now, b)) if rests(outcome)), default=max(len(before), len(now)))
    before, now = before[:known], now[:known]
    if not (before or now) or len(now) < len(before) and wrote:  # it makes the file itself
        return None
    if len(before) == len(now) and ("varies" in was | is_ or all(map(_alike, before, now))):
        return False
    return not ("shell" in was - is_ and _as_read(before, now))


def _as_read(before: list, now: list) -> bool:
    """Whether the commands a shell read may be those your code gives without one now: the shell takes quotation marks away, and puts
    something else in the place of $HOME or *.png."""
    texts = [" ".join(" ".join([folder, *words]) for folder, words in side) for side in (before, now)]
    if re.search(r"[*?$`~\[]", texts[0]):
        return [words[0] for _, words in before] == [words[0] for _, words in now]
    return re.sub(r"[^\w./-]", "", texts[0]) == re.sub(r"[^\w./-]", "", texts[1])


def ran(outcome: dict, other: dict) -> str:
    """'ran `git push`', 'ran no program', 'ran 12 programs, the 3rd `npm publish`': what a call asked other programs for, from
    where it parts from what another one did."""
    mine, others = told(outcome), told(other)
    if not mine:
        only = looked(outcome)
        return f"ran only `{around(only[0])}`{f' and {len(only) - 1} more' if len(only) > 1 else ''}" if only else "ran no program"

    def shown(at: int) -> str:
        return f"`{around(mine[at], others[at] if at < len(others) else '')}`"

    if len(mine) == 1 or len(mine) <= 3 and len(others) <= 3:
        said = [shown(at) for at in range(len(mine))]
        return "ran " + ", ".join(said[:-1]) + (" and " if len(said) > 1 else "") + said[-1]
    at = min(parts(mine, others), len(mine) - 1)
    nth = {1: "st", 2: "nd", 3: "rd"}.get((at + 1) % 10 if (at + 1) % 100 not in (11, 12, 13) else 0, "th")
    return f"ran {len(mine)} programs, the {'last' if at == len(mine) - 1 else f'{at + 1}{nth}'} {shown(at)}"


def parts(one: list | str, other: list | str) -> int:
    """How far two lists, or two texts, are the same."""
    return next((at for at, pair in enumerate(zip(one, other)) if pair[0] != pair[1]), min(len(one), len(other)))


def around(command: str, other: str = "", limit: int = 160) -> str:
    """A command, cut to what is around the place where it parts from another one."""
    text, beside = " ".join(command.split()), " ".join(other.split())
    if len(text) <= limit:
        return text
    start = max(0, min(parts(text, beside) - 40, len(text) - 100))
    if start < 50:
        return text[:limit - 3] + "..."
    return f"{text[:40]}...{text[start:start + 100]}" + ("" if start + 100 >= len(text) else "...")


def is_crash(outcome: dict | None, root: Path) -> bool:
    """An accidental error (not a deliberate ``raise``) thrown from the project's own code, and not for want of something
    this machine lacks."""
    if not outcome or outcome["k"] != "raise" or outcome.get("deliberate") or outcome.get("lacks") or outcome.get("unsaid"):
        return False
    if tuple(outcome["x"]) not in ACCIDENTAL_ERRORS or not outcome.get("at"):
        return False
    return in_project(outcome["at"][0], root)


# What a changed function's new version may raise by accident where its old version returned. ValueError counts here
# (int('-10.0') in astropy-14508's wrong patch): the old version took the same input, so the input was fine.
REGRESSION_ERRORS = ACCIDENTAL_ERRORS | {("builtins", n) for n in ("ValueError", "OverflowError", "RecursionError")}


def crashes_where_it_returned(before: dict | None, now: dict | None, root: Path) -> bool:
    """The new version raises by accident, in the project's own code (not from a raise statement), where the old
    version returned: a crash no task asks for, even one that asks to change the function."""
    if not before or before["k"] != "ok" or not now or now["k"] != "raise" or now.get("deliberate") or rests(now):
        return False
    if tuple(now["x"]) not in REGRESSION_ERRORS or not now.get("at"):
        return False
    return in_project(now["at"][0], root)


def ends_a_crash(before: dict | None, now: dict | None, root: Path) -> bool:
    """The old version crashed by accident on this input, so it had no behaviour there to keep: average([]) divided by zero, say.
    A test that pins such a crash is one nobody would write."""
    return is_crash(before, root) and (now or {}).get("k") in ("ok", "raise")


def in_project(filename: str, root: Path) -> bool:
    if "<frozen " in filename:  # Python's own: a relative path, which any folder would hold
        return False
    try:
        path = Path(filename).resolve()
        rel = path.relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return not any(part in (".venv", "venv", "env", "site-packages", "node_modules") for part in rel.parts)


def exception_name(outcome: dict) -> str:
    module, name = outcome["x"]
    return name if module == "builtins" else f"{module}.{name}"


def describe(outcome: dict | None, value_text) -> str:
    """'returned 22.5', 'raised ValueError: rate must be positive', 'did not finish within the time limit'."""
    if outcome is None:
        return "was not run"
    kind = outcome["k"]
    if kind == "ok":
        return f"returned {value_text(outcome['r'])}"
    if kind == "raise":
        msg = outcome.get("msg") or ""
        return f"raised {exception_name(outcome)}" + (f": {_short(msg)}" if msg else "")
    if kind == "timeout":
        return "did not finish within the time limit"
    return outcome.get("why", "could not be run")


def present(described: str) -> str:
    """'returned 25.0' -> 'returns 25.0', for sentences about the code as it is now."""
    for past, now in (("returned ", "returns "), ("raised ", "raises "), ("ran ", "runs "), ("printed ", "prints "), ("wrote ", "writes "), ("removed ", "removes ")):
        if described.startswith(past):
            described = now + described[len(past):]
            break
    result, both, programs = described.rpartition(", and ran ")
    return f"{result}, and runs {programs}" if both else described


def _short(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."
