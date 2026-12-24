"""JavaScript and TypeScript: the same proof as for Python, for the functions a change touched in
.js, .mjs, .cjs, .ts, .mts and .cts files.

llmproof runs your project's own Node (22.18 or later, which runs TypeScript by removing its
types, or transformed when it has enums, namespaces or parameter properties, which removing types
can't run). Its harness imports each changed module, says where every exported function, class and
method sits in the file, and calls the changed ones on planned inputs. Those come from your
TypeScript types or JSDoc tags, from literal calls in your tests, from numbers the code compares
against, and from values the intent names. The old version runs the same inputs, in the same folder,
where it finds each file the change touched as the old commit has it:

- a difference is a behaviour change;
- a new, fully typed function that trips over its own inputs (an error Node itself raised, such
  as "Cannot read properties of undefined") has crashed on a valid input.

Every finding is a node:test file, run twice on your code, and on the old code where that matters.

What llmproof calls changes nothing of yours: each call works on copies of your files, starts no
program, and reaches nothing outside its own process (_jsguard.mjs), in the harness and in every
proof. Node's own permission model stands behind that: it refuses any write outside llmproof's
temporary folder, and any program.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import random
import re
import shutil
import time
import urllib.parse
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import gitdiff, jsuses, lacks, outcomes, sandbox

JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
_TESTS = re.compile(r"(^|/)(__tests__|tests?|spec|e2e)/|\.(test|spec)\.[cm]?[jt]s$")
_GENERATED = re.compile(r"(^|/)(dist|build|out|coverage|vendor)/|\.min\.js$|\.d\.[cm]?ts$")
MIN_NODE = (22, 18)
# TypeScript with no JavaScript under it (an enum, a namespace, a parameter property): removing types can't run it,
# and Node says so with this code. Node 22.7 and later run it transformed, with this flag.
TRANSFORM_ONLY = "ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX"
TRANSFORM_FLAG = "--experimental-transform-types"
# llmproof's own module resolution (_jsresolve.mjs): the harness runs with it, and the findings' tests with its copy,
# HOOK_FILE in their folder. Imports reach a .ts file the way TypeScript writes them, and a package only the program
# that runs the code provides (vscode, say) gets a stand-in; each input that used one is left out ("k": "host").
HOOK_FILE = "llmproof-resolve.mjs"
RESOLVER = Path(__file__).with_name("_jsresolve.mjs")
COMPILES = "const COMPILE = process.env.LLMPROOF_COMPILE !== undefined;"  # its own line, which a finding's copy settles
# The packages it finds a compiler in, first to last, and the versions with one: TypeScript 7 has no function that compiles
# one file, and jiti 1 reads no JSX.
COMPILERS = {"typescript": range(2, 7), "jiti": range(2, 100)}
# What Node says of a file it can't run as it is written, and a build can: JSX, a decorator, a type imported like a value, what
# only a CommonJS module has. Where the compiled file fails too, its own error is the one that says why.
_NOT_AS_WRITTEN = re.compile(r"^SyntaxError|Unknown file extension|ES module scope|not supported in strip-only mode")
# What keeps a call off your machine (_jsguard.mjs): each finding's test imports a copy of it first, GUARD_FILE beside it,
# which puts all in place as it loads.
GUARD_FILE = "llmproof-guard.mjs"
GUARD = Path(__file__).with_name("_jsguard.mjs")
IN_PLACE = """
// ------------------------------------------------------------------ for the tests beside this file, as each loads it

const COPIES = real.mkdtempSync(path.join(os.tmpdir(), 'llmproof-proof-'));
process.on('exit', () => {
  try {
    process.chdir(os.tmpdir());
    real.rmSync(COPIES, { recursive: true, force: true });
  } catch {
    // a file that is still open: the system's temporary folder keeps it
  }
});
guard({
  root: fileURLToPath(new URL(%(root)s, import.meta.url)),
  folder: new URL(import.meta.url).searchParams.get('folder') ?? '.',
  copies: COPIES,
  shared: %(shared)s,
  old: process.env.LLMPROOF_OLD ? JSON.parse(real.readFileSync(process.env.LLMPROOF_OLD, 'utf8')) : null, // llmproof's own run on the old commit
});
"""
# Globals the program that runs JavaScript provides and Node doesn't: a browser's (its window, document, storage and DOM
# classes), a worker's, a browser extension's, a few host programs', and two a page's script tags often load. In a
# TypeScript file, or a package's, any missing name counts: TypeScript accepts only names declared somewhere (in the
# DOM's types, @types/chrome, a bundler's `declare const __VERSION__`), so the one it names is the runtime's to provide.
RUNTIME_GLOBALS = frozenset("""
    window document location history screen frames parent top opener self localStorage sessionStorage indexedDB caches
    cookieStore alert confirm prompt scrollTo scrollBy scrollX scrollY pageXOffset pageYOffset innerWidth innerHeight
    outerWidth outerHeight devicePixelRatio visualViewport screenX screenY screenLeft screenTop getComputedStyle
    matchMedia getSelection requestAnimationFrame cancelAnimationFrame requestIdleCallback cancelIdleCallback
    customElements postMessage importScripts XMLHttpRequest FileReader FileList Image Audio Option DOMParser
    XMLSerializer DOMRect DOMMatrix IntersectionObserver ResizeObserver MutationObserver Element HTMLElement SVGElement
    Node NodeList HTMLCollection Document Window DocumentFragment ShadowRoot Text Comment Range Selection
    HTMLInputElement HTMLTextAreaElement HTMLSelectElement HTMLButtonElement HTMLFormElement HTMLAnchorElement
    HTMLImageElement HTMLCanvasElement HTMLVideoElement HTMLAudioElement HTMLMediaElement HTMLDivElement
    HTMLSpanElement HTMLIFrameElement HTMLTemplateElement HTMLTableElement HTMLLabelElement HTMLOptionElement
    HTMLDialogElement HTMLBodyElement HTMLHeadElement KeyboardEvent MouseEvent PointerEvent TouchEvent FocusEvent
    InputEvent WheelEvent DragEvent ClipboardEvent UIEvent AnimationEvent TransitionEvent SubmitEvent StorageEvent
    PopStateEvent HashChangeEvent CSS CSSStyleSheet CSSStyleDeclaration FontFace Notification ServiceWorker Worker
    SharedWorker OffscreenCanvas ImageData ImageBitmap Path2D createImageBitmap CanvasRenderingContext2D
    WebGLRenderingContext WebGL2RenderingContext AudioContext webkitAudioContext MediaRecorder MediaStream MediaSource
    RTCPeerConnection speechSynthesis SpeechSynthesisUtterance EventSource IDBKeyRange
    chrome browser acquireVsCodeApi figma Office Excel Word PowerPoint OneNote Deno Bun wx getApp getCurrentPages
    SpreadsheetApp DocumentApp DriveApp GmailApp UrlFetchApp PropertiesService HtmlService ScriptApp $ jQuery
""".split())
COMMONJS_NAMES = frozenset({"require", "module", "exports", "__dirname", "__filename"})  # an ES module has none
_NOT_DEFINED = re.compile(r"([A-Za-z_$][\w$]*) is not defined(?: in ES module scope\b.*)?", re.S)


def is_source(path: str) -> bool:
    return path.endswith(JS_SUFFIXES) and not _TESTS.search(path) and not _GENERATED.search(path)


_UNRUNNABLE_TESTS = re.compile(r"(^|/)(__tests__|tests?|spec|e2e|stories)/|\.(test|spec|stories)\.[jt]sx$")


def unrunnable(path: str) -> str | None:
    """What a changed source file is written in (JSX, Vue, Svelte) when Node runs it only after the project's
    build step; None for any other file, and for a test, a story or a built file. llmproof can't run that step, but
    has your project's own compiler read JSX, where one is installed (runs)."""
    kind = gitdiff.UNRUNNABLE.get(os.path.splitext(path)[1])
    if kind is None or _UNRUNNABLE_TESTS.search(path) or _GENERATED.search(path):
        return None
    return kind


def runs(root: Path, path: str) -> bool:
    """Whether llmproof can run a changed file: Node can, or, for TSX and JSX, what your project's own compiler makes of it."""
    return is_source(path) or (unrunnable(path) == "JSX" and compiler(root, path) is not None)


def compiler(root: Path, rel: str) -> str | None:
    """The package of your project's that compiles its TypeScript and JSX (_jsresolve.mjs finds it the same way), from the folder a
    file is in or one above it: pnpm keeps the packages that others need in a folder of its own. None where none is installed."""
    folders = [root / rel, *(root / rel).parents][1:]
    for name, versions in COMPILERS.items():
        for modules in (folder / place for folder in folders for place in ("node_modules", "node_modules/.pnpm/node_modules")):
            try:
                meta = json.loads((modules / name / "package.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            major = str(meta.get("version")).split(".")[0] if isinstance(meta, dict) else ""
            if major.isdigit() and int(major) in versions:
                return name
            break  # the one your files find
    return None


def written_in(paths: list[str]) -> str:
    """'JSX', 'JSX or Vue', 'JSX, Vue or Svelte': what those of ``paths`` that Node can't run are written in. "" where it can run
    them all: a hook of React's in a .ts file, or a path that is none of them, as a report read back may hold."""
    found = [kind for kind in dict.fromkeys(gitdiff.UNRUNNABLE.values()) if any(unrunnable(p) == kind for p in paths)]
    return " or ".join(part for part in (", ".join(found[:-1]), *found[-1:]) if part)


def unrunnable_note(paths: list[str]) -> str:
    names = (paths[0] if len(paths) == 1 else ", ".join(paths[:-1]) + " and " + paths[-1]) if len(paths) <= 3 \
        else ", ".join(paths[:3]) + f" and {len(paths) - 3} more"
    return (f"{len(paths)} changed file{'s were' if len(paths) > 1 else ' was'} not checked: llmproof can't run "
            f"{written_in(paths)} without your build step yet: {names}")


def machine_made(text: str) -> bool:
    """A file a tool built rather than a person wrote, wherever it sits: minified (its lines average over 110
    characters), compiled (it ends by naming its source map), or marked "@generated" or "DO NOT EDIT" in its
    first five lines. Checking one tests the tool that built it; its source is what a change should be checked in."""
    lines = text.splitlines()
    if not lines:
        return False
    if sum(map(len, lines)) > 110 * len(lines):
        return True
    if any(line.startswith("//# sourceMappingURL=") for line in lines[-2:]):
        return True
    return any("@generated" in line or "DO NOT EDIT" in line for line in lines[:5])


def built_files(root: Path, changes: list, machine_made=machine_made) -> list[str]:
    """The changed files, of ``changes``, whose new text is ``machine_made``. A file that can't be read is kept:
    reading it fails again where it is checked, and says why there."""
    built = []
    for change in changes:
        try:
            text = (root / change.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if machine_made(text):
            built.append(change.path)
    return built


def skip_built(root: Path, changes: list, result, machine_made=machine_made) -> list:
    """``changes`` without its machine-made files, each named in a note on ``result``."""
    built = built_files(root, changes, machine_made)
    if built:
        names = ", ".join(built[:3]) + (f" and {len(built) - 3} more" if len(built) > 3 else "")
        result.notes.append(f"{len(built)} changed file(s) were built by a tool, not written (minified, compiled or "
                            f"marked generated), so they were not checked: {names}. Their sources are checked instead")
    return [c for c in changes if c.path not in built]


def is_test(path: str) -> bool:
    return path.endswith(JS_SUFFIXES) and bool(_TESTS.search(path)) and not _GENERATED.search(path)


class NotRenderable(Exception):
    """A value (a function, a class instance, a cycle) that can't be written as JavaScript."""


# ------------------------------------------------------------------ parameters and their types

@dataclass
class Param:
    name: str | None  # None for a destructuring pattern
    type: str  # the TypeScript type as written, or "" when there is none
    optional: bool
    default: str | None
    rest: bool


def _top(text: str, targets: str):
    """Yield (index, char) of each character in ``targets`` that sits outside brackets and quotes."""
    depth, quote, i = 0, None, 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'`":
            quote = c
        elif c in "([{<":
            depth += 1
        elif c in ")]}" or (c == ">" and text[i - 1:i] != "="):  # the > of => closes nothing
            depth -= 1
        elif depth == 0 and c in targets:
            yield i, c
        i += 1


def split_top(text: str, sep: str) -> list[str]:
    parts, start = [], 0
    for i, _ in _top(text, sep):
        parts.append(text[start:i])
        start = i + 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def _assign_at(text: str) -> int:
    for i, _ in _top(text, "="):
        if text[i + 1:i + 2] not in ("=", ">") and text[i - 1:i] not in ("=", "!", "<", ">"):
            return i
    return -1


def parse_params(text: str) -> list[Param]:
    params = []
    for piece in split_top(text, ","):
        rest = piece.startswith("...")
        piece = piece[3:].strip() if rest else piece
        default = None
        at = _assign_at(piece)
        if at >= 0:
            piece, default = piece[:at].strip(), piece[at + 1:].strip()
        colon = next((i for i, _ in _top(piece, ":")), -1)
        name, kind = (piece[:colon].strip(), piece[colon + 1:].strip()) if colon >= 0 else (piece.strip(), "")
        optional = name.endswith("?") or default is not None
        name = re.sub(r"^(?:(?:public|private|protected|readonly|override)\s+)+", "", name.rstrip("?").strip())
        params.append(Param(name if re.fullmatch(r"[A-Za-z_$][\w$]*", name) else None, kind, optional, default, rest))
    return params


def jsdoc_types(source_lines: list[str], start: int) -> dict[str, str]:
    """{name: type} from the /** @param {type} name */ block just above line ``start``, if any."""
    above = "\n".join(source_lines[max(0, start - 40):start - 1]).rstrip()
    if not above.endswith("*/") or "/**" not in above:
        return {}
    block = above[above.rindex("/**"):]
    return {m.group(2): m.group(1) for m in re.finditer(r"@param\s+\{([^}]*)\}\s+\[?([A-Za-z_$][\w$]*)", block)}


NUMBERS = [1, 0, -1, 2, 10, 100, 2.5, -0.5, 1000000, 2147483647]
STRINGS = ["hello", "", "a", " ", "Hello World", "0", "ünïcödé", "x" * 40]
DATES = ["2024-01-15T10:30:00.000Z", "1970-01-01T00:00:00.000Z", "2000-02-29T23:59:59.000Z"]
GENERIC: list[dict] = [{"v": 1}, {"v": "hello"}, {"v": 0}, {"v": ""}, {"v": True}, {"v": False}, {"v": None}, {"u": 1},
           {"v": -1}, {"v": 2.5}, {"a": []}, {"a": [{"v": 1}, {"v": 2}]}, {"o": []}, {"o": [["a", {"v": 1}]]}]


def _unique(items: list) -> list:
    seen, out = set(), []
    for item in items:
        key = json.dumps(item, sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def candidates(kind: str, consts: dict, depth: int = 0) -> list[dict] | None:
    """Values for a parameter of TypeScript type ``kind``, typical first; None when llmproof can't
    make one (an interface, a class, a type alias defined elsewhere)."""
    t = kind.strip()
    if not t or depth > 3:
        return None
    if t.startswith("(") and t.endswith(")") and next((i for i, _ in _top(t[1:-1], ")")), None) is None:
        t = t[1:-1].strip()
    union = split_top(t, "|")
    if len(union) > 1:
        out = []
        for part in union:
            more = candidates(part, consts, depth + 1)
            if more is None:
                return None
            out += more
        return _unique(out)
    if t == "number":
        return _unique([{"v": n} for n in [*consts.get("numbers", []), *NUMBERS]])
    if t == "string":
        return _unique([{"v": s} for s in [*consts.get("strings", []), *STRINGS]])
    if t == "boolean":
        return [{"v": True}, {"v": False}]
    if t in ("true", "false"):
        return [{"v": t == "true"}]
    if t == "bigint":
        return [{"bi": n} for n in ("1", "0", "-1", "9007199254740993")]
    if t == "null":
        return [{"v": None}]
    if t in ("undefined", "void"):
        return [{"u": 1}]
    if re.fullmatch(r"-?\d+(?:\.\d+)?", t):
        return [{"v": float(t) if "." in t else int(t)}]
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        return [{"v": t[1:-1]}]
    if t == "Date":
        return [{"d": d} for d in DATES]
    if t.startswith("readonly "):
        return candidates(t[9:], consts, depth)
    inner = t[:-2] if t.endswith("[]") else None
    match = re.fullmatch(r"(?:Readonly)?Array<(.+)>", t)
    element = inner if inner is not None else match.group(1) if match else None
    if element is not None:
        items = candidates(element, consts, depth + 1)
        if items is None:
            return None
        first, rest = items[0], items[1:] or items
        return [{"a": [first]}, {"a": []}, {"a": [first, rest[0]]}, {"a": [rest[-1], first, rest[0]]}]
    match = re.fullmatch(r"(?:Set|ReadonlySet)<(.+)>", t)
    if match:
        items = candidates(match.group(1), consts, depth + 1)
        return None if items is None else [{"s": items[:1]}, {"s": []}, {"s": _unique(items[:3])}]
    match = re.fullmatch(r"Record<\s*string\s*,(.+)>", t) or re.fullmatch(r"\{\s*\[\s*\w+\s*:\s*string\s*\]\s*:(.+)\}", t)
    if match:
        items = candidates(match.group(1), consts, depth + 1)
        return None if items is None else [{"o": [["a", items[0]]]}, {"o": []},
                                           {"o": [["a", items[0]], ["b", items[-1]]]}]
    if t.startswith("[") and t.endswith("]"):
        slots = [candidates(part, consts, depth + 1) for part in split_top(t[1:-1], ",")]
        known = [s for s in slots if s is not None]
        if len(known) < len(slots):
            return None
        return [{"a": [s[0] for s in known]}, {"a": [s[-1] for s in known]}]
    if t.startswith("{") and t.endswith("}"):
        return _object_type(t[1:-1], consts, depth)
    return None


def _object_type(body: str, consts: dict, depth: int) -> list[dict] | None:
    members = []
    for piece in split_top(body.replace("\n", ";"), ";,"):
        colon = next((i for i, _ in _top(piece, ":")), -1)
        if colon < 0:
            return None
        name = piece[:colon].strip().removeprefix("readonly ").strip()
        optional = name.endswith("?")
        name = name.rstrip("?").strip().strip("'\"")
        values = candidates(piece[colon + 1:], consts, depth + 1)
        if values is None or not re.fullmatch(r"[\w$]+", name):
            return None
        members.append((name, optional, values))
    typical = [[n, v[0]] for n, _, v in members]
    out = [{"o": typical}, {"o": [[n, v[0]] for n, optional, v in members if not optional]}]
    for i, (name, _, values) in enumerate(members):
        for value in values[1:3]:
            out.append({"o": typical[:i] + [[name, value]] + typical[i + 1:]})
    return _unique(out)


def _default_candidates(default: str | None) -> list[dict] | None:
    if default is None:
        return None
    value = parse_literal(default)
    if value is None:
        return None
    key = next(iter(value))
    if key == "v" and isinstance(value["v"], bool):
        return [{"u": 1}, {"v": not value["v"]}, value]
    if key == "v" and isinstance(value["v"], (int, float)):
        return [{"u": 1}] + [{"v": n} for n in NUMBERS]
    if key == "v" and isinstance(value["v"], str):
        return [{"u": 1}] + [{"v": s} for s in STRINGS]
    return [{"u": 1}, value]


def param_values(param: Param, doc: dict, consts: dict) -> tuple[list[dict], bool]:
    """(values to try, whether they come from a declared type) for one parameter."""
    kind = param.type or doc.get(param.name or "", "")
    if param.rest and kind:
        kind = kind[:-2] if kind.endswith("[]") else re.sub(r"^(?:Readonly)?Array<(.+)>$", r"\1", kind)
    values = candidates(kind, consts)
    declared = values is not None
    if values is None:
        values = _default_candidates(param.default) or list(GENERIC)
    if param.optional and {"u": 1} not in values:
        values = values + [{"u": 1}]
    return values, declared


# ------------------------------------------------------------------ literals in tests and defaults

_NUMBER = re.compile(r"-?(?:0[xX][0-9a-fA-F_]+|(?:\d[\d_]*)?\.?\d[\d_]*(?:[eE][+-]?\d+)?)n?")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
_CODE_ESCAPE = re.compile(r"x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|u\{([0-9a-fA-F]{1,6})\}")  # \x41, é, \u{1F600}


class _Literal:
    """A small reader for literal values in JavaScript: numbers, strings, true/false/null/undefined,
    arrays and plain objects. Anything else (a variable, a call) means "not a literal": None."""

    def __init__(self, text: str):
        self.text, self.i = text, 0

    def space(self):
        while self.i < len(self.text):
            if self.text[self.i].isspace():
                self.i += 1
            elif self.text.startswith("//", self.i):
                end = self.text.find("\n", self.i)
                self.i = len(self.text) if end < 0 else end
            elif self.text.startswith("/*", self.i):
                end = self.text.find("*/", self.i + 2)
                self.i = len(self.text) if end < 0 else end + 2
            else:
                break

    def value(self):
        self.space()
        text, i = self.text, self.i
        if i >= len(text):
            raise ValueError
        c = text[i]
        if c in "\"'`":
            return {"v": self.string(c)}
        if c == "[":
            return {"a": self.items("]", self.value)}
        if c == "{":
            return {"o": self.items("}", self.member)}
        for word, made in (("true", {"v": True}), ("false", {"v": False}), ("null", {"v": None}),
                           ("undefined", {"u": 1}), ("NaN", {"n": "NaN"}), ("Infinity", {"n": "Infinity"}),
                           ("-Infinity", {"n": "-Infinity"})):
            if text.startswith(word, i) and not re.match(r"[\w$]", text[i + len(word):i + len(word) + 1]):
                self.i += len(word)
                return made
        match = _NUMBER.match(text, i)
        if match and match.group():
            self.i = match.end()
            raw = match.group().replace("_", "")
            if raw.endswith("n"):
                return {"bi": str(int(raw[:-1], 0))}
            number = float(raw) if any(ch in raw for ch in ".eE") and not raw.lower().startswith(("0x", "-0x")) \
                else int(raw, 0)
            return {"n": "-0"} if number == 0 and raw.startswith("-") else {"v": number}
        raise ValueError

    def string(self, quote: str) -> str:
        out: list[str] = []
        i = self.i + 1
        while i < len(self.text):
            c = self.text[i]
            if c == quote:
                self.i = i + 1
                return "".join(out)
            if quote == "`" and self.text.startswith("${", i):
                raise ValueError  # a template with a value in it is not a literal
            if c == "\\":
                nxt = self.text[i + 1:i + 2]
                code = _CODE_ESCAPE.match(self.text, i + 1)
                if code:
                    out.append(chr(int(code.group(1) or code.group(2) or code.group(3), 16)))  # past U+10FFFF: ValueError
                    i = code.end()
                    continue
                if nxt and nxt in "xu" or nxt.isdigit() and (nxt != "0" or self.text[i + 2:i + 3].isdigit()):
                    raise ValueError  # malformed, or a legacy octal escape (\101): errors in strict code, not literals
                if nxt and nxt in "\r\n  ":  # a line continuation: the backslash and the line break both go
                    i += 3 if self.text.startswith("\r\n", i + 1) else 2
                    continue
                out.append(_ESCAPES.get(nxt, nxt))
                i += 2
                continue
            out.append(c)
            i += 1
        raise ValueError

    def items(self, close: str, read):
        self.i += 1
        out: list = []
        while True:
            self.space()
            if self.text[self.i:self.i + 1] == close:
                self.i += 1
                return out
            out.append(read())
            self.space()
            if self.text[self.i:self.i + 1] == ",":
                self.i += 1
            elif self.text[self.i:self.i + 1] != close:
                raise ValueError

    def member(self):
        self.space()
        c = self.text[self.i:self.i + 1]
        if c in ("'", '"'):
            key = self.string(c)
        else:
            match = re.compile(r"[A-Za-z_$][\w$]*|\d+").match(self.text, self.i)
            if not match:
                raise ValueError
            key = match.group()
            self.i = match.end()
        self.space()
        if self.text[self.i:self.i + 1] != ":":
            raise ValueError  # { a } shorthand names a variable
        self.i += 1
        return [key, self.value()]


def parse_literal(text: str) -> dict | None:
    reader = _Literal(text.strip())
    try:
        value = reader.value()
        reader.space()
        return value if reader.i == len(reader.text) else None
    except (ValueError, IndexError, OverflowError):
        return None


def call_args(text: str, at: int) -> list[dict] | None:
    """The literal arguments of the call whose '(' is at ``at``, or None if any isn't a literal."""
    reader = _Literal(text)
    reader.i = at
    try:
        return reader.items(")", reader.value)
    except (ValueError, IndexError, OverflowError):
        return None


# ------------------------------------------------------------------ writing values as JavaScript

def js_value(recipe: dict) -> str:
    (key, val), = recipe.items()
    if key == "v":
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return repr(val)
        return json.dumps(val)
    if key == "u":
        return "undefined"
    if key == "n":  # the code under test shares the harness's process: its text is written only if it is a number's
        if val not in ("NaN", "Infinity", "-Infinity", "-0"):
            raise NotRenderable(f"{val!r} is not a number")
        return val
    if key == "bi":
        if not (isinstance(val, str) and re.fullmatch(r"-?\d+", val)):
            raise NotRenderable(f"{val!r} is not a BigInt")
        return f"{val}n"
    if key == "a":
        return "[" + ", ".join(js_value(v) for v in val) + "]"
    if key == "o":
        return "{" + ", ".join(f"{json.dumps(k)}: {js_value(v)}" for k, v in val) + "}"
    if key == "d":
        return "new Date(NaN)" if val == "Invalid Date" else f"new Date({json.dumps(val)})"
    if key == "m":
        return "new Map([" + ", ".join(f"[{js_value(k)}, {js_value(v)}]" for k, v in val) + "])"
    if key == "s":
        return "new Set([" + ", ".join(js_value(v) for v in val) + "])"
    raise NotRenderable(key)


def js_text(recipe: dict, limit: int = 80) -> str:
    try:
        out = js_value(recipe)
    except NotRenderable:
        (key, val), = recipe.items()
        out = {"fn": lambda: f"<function {val}>", "inst": lambda: f"<{val[0]} object>",
               "err": lambda: f"<{val[0]}: {val[1]}>"}.get(key, lambda: f"<{key}>")()
    return out if len(out) <= limit else out[: limit - 3] + "..."


def present(described: str) -> str:
    """'returned 81' -> 'returns 81', for sentences about the code as it is now."""
    for past, now in (("returned ", "returns "), ("threw ", "throws "), ("ended ", "ends ")):
        if described.startswith(past):
            return now + described[len(past):]
    return described


def describe(outcome: dict | None) -> str:
    if outcome is None:
        return "was not run"
    if outcome["k"] == "ok":
        return f"returned {js_text(outcome['r'])}"
    if outcome["k"] in ("raise", "uncaught"):
        message = " ".join(str(outcome.get("msg") or "").split())
        said = f"{outcome['x'][0]}" + (f": {message[:90]}" if message else "")
        return f"threw {said}" if outcome["k"] == "raise" else f"ended the process by an error nothing caught, {said}"
    if outcome["k"] == "host":
        return host_use(outcome)
    if outcome["k"] == "exit":
        code = outcome["code"]
        return f"ended the process with exit code {code}" if isinstance(code, int) else "ended the process (process.abort())"
    if outcome["k"] == "died":
        return "ended the process, as Node itself does where its memory runs out"
    return "did not finish within the time limit"


def runtime_use(outcome: dict | None) -> dict | None:
    """A call's outcome as a use of the program that runs the code ("k": "host") when it threw ReferenceError for a name
    that program provides and Node doesn't: any name, in a TypeScript file or a package's; in your JavaScript, one of
    RUNTIME_GLOBALS, since a name nothing provides there is a bug. Any other outcome as it is."""
    if not outcome or outcome.get("k") not in ("raise", "uncaught") or (outcome.get("x") or [None])[0] != "ReferenceError":
        return outcome
    match = _NOT_DEFINED.fullmatch(" ".join(str(outcome.get("msg") or "").split()))
    if not match:
        return outcome
    where = str((outcome.get("at") or [""])[0])
    if where.endswith((".ts", ".mts", ".cts", ".tsx")) or "node_modules" in Path(where).parts \
            or match[1] in RUNTIME_GLOBALS:
        return {"k": "host", "global": match[1]}
    return outcome


def host_use(outcome: dict) -> str:
    """What a call that used the program that runs the code did: 'used vscode, which only the program that runs this
    code provides (the project has its types, @types/vscode, and no code for it)', for a stand-in; 'used the global
    document, ...', for a global."""
    if "network" in outcome:
        where = f"{outcome['network']}, another machine" if outcome.get("network") else "another machine"
        return f"reached for {where}, which llmproof doesn't let your code reach"
    name = outcome.get("global")
    if name in COMMONJS_NAMES:
        return f"used {name}, which Node gives only CommonJS modules, and Node ran this file as an ES module"
    if name:
        return f"used the global {name}, which Node doesn't have and only the program that runs this code provides"
    module, types = outcome.get("module") or "a module", outcome.get("types")
    held = f"its types, {types}, and no code for it" if types and types != module else "its types and no code for it"
    return f"used {module}, which only the program that runs this code provides (the project has {held})"


def _canon(recipe):
    """A recipe with the order JavaScript's deepStrictEqual ignores (object keys, Set and Map
    entries) sorted away."""
    if isinstance(recipe, dict) and len(recipe) == 1:
        (key, val), = recipe.items()
        if key == "o":
            return {"o": sorted(([k, _canon(v)] for k, v in val), key=lambda kv: kv[0])}
        if key == "inst":
            return {"inst": [val[0], sorted(([k, _canon(v)] for k, v in val[1]), key=lambda kv: kv[0])]}
        if key == "a":
            return {"a": [_canon(v) for v in val]}
        if key == "s":
            return {"s": sorted((_canon(v) for v in val), key=lambda v: json.dumps(v, sort_keys=True))}
        if key == "m":
            return {"m": sorted(([_canon(k), _canon(v)] for k, v in val), key=lambda kv: json.dumps(kv, sort_keys=True))}
    return recipe


def _same_value(a, b) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return False
        if "v" in a and isinstance(a["v"], (int, float)) and isinstance(b["v"], (int, float)) \
                and not isinstance(a["v"], bool) and not isinstance(b["v"], bool):
            return math.isclose(a["v"], b["v"], rel_tol=1e-9, abs_tol=1e-12)
        return all(_same_value(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_value(x, y) for x, y in zip(a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)  # JavaScript's true is not 1, nor false 0


def same_outcome(a: dict | None, b: dict | None, declared: bool = True) -> bool | None:
    """Whether two calls did the same; None where they can't be compared: one wasn't run, or didn't end in its time, one used what
    only the program that runs the code provides, or one went without something this machine lacks, or llmproof keeps from your code, that the other
    never asked for (outcomes.missing). Where no type says what the function takes, an error of the first, the old version, that
    it didn't throw itself says that the input was probably none it takes."""
    if a is None or b is None or a["k"] in ("host", "timeout") or b["k"] in ("host", "timeout") or outcomes.missing(a, b):
        return None
    if not declared and a["k"] in ("raise", "uncaught") and not a.get("deliberate"):
        return None
    if a["k"] != b["k"]:
        return False
    if a["k"] == "ok":
        return _same_value(_canon(a["r"]), _canon(b["r"]))
    if a["k"] in ("raise", "uncaught"):
        return a["x"] == b["x"]
    return a.get("code") == b.get("code")  # the code each ended the process with


def _safest_first(inputs: list[dict], outcomes: list, left: list[int]) -> list[int]:
    """The inputs left to try, those last that hold what the ones that never ended held: 0, say, as the step of a loop."""
    def held(i: int) -> list[tuple]:
        return [(whose, n, json.dumps(value)) for whose, values in inputs[i].items() for n, value in enumerate(values)]

    met: Counter[tuple] = Counter()  # each value: how many inputs with it were tried,
    hung: Counter[tuple] = Counter()  # and how many of those never ended
    for i, outcome in enumerate(outcomes):
        if outcome:
            met.update(held(i))
            hung.update(held(i) if outcome["k"] in ("timeout", "died") else [])
    return sorted(left, key=lambda i: sum(hung[value] / met[value] for value in held(i) if met[value]))


def _waits(outcomes: list) -> bool | None:
    """Whether the calls that returned gave a promise; None where none returned."""
    returned = [bool(o.get("later")) for o in outcomes if o and o["k"] == "ok"]
    return all(returned) if returned else None


def _scalars(recipe):
    if isinstance(recipe, list):
        for item in recipe:
            yield from _scalars(item)
    elif isinstance(recipe, dict):
        if len(recipe) == 1 and "v" in recipe:
            if isinstance(recipe["v"], (str, int, float)) and not isinstance(recipe["v"], bool):
                yield recipe["v"]
        else:
            for item in recipe.values():
                yield from _scalars(item)


def plan_rows(values: list[list], seeds: list[list], examples: int, rng: random.Random) -> list[list]:
    """Argument lists to try: literal calls from your tests, a typical call, each parameter's other
    values one at a time, then seeded random combinations."""
    rows, seen = [], set()

    def add(row):
        key = json.dumps(row, sort_keys=True)
        if key not in seen:
            seen.add(key)
            rows.append(row)

    for seed in seeds:
        add(seed)
    typical = [options[0] for options in values]
    add(typical)
    for i, options in enumerate(values):
        for value in options[1:]:
            add(typical[:i] + [value] + typical[i + 1:])
    tries = 0
    while values and len(rows) < examples and tries < examples * 4:
        add([rng.choice(options) for options in values])
        tries += 1
    return rows[:examples]


@dataclass
class Target:
    rel: str
    name: str  # bulkPrice, Cart.prototype.total, Cart.create, or Cart (its constructor)
    kind: str  # function, method, static, class
    start: int
    end: int
    params: list[Param]
    doc: dict
    is_async: bool
    ctor: list[Param] = field(default_factory=list)  # a method's class constructor
    ctor_doc: dict = field(default_factory=dict)
    in_base: bool = False
    old_params: list[Param] | None = None
    consts: dict = field(default_factory=dict)
    declared: bool = False
    uses: str = ""  # what it uses that the change altered, for one the change doesn't edit itself (jsuses.py)

    @property
    def key(self) -> str:
        return f"{self.rel}::{self.name}"

    @property
    def owner(self) -> str:
        return self.name.split(".")[0]

    @property
    def member(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def label(self) -> str:
        return f"{self.rel}:{self.name.replace('.prototype.', '#')}"


@dataclass
class _Candidate:
    kind: str
    target: Target
    row: dict
    expect: dict
    other: dict | None
    extra: dict = field(default_factory=dict)


def _code_constants(lines: list[str], start: int, end: int) -> dict:
    """Numbers the function compares against (and their neighbours), and its short strings."""
    body = "\n".join(lines[start - 1:end])
    numbers: list[float] = []
    for raw in re.findall(r"(?<![\w.$])\d+(?:\.\d+)?(?![\w.])", body):
        value = float(raw) if "." in raw else int(raw)
        numbers += [value - 1, value, value + 1] if isinstance(value, int) else [value]
    strings = [s for s in re.findall(r"""['"]([^'"\\\n]{1,20})['"]""", body)]
    return {"numbers": list(dict.fromkeys(numbers))[:12], "strings": list(dict.fromkeys(strings))[:8]}


_VERSIONS: dict[str, tuple[int, int]] = {}  # each Node find_node found, and its version


def find_node(explicit: str | None) -> tuple[str | None, str]:
    node = explicit or shutil.which("node")
    if not node:
        return None, "no node on PATH (install Node 22.18 or later, or pass --node)"
    run = sandbox.run([node, "--version"], Path.cwd(), sandbox.scrub(dict(os.environ))[0], 30)
    version = re.match(r"v(\d+)\.(\d+)", run.output.strip())
    if not version or (int(version.group(1)), int(version.group(2))) < MIN_NODE:
        return None, f"Node {run.output.strip() or '(unknown)'} is older than 22.18, which runs TypeScript"
    _VERSIONS[node] = int(version.group(1)), int(version.group(2))
    return node, ""


def permission(node: str, folder: Path) -> list[str]:
    """Node's own permission model, on: whatever asks for it, it refuses any write outside this folder, llmproof's own, and any
    program. What your code reads, and the packages it loads, stay as they are."""
    places = dict.fromkeys((str(folder), os.path.realpath(folder)))
    return ["--permission", "--allow-fs-read=*", *(f"--allow-fs-write={place}{os.sep}*" for place in places), "--allow-worker",
            "--allow-addons", *(["--allow-net"] if _VERSIONS.get(node, MIN_NODE) >= (25, 0) else [])]  # the guard sees to that


def _records(path: Path) -> list:
    """What the harness wrote to a file (_jsharness.write): each record compressed, after its length. One that a stop cut short, or
    that your code wrote over, ends them."""
    data, at, found = path.read_bytes() if path.exists() else b"", 0, []
    while at + 4 <= len(data):
        size = int.from_bytes(data[at:at + 4], "little")
        try:
            found.append(json.loads(zlib.decompress(data[at + 4:at + 4 + size], -zlib.MAX_WBITS)))
        except (ValueError, zlib.error):
            break
        at += 4 + size
    return found


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    return lines[0][:200] if lines else "no details"


class _JsRun:
    def __init__(self, root, base, changes, intent, options, ws, say, result, node):
        from .engine import TITLES, Finding, plural  # here, not at the top: engine imports this module
        self.TITLES, self.Finding, self.plural = TITLES, Finding, plural
        self.root, self.base, self.changes, self.intent = root, base, changes, intent
        self.o, self.ws, self.say, self.result, self.node = options, ws, say, result, node
        self.memory = options.memory_mb or sandbox.default_memory_mb()
        self.findings_dir = root / options.out / "findings"
        self.base_dir: Path | None = None
        self.shared: list[str] = gitdiff.kept_secrets(root)
        self.touched: set[str] = gitdiff.touched_files(root, base.sha, exclude=[options.out])
        self.transform = False  # Node transforms the TypeScript, which removing types can't run (TRANSFORM_ONLY)
        self.compiles = False  # your project's own compiler reads your files, as Node can't (_jsresolve.mjs)
        self.compiled = ws.dir / "compiled"  # what it made of each, for the other runs of this check
        self.compiled.mkdir(exist_ok=True)
        self.rng = random.Random(options.seed)
        consts = intent.constants() if intent else {}
        self.intent_consts = {"numbers": [*consts.get("int", []), *consts.get("float", [])],
                              "strings": list(consts.get("str", []))}

    def note(self, text: str) -> None:
        self.result.notes.append(text)

    # -------------------------------------------------------------- running Node

    def _node(self, *args: str) -> list[str]:
        return [self.node, f"--max-old-space-size={self.memory}", "--disable-warning=ExperimentalWarning",
                *([TRANSFORM_FLAG] if self.transform else []), *permission(self.node, self.ws.dir), *args]

    def _env(self) -> dict:
        env = self.ws.env({"NODE_NO_WARNINGS": "1", **({"LLMPROOF_COMPILE": str(self.compiled)} if self.compiles else {})})
        env.pop("NODE_OPTIONS", None)  # nothing loads into the run that llmproof didn't ask for
        return env

    def _folder(self, rel: str, old: bool = False) -> str:
        """The folder your code runs in, from your project's: that of the package a file is in, as npm runs a package's scripts."""
        tree, folder = self.ws.base if old else self.root, posixpath.dirname(rel)
        while folder and not (tree / folder / "package.json").is_file():
            folder = posixpath.dirname(folder)
        return folder if (self.root / folder).is_dir() else ""

    def _then(self) -> dict:
        """What the old version finds as the old commit has it (_jsguard.asItWas)."""
        return {"base": str(self.ws.base), "touched": sorted(self.touched), "withheld": sorted(self.ws.left_out & self.touched)}

    def _harness(self, job: dict, rel: str, timeout: float, old: bool = False, patience: float = 6):
        out, log = self.ws.file("js-out"), self.ws.file("js-log")
        spec = dict(job, file=str(self.root / rel), out=str(out), progress=str(log), guard={
            "root": str(self.root), "folder": self._folder(rel, old), "copies": str(self.ws.scratch()), "shared": self.shared,
            "proxies": [self.ws.proxy.address[1]], "old": self._then() if old else None})
        run = sandbox.run(self._node("--import", self.ws.js_resolve.as_uri(), str(self.ws.js_harness),
                                     str(self.ws.file("js-job", spec))), self.ws.dir, self._env(), timeout,
                          self._stall(log, patience))
        data = next(iter(_records(out)), None)
        error = (data or {}).get("error") or {}
        if error and not self.compiles and self.compiler(rel):
            self.compiles = True
            again = self._harness(job, rel, timeout, old, patience)
            if again[0] is not None and not again[0].get("error") or _NOT_AS_WRITTEN.search(str(error.get("detail"))):
                self._says_compiled(rel)
                return again  # and every run of this check from here on: the old code and the findings' tests too
            self.compiles = False
        if error.get("code") == TRANSFORM_ONLY and not self.transform:
            self.transform = True  # from here on, every run of this check: the old code and the findings' tests too
            self.note(f"{_last_line(error['detail']).removeprefix('SyntaxError: ')}, so llmproof ran the TypeScript "
                      f"transformed ({TRANSFORM_FLAG}), and the findings' tests run that way too")
            return self._harness(job, rel, timeout, old, patience)
        return data, run, log

    @staticmethod
    def _stall(log: Path, patience: float) -> Callable[[], bool]:
        """Whether the call a run is at has gone on for this long: one that loops without end holds up all of its process, which
        can't stop it. A run writes to its log before each call and after it."""
        size, since = 0, 0.0

        def stalled() -> bool:
            nonlocal size, since
            now, written = time.monotonic(), log.stat().st_size if log.exists() else 0
            if written != size:
                size, since = written, now
            return size > 0 and now - since > patience
        return stalled

    def compiler(self, rel: str) -> str | None:
        return compiler(self.root, rel)

    def _says_compiled(self, rel: str) -> None:
        self.note(f"your project's own {self.compiler(rel)} compiled the files llmproof ran, as Node can't run them as they are written")

    def discover(self, rel: str, old: bool = False) -> tuple[list | None, str]:
        source = str((self.ws.base if old else self.root) / rel)
        data, run, _ = self._harness({"mode": "discover", "source": source}, rel, 60, old)
        if data is None:
            return None, "timed out" if run.timed_out else _last_line(run.output)
        if data.get("error"):
            return None, _last_line(data["error"]["detail"])
        return data["callables"], ""

    # -------------------------------------------------------------- what changed

    def targets(self, limit: int) -> list[Target]:
        found: list[Target] = []
        drawn: list[str] = []
        for change in self.changes:
            try:
                text = (self.root / change.path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self.note(f"could not read {change.path}: {exc}")
                continue
            lines = text.splitlines()
            callables, error = self.discover(change.path)
            if callables is None:
                self.note(f"could not import {change.path}: {error}")
                self.import_errors.append((change.path, error))
                continue
            by_name = {c["name"]: c for c in callables}
            before = len(found)
            beside, unused = self._beside(change, text, callables)
            for c in callables:
                if not change.edits(c["start"], c["end"]) and c["name"] not in beside:
                    continue
                if c.get("react"):
                    drawn.append(f"{change.path}:{c['name']}")
                    continue
                owner = by_name.get(c["name"].split(".")[0]) if c["kind"] == "method" else None
                t = Target(change.path, c["name"], c["kind"], c["start"], c["end"], parse_params(c["params"]),
                           jsdoc_types(lines, c["start"]), c["async"],
                           ctor=parse_params(owner["params"]) if owner else [],
                           ctor_doc=jsdoc_types(lines, owner["start"]) if owner else {})
                t.consts = _code_constants(lines, c["start"], c["end"])
                t.uses = beside.get(c["name"], "")
                found.append(t)
            if unused:
                self.note(f"{change.path}: {', '.join(unused[:3])}{', ...' if len(unused) > 3 else ''} changed, and no function that "
                          "this file exports uses it, so llmproof couldn't check what that does")
            if len(found) == before and (unused or any(c.get("react") and (change.edits(c["start"], c["end"]) or c["name"] in beside)
                                                       for c in callables)):
                self.result.stats.unrunnable.append(change.path)
        if drawn:
            named = ", ".join(drawn[:3]) + (f" and {len(drawn) - 3} more" if len(drawn) > 3 else "")
            self.note(f"{self.plural(len(drawn), 'changed React component or hook', 'changed React components and hooks')} "
                      f"{'was' if len(drawn) == 1 else 'were'} not checked, as llmproof can't render one yet: {named}")
        if len(found) > limit:
            self.note(f"{len(found)} JavaScript/TypeScript functions changed; only the first {limit} were checked")
            found = found[:limit]
        old_paths = {c.path: c.old_path for c in self.changes}
        if found and self._export_base() and self.base_dir is not None:
            for rel in sorted({t.rel for t in found if old_paths.get(t.rel)}):
                callables, error = self.discover(old_paths[rel], old=True)
                if callables is None:
                    self.note(f"{rel}: its old version didn't load ({error}), so llmproof couldn't compare what its functions did before")
                old = {c["name"]: c for c in callables or []}
                for t in found:
                    if t.rel == rel and t.name in old:
                        t.in_base, t.old_params = True, parse_params(old[t.name]["params"])
        return found

    def _beside(self, change, text: str, callables: list[dict]) -> tuple[dict[str, str], list[str]]:
        """What the change to a file alters outside the functions it edits: the others that use it, and what none of them does."""
        if not change.old_path:
            return {}, []  # a new file: every function in it is the change's
        try:
            return jsuses.reached(gitdiff.show(self.root, self.base.sha, change.old_path), text, callables, change)
        except gitdiff.GitError:
            return {}, []

    def _export_base(self) -> bool:
        if self.base_dir is None:
            if not self.ws.base.exists():
                try:
                    self.ws.left_out = gitdiff.export_tree(self.root, self.base.sha, self.ws.base)
                except (gitdiff.GitError, OSError) as exc:
                    self.note(f"could not read the base version, so behaviour was not compared: {exc}")
                    return False
            self.ws.link_packages(self.root, self.ws.base)  # the old code imports the same packages
            self.base_dir = self.ws.base
        return True

    def seeds(self, targets: list[Target]) -> dict[str, list]:
        """Literal calls to the changed functions in your JavaScript and TypeScript tests."""
        found: dict[str, list] = {t.key: [] for t in targets}
        try:
            listed = gitdiff.git(self.root, "ls-files", "--cached", "--others", "--exclude-standard").splitlines()
        except gitdiff.GitError:
            return found
        for rel in [p for p in listed if is_test(p)][:300]:
            try:
                text = (self.root / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for t in targets:
                lead = r"new\s+" if t.kind == "class" else (r"\." if t.kind in ("method", "static") else r"(?<![\w$.])")
                for match in re.finditer(lead + re.escape(t.member) + r"\s*\(", text):
                    args = call_args(text, match.end() - 1)
                    if args is not None and len(args) <= len(t.params) and len(found[t.key]) < 20:
                        found[t.key].append(args)
        return found

    def plan(self, t: Target, seeds: list) -> list[dict]:
        consts = {k: [*t.consts.get(k, []), *self.intent_consts.get(k, [])] for k in ("numbers", "strings")}
        pairs = [param_values(p, t.doc, consts) for p in t.params]
        rows = plan_rows([v for v, _ in pairs], seeds, self.o.examples, self.rng)
        t.declared = all(declared for _, declared in pairs)
        if t.kind != "method":
            return [{"args": row} for row in rows]
        made = [param_values(p, t.ctor_doc, consts) for p in t.ctor]
        t.declared = t.declared and all(declared for _, declared in made)
        selves = plan_rows([v for v, _ in made], [], 4, self.rng) or [[]]
        return [{"self": selves[0], "args": row} for row in rows] + [{"self": s, "args": rows[0]} for s in selves[1:]]

    # -------------------------------------------------------------- running both versions

    def run(self, items: list[tuple[Target, list]], repeat: int, rel_of=lambda t: t.rel, old: bool = False, hangs: int = 5,
            skip: dict[str, list[int]] | None = None) -> dict:
        """{target key: {"status", "outcomes", ...}} for each target, its new version or its old one. hangs: how many inputs of a
        function may hold up, or end, the process that calls them all before the rest of its inputs are left. skip: the inputs
        left out."""
        results: dict[str, dict] = {}
        by_file: dict[str, list] = {}
        for t, inputs in items:
            by_file.setdefault(rel_of(t), []).append((t, inputs))
        for rel, group in by_file.items():
            pending = [{"key": t.key, "name": t.name, "kind": t.kind, "inputs": inputs, "repeat": repeat,
                        "call_timeout": self.o.call_timeout, "budget": self.o.function_budget,
                        "todo": [i for i in range(len(inputs)) if i not in (skip or {}).get(t.key, [])]}
                       for t, inputs in group]
            for entry in pending:
                results[entry["key"]] = {"status": "ran", "outcomes": [None] * len(entry["inputs"]),
                                         "nondeterministic": False}
            stuck: dict[str, int] = {}  # function -> how many of its inputs did
            while pending:
                patience = self.o.call_timeout + 1 if stuck else 2 * self.o.call_timeout + 2  # it did so once: it may again
                limit = 30 + sum(p["budget"] * (2 if p["repeat"] else 1) for p in pending)
                data, run, log = self._harness({"mode": "run", "targets": pending}, rel, limit, old, patience)
                if data is not None and data.get("error"):
                    for p in pending:
                        results[p["key"]] = {"status": "error", "reason": _last_line(data["error"]["detail"])}
                    break
                if data is None and not log.exists():  # it came to no call
                    for p in pending:
                        results[p["key"]] = {"status": "error", "reason": f"it was still loading after {limit:g} s" if run.timed_out
                                             else _last_line(run.output)}
                    break
                at, ended = None, True  # the call it came to last, and whether that ended
                for record in _records(log):
                    logged = results.get(record["key"])
                    if logged is None or "outcomes" not in logged:
                        continue
                    at, ended = (record["key"], record["i"]), "outcome" in record
                    if ended:
                        logged["outcomes"][record["i"]] = runtime_use(record["outcome"])
                        logged["nondeterministic"] = logged["nondeterministic"] or record.get("nondeterministic", False)
                through = (data or {}).get("targets", {})  # what it got through
                results.update({key: entry for key, entry in through.items() if entry.get("status") == "skipped"})
                if at is None or (data and data["done"]):
                    break
                stuck[at[0]] = stuck.get(at[0], 0) + 1  # that call took the rest with it
                many = sum(stuck.values()) >= hangs + len(group)  # of each function now, no more than one
                again = []
                for p in pending:
                    if p["key"] in through:
                        continue
                    seen = results[p["key"]]["outcomes"]
                    if at[0] == p["key"] and not ended:
                        seen[at[1]] = {"k": "timeout" if run.timed_out else "died"}
                    left = [i for i in p["todo"] if seen[i] is None]
                    may = 1 if many else hangs if any(o and o["k"] != "timeout" for o in seen) else min(hangs, 3)  # does it ever end?
                    if left and stuck.get(p["key"], 0) < may:
                        again.append(dict(p, todo=_safest_first(p["inputs"], seen, left)))
                pending = again
        return results

    # -------------------------------------------------------------- findings

    def compare(self, t: Target, inputs: list, cur: list, old: list) -> _Candidate | None:
        names = [p.name for p in t.params]
        old_names = [p.name for p in t.old_params or []]
        if names[:len(old_names)] != old_names or any(not p.optional for p in t.params[len(old_names):]):
            self.note(f"{t.label}: its parameters changed, so old and new behaviour were not compared")
            return None
        width = len(old_names)
        usable = [i for i, row in enumerate(inputs) if all(a == {"u": 1} for a in row["args"][width:])]
        verdicts = {i: same_outcome(old[i], cur[i], t.declared) for i in usable}
        diffs = [i for i, v in verdicts.items() if v is False]
        broke = [] if self.o.strict else [i for i in diffs if self._accident(old[i]) and cur[i]["k"] in ("ok", "raise")]
        if broke and not self._catches(t.member):  # the old version had no behaviour there to keep (outcomes.ends_a_crash)
            self._says_fixed(t, inputs, old, cur, [i for i in broke if not self._accident(cur[i])],
                             sum(v is not None for v in verdicts.values()))
            diffs = [i for i in diffs if i not in broke]
        if not diffs:
            return None
        for i in sorted(diffs, key=lambda i: len(json.dumps(inputs[i]))):
            try:
                self._assertion(t, inputs[i], old[i])
            except NotRenderable:
                continue
            return _Candidate("changed", t, inputs[i], old[i], cur[i],
                              {"differs": len(diffs), "compared": sum(v is not None for v in verdicts.values()),
                               "diffs": diffs})
        return None

    def _accident(self, outcome: dict | None) -> bool:
        """An error that your code met, and didn't throw: undefined's property read, say, in a file of your project's."""
        if not outcome or outcome["k"] not in ("raise", "uncaught") or not outcome.get("engine") or not outcome.get("at") \
                or outcome.get("lacks") or "node_modules" in outcome["at"][0]:
            return False
        at = Path(outcome["at"][0]).resolve()
        return any(at.is_relative_to(tree.resolve()) for tree in (self.root, self.ws.base))

    def _catches(self, name: str) -> bool:
        """Whether code of yours, tests aside, calls a function by this name where it catches what it throws."""
        call = re.compile(rf"(?<![\w$]){re.escape(name)}\s*\(")
        try:
            listed = gitdiff.git(self.root, "ls-files", "--cached", "--others", "--exclude-standard").splitlines()
        except gitdiff.GitError:
            return False
        for rel in listed:
            if not re.search(r"\.(?:[cm]?[jt]sx?|vue|svelte)$", rel) or _GENERATED.search(rel) or _TESTS.search(rel):
                continue
            try:
                text = (self.root / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "catch" not in text or not call.search(text):
                continue
            for tried in re.finditer(r"\btry\s*\{", text):
                rest = text[tried.end() - 1:]
                if call.search(rest[:jsuses.closing(rest)]):
                    return True
            if re.search(call.pattern + r"[^;]{0,400}?\.catch\s*\(", text):
                return True
        return False

    def _says_fixed(self, t: Target, inputs: list, old: list, cur: list, fixed: list[int], compared: int) -> None:
        for i in sorted(fixed, key=lambda i: len(json.dumps(inputs[i]))):
            try:
                call = self._call(t, inputs[i])
            except NotRenderable:
                continue
            self.result.intended.append({"function": t.label, "call": call, "before": describe(old[i]), "now": describe(cur[i]),
                                         "fixed": len(fixed), "compared": compared})
            return

    def crash(self, t: Target, inputs: list, cur: list) -> _Candidate | None:
        if not t.declared:
            return None  # without declared types, llmproof can't tell a bad input from a bug
        broke = [i for i, o in enumerate(cur) if self._accident(o)]
        for i in sorted(broke, key=lambda i: len(json.dumps(inputs[i]))):
            try:
                self._call(t, inputs[i])
            except NotRenderable:
                continue
            return _Candidate("crash", t, inputs[i], cur[i], None, {"count": len(broke), "total": len(inputs)})
        return None

    def _call(self, t: Target, row: dict) -> str:
        args = ", ".join(js_value(a) for a in row["args"])
        binding = self._binding(t)
        if t.kind == "function":
            return f"{binding}({args})"
        if t.kind == "class":
            return f"new {binding}({args})"
        if t.kind == "static":
            return f"{binding}.{t.member}({args})"
        ctor = ", ".join(js_value(a) for a in row.get("self", []))
        return f"new {binding}({ctor}).{t.member}({args})"

    @staticmethod
    def _binding(t: Target) -> str:
        return t.owner if re.fullmatch(r"[A-Za-z_$][\w$]*", t.owner) and t.owner != "default" else "subjectDefault"

    def _assertion(self, t: Target, row: dict, expect: dict, later: bool = False) -> list[str]:
        """later: one of the two versions gives a promise, and what a call did is what that came to."""
        call = self._call(t, row)
        later = later or t.is_async or bool(expect.get("later"))
        awaited = f"await {call}" if later else call
        if expect["k"] == "ok":
            return [f"assert.deepStrictEqual({awaited}, {js_value(expect['r'])});"]
        if expect["k"] == "raise":
            name = expect["x"][0]
            shape = f", {{ name: {json.dumps(name)} }}" if re.fullmatch(r"\w*Error|\w*Exception", name) else ""
            if later:
                return [f"await assert.rejects(async () => {call}{shape});"]
            return [f"assert.throws(() => {call}{shape});"]
        if expect["k"] == "exit" and isinstance(expect["code"], int):
            return [f"assert.equal(await exitCode(() => {call}), {expect['code']});"]
        raise NotRenderable(expect["k"])

    def _source(self, c: _Candidate, stem: str, command: str) -> str:
        t, short = c.target, self.base.sha[:7]
        call = self._call(t, c.row)
        waits = t.is_async or any((o or {}).get("later") for o in (c.expect, c.other))
        if c.kind == "changed":
            body = self._assertion(t, c.row, c.expect, waits)
            ends = "code" in c.expect
            title = f"{call} still {present(describe(c.expect))}"
            doc = [f"llmproof: behaviour changed in {t.label}" + (f", which uses {t.uses}" if t.uses else ""), "",
                   f"Before this change ({short}), {call} {describe(c.expect)}.", f"Now it {present(describe(c.other))}.",
                   "", f"This test pins the old behaviour, so it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
        else:
            body, ends = [f"{'await ' if waits else ''}{call}; // {present(describe(c.expect))}"], False
            title = f"{call} does not crash"
            doc = [f"llmproof: {t.label} crashes on a valid input", "", f"{call} {describe(c.expect)}.",
                   "Every argument matches the function's declared types, so the input is one callers may send."]
        importer = os.path.relpath(self.root / t.rel, self.findings_dir).replace(os.sep, "/")
        importer = importer if importer.startswith(".") else f"./{importer}"
        escapes = "uncaught" in (c.expect["k"], (c.other or {}).get("k"))
        if escapes:
            body = [*body, "await new Promise((resolve) => setTimeout(resolve, 50)); // an error that nothing catches comes here"]
        later = waits or ends or escapes
        lines = [f"// {line}".rstrip() for line in doc + ["", f"Run it:  {command}"]]
        lines += ['import { test } from "node:test";', 'import assert from "node:assert/strict";',
                  "// Your files stay as they are, and no program starts: the call works on copies. This import comes before your code's.",
                  f"import {'{ exitCode } from ' if ends else ''}{json.dumps(f'./{self._guard_url(t.rel)}')};",
                  f"import * as subject from {json.dumps(importer)};", "",
                  "// A CommonJS module's exports arrive as its default export.",
                  *(["const exported = subject.default;"] if self.compiles else [
                      'const exported = { ...(subject.default && typeof subject.default === "object" ? subject.default : {}),'
                      " ...subject };"]),
                  f"const {self._binding(t)} = exported[{json.dumps(t.owner)}];", "",
                  f"test({json.dumps(' '.join(title.split())[:200])}, {'async ' if later else ''}() => {{",
                  *[f"  {line}" for line in body], "});", ""]
        return "\n".join(lines)

    def _guard_url(self, rel: str) -> str:
        """The guard, as a test of this file imports it: with the folder your code runs in, where it isn't your project's own."""
        folder = self._folder(rel)
        return GUARD_FILE + (f"?folder={urllib.parse.quote(folder, safe='')}" if folder else "")

    def _run_test(self, rel: str, t: Target, old: bool = False) -> tuple[str, str]:
        """How a finding's test ends, in a process of its own: on your code, or on the old commit's, which the guard then finds
        before any of it loads."""
        here, env = self.findings_dir.as_uri(), self._env()
        hooks = ["--import", f"{here}/{HOOK_FILE}"]
        if old:
            hooks += ["--import", f"{here}/{self._guard_url(t.rel)}"]
            env["LLMPROOF_OLD"] = str(self.ws.file("js-old", self._then()))
        run = sandbox.run(self._node(*hooks, str(self.root / rel)), self.ws.scratch(), env, 90)
        if run.timed_out:
            return "timeout", ""
        return ("passed" if run.code == 0 else "failed"), run.output

    def finish(self, candidates: list[_Candidate]) -> None:
        self.findings_dir.mkdir(parents=True, exist_ok=True)
        for old in self.findings_dir.glob("*.test.mjs"):
            if "llmproof" in old.read_text(encoding="utf-8", errors="replace")[:200]:
                old.unlink()
        if not candidates:
            return
        node = f"node {TRANSFORM_FLAG}" if self.transform else "node"
        resolver = RESOLVER.read_text(encoding="utf-8")
        if self.compiles:
            resolver = resolver.replace(COMPILES, "const COMPILE = true;")
        sandbox.write_own(self.findings_dir / HOOK_FILE, resolver.replace("//   node --import", f"//   {node} --import"))
        root = os.path.relpath(self.root, self.findings_dir).replace(os.sep, "/")
        sandbox.write_own(self.findings_dir / GUARD_FILE, GUARD.read_text(encoding="utf-8")
                          + IN_PLACE % {"root": json.dumps(root), "shared": json.dumps(self.shared)})
        out = self.o.out.strip("/\\")
        written = []
        for c in candidates[: self.o.max_findings]:
            stem = re.sub(r"[^0-9a-zA-Z]+", "_", c.target.label).strip("_").lower() + f"_{c.kind}"
            rel = f"{out}/findings/{stem}.test.mjs"
            command = f"{node} --import ./{out}/findings/{HOOK_FILE} --test {rel}"
            sandbox.write_own(self.root / rel, self._source(c, stem, command))
            written.append((c, rel, stem, command))
        if written:
            self.say(f"Checking each of the {self.plural(len(written), 'JavaScript finding')} by running its test twice")
        for c, rel, stem, command in written:
            runs = [self._run_test(rel, c.target), self._run_test(rel, c.target)]
            checked = None
            if c.kind == "changed" and runs[0][0] == runs[1][0] == "failed" and self.base_dir is not None:
                if self._run_test(rel, c.target, old=True)[0] == "passed":
                    checked = f"fails on your code (2 fresh runs), passes on {self.base.sha[:7]}"
            elif c.kind == "crash" and runs[0][0] == runs[1][0] == "failed" and c.expect["x"][0] in runs[0][1]:
                checked = f"fails on your code with {c.expect['x'][0]} (2 fresh runs)"
            if checked is None:
                (self.root / rel).unlink()
                self.result.stats.dropped += 1
                continue
            t = c.target
            call = self._call(t, c.row)
            at = c.expect.get("at") if c.kind == "crash" else None
            line = int(at[1]) if at else t.start
            suspect_rel = Path(at[0]).resolve().relative_to(self.root.resolve()).as_posix() if at else t.rel
            try:
                code = (self.root / suspect_rel).read_text(encoding="utf-8").splitlines()[line - 1].strip()
                suspect = {"file": suspect_rel, "line": line, "code": code} if at else None
            except (OSError, IndexError, ValueError):
                suspect = None
            if c.kind == "changed":
                facts = [*([("uses", f"{t.uses}, which the change altered")] if t.uses else []),
                         ("input", call), ("before", describe(c.expect)), ("now", describe(c.other)),
                         ("differs on", f"{c.extra['differs']} of {c.extra['compared']} inputs tried")]
                expected, actual = describe(c.expect), describe(c.other)
            else:
                facts = [("input", call), ("now", describe(c.expect)), ("where", f"{suspect_rel}, line {line}"),
                         ("why it counts", "every argument matches the function's declared types"),
                         ("crashes on", f"{c.extra['count']} of {c.extra['total']} inputs tried")]
                expected, actual = "no accidental error", describe(c.expect)
            self.result.findings.append(self.Finding(
                c.kind, t.label, t.rel, line, self.TITLES[c.kind], call, facts, expected, actual, suspect, rel, stem,
                (self.root / rel).read_text(encoding="utf-8"), command, checked))

    # -------------------------------------------------------------- the whole check

    def go(self, limit: int) -> None:
        self.import_errors: list[tuple] = []
        self.say(f"Checking the changed JavaScript/TypeScript in {self.plural(len(self.changes), 'file')}")
        targets = self.targets(limit)
        self.result.changed += [t.label for t in targets]
        if not targets:
            if self.import_errors and not self.result.findings and not self.result.stats.functions:
                rel, error = self.import_errors[0]
                self.result.stopped = f"could not import the changed code: {rel}: {error}"
            return
        seeds = self.seeds(targets)
        plans = {t.key: self.plan(t, seeds[t.key]) for t in targets}
        current = self.run([(t, plans[t.key]) for t in targets], repeat=10)
        ran = []
        for t in targets:
            entry = current.get(t.key, {})
            if entry.get("status") != "ran":
                self.note(f"skipped {t.label}: {entry.get('reason', 'it did not run')}")
            elif entry.get("nondeterministic"):
                self.note(f"skipped {t.label}: it gives different results for the same input "
                          "(randomness, the clock, or shared state)")
            else:
                ran.append(t)
        old_paths = {c.path: c.old_path for c in self.changes}
        olds = [t for t in ran if t.in_base]
        unrun = {t.key: [i for i, o in enumerate(current[t.key]["outcomes"]) if not o or o["k"] == "timeout"] for t in olds}
        some = [(t, plans[t.key]) for t in olds if len(unrun[t.key]) < len(plans[t.key])]
        old = self.run(some, repeat=0, rel_of=lambda t: old_paths[t.rel], old=True, skip=unrun) if some and self.base_dir else {}
        candidates, intended = [], []
        for t in ran:
            cur, then = current[t.key]["outcomes"], old.get(t.key, {})
            found = None
            if t.in_base and then.get("status") == "ran":
                found = self.compare(t, plans[t.key], cur, then["outcomes"])
                if _waits(cur) and _waits(then["outcomes"]) is False:
                    self.note(f"{t.label} now returns a promise, where it returned a value: code that calls it and doesn't await it breaks")
            elif not t.in_base:
                found = self.crash(t, plans[t.key], cur)
            elif then:
                self.note(f"skipped {t.label}: its old version couldn't be called ({then['reason']}), so there was nothing to compare it with")
                continue
            self._count(t, cur, then.get("outcomes") or [], found is not None)
            if found is None:
                continue
            phrase = None
            if found.kind == "changed" and not self.o.strict and self.intent:
                phrase = (self.intent.mentions(t.member) or (self.intent.mentions(t.owner) if t.kind == "class" else None)
                          or (self.intent.mentions(t.uses) if t.uses else None) or self._names_inputs(found, plans[t.key]))
            if phrase:
                intended.append((found, phrase))
            else:
                candidates.append(found)
        for c, phrase in intended:
            self.result.intended.append({"function": c.target.label, "call": self._call(c.target, c.row),
                                         "before": describe(c.expect), "now": describe(c.other), "matched": phrase})
        self.finish(candidates)

    def _why(self, left: list[dict], needs: str) -> str:
        """Why these inputs were left out, for a note: for what only the program that runs the code provides, another machine,
        or something this one lacks."""
        used, without = [o for o in left if o["k"] == "host"], [o["lacks"] for o in left if o.get("lacks")]
        return " or ".join(([host_use(used[0])] if used else []) + ([f"{needs} {lacks.named(without, self.ws.hidden)}"] if without else []))

    def _count(self, t: Target, cur: list, before: list, proven: bool) -> None:
        """Count a function that was checked, and say which inputs were left out of that: those on which one version used what
        only the program that runs the code provides, reached for another machine, or went without something this one lacks
        that the other never asked for; and those on which it didn't end."""
        tried = [(i, o) for i, o in enumerate(cur) if o is not None and o["k"] != "timeout"]
        endless, late = sum(o is not None and o["k"] == "timeout" for o in cur), f"it hadn't ended after {self.o.call_timeout:g} s"
        if not tried:
            self.note(f"skipped {t.label}: " + (f"{late} on any input llmproof tried" if endless
                                                else "the run of its file ended before it was called"))
            return
        if endless:
            rest = len(cur) - len(tried) - endless
            self.note(f"{t.label}: on {endless} of {len(tried) + endless} inputs llmproof tried, {late}, so they were left out"
                      + (f", and {rest} more weren't tried" if rest else ""))
        then = {i: before[i] for i, _ in tried if i < len(before) and before[i]}

        def lost(one: dict, other: dict | None) -> bool:
            return one["k"] == "host" or bool(outcomes.missing(one, dict(other, lacks=[])) if other else one.get("lacks"))

        without = [o for _, o in tried if o["k"] == "host" or o.get("lacks")]
        broke = [o for _, o in tried if self._accident(o)]
        if not proven and len(without) + len(broke) == len(tried):
            why = ([self._why(without, "needs")] if without else []) + (
                [f"ended in an error of its own ({describe(broke[0])}), so llmproof can't tell what this function takes, and checked "
                 "nothing of what it does"] if broke else [])
            self.note(f"skipped {t.label}: each input llmproof tried {' or '.join(why)}")
            return
        out = [i for i, o in tried if lost(o, then.get(i))]
        self.result.stats.functions += 1
        self.result.stats.inputs += len(tried) - len(out)
        if out:
            self.note(f"{t.label}: {len(out)} of {len(tried)} inputs llmproof tried {self._why([cur[i] for i in out], 'need')}, "
                      "so they were left out")
        usable = [i for i, _ in tried if i not in out]
        gone = [then[i] for i in usable if i in then and lost(then[i], cur[i])]
        if gone and len(gone) == len(usable):
            self.note(f"{t.label}: on each input llmproof tried, the old version {self._why(gone, 'needed')}, so none was "
                      "compared")
        elif gone:
            self.note(f"{t.label}: on {len(gone)} of {len(usable)} inputs llmproof tried, the old version "
                      f"{self._why(gone, 'needed')}, so they were left out")

    def _names_inputs(self, c: _Candidate, inputs: list) -> str | None:
        """The intent's words for a value in each input whose behaviour changed, if it names one in each."""
        phrase = None
        for i in c.extra.get("diffs", []):
            found = next(filter(None, (self.intent.names_value(v) for v in _scalars(inputs[i]))), None)
            if found is None:
                return None
            phrase = phrase or found
        return phrase


def check(root: Path, base, changes: list, intent, options, ws, say, result, limit: int) -> None:
    """The JavaScript and TypeScript part of a check: findings, notes and counts go into ``result``."""
    changes = skip_built(root, [c for c in changes if runs(root, c.path) and c.altered], result)
    if not changes:
        return
    node, why = find_node(getattr(options, "node", None))
    if node is None:
        message = f"{len(changes)} changed JavaScript/TypeScript file(s) were not checked: {why}"
        if result.stats.functions or result.findings:
            result.notes.append(message)
        else:
            result.stopped = message
        return
    _JsRun(root, base, changes, intent, options, ws, say, result, node).go(limit)
