"""What a TypeScript type allows: a reader for types as they are written, and values of each, typical first.

A value is a small recipe, which the JavaScript harness builds (_jsharness.mjs) and a finding's test writes out (jsengine.js_value):
{"v": 1} a number, string, boolean or null; {"u": 1} undefined; {"bi": "7"} a BigInt; {"a": [...]} an array; {"o": [[name, value]]}
an object; {"d": ISO} a Date; {"m": [[key, value]]} a Map; {"s": [...]} a Set; {"f": value} a function that returns it; {"p": value}
a promise of it; {"new": [class, arguments]} an object of one of Node's own classes (MADE).

The types your files declare (interfaces, aliases, enums) arrive with the text of each, in a table for each file (Types.tables): the
harness finds them, in the file that names one and in those it imports from. A type this reader doesn't know, or one that rests on a
type it doesn't, has no values (Types.values): llmproof can't tell which are valid. It guesses at that part alone (Types.guesses), and
a function called with a guess is only ever compared with its old version, never blamed for a crash.
"""

from __future__ import annotations

import functools
import json
import random
import re

NUMBERS = [1, 0, -1, 2, 10, 100, 2.5, -0.5, 1000000, 2147483647]
STRINGS = ["hello", "", "a", " ", "Hello World", "0", "ünïcödé", "x" * 40]
DATES = ["2024-01-15T10:30:00.000Z", "1970-01-01T00:00:00.000Z", "2000-02-29T23:59:59.000Z"]
MADE: dict[str, list] = {  # Node's own classes that a value can be made of, and what it is made with
    "URL": [[{"v": "https://example.com/a?b=1#c"}], [{"v": "http://localhost:3000/"}]],
    "URLSearchParams": [[{"v": "a=1&b=two"}], [{"v": ""}]],
    "RegExp": [[{"v": "a"}, {"v": "g"}], [{"v": "^\\d+$"}]],
    "Error": [[{"v": "it failed"}]],
    "Headers": [[{"o": [["content-type", {"v": "application/json"}]]}], []],
    "FormData": [[]],
    "Request": [[{"v": "http://localhost:3000/api/items?id=1"}]],
    "Uint8Array": [[{"a": [{"v": 104}, {"v": 105}]}], [{"a": []}]],
}
# What a string is likely to be, by the name it goes by: code that reads a date or an address as one gets past that line
_BY_NAME = [(re.compile(pattern), value) for pattern, value in (
    (r"(?i:e-?mail)", "ann@example.com"), (r"(?i:phone|mobile)", "+14155550123"),
    (r"(?i:url|uri|href|website|avatar|image|logo|photo|thumbnail)$|^(?:src|link)$|[a-z](?:Src|Link)$", "https://example.com/a.png"),
    (r"(?i:date|timestamp|birthday)|[a-z](?:At|On)$|_(?:at|on)$|^(?:start|end|since|until)s?$", "2024-01-15T10:30:00.000Z"),
    (r"(?i:currency)", "USD"), (r"(?i:locale)$|^lang(?:uage)?$", "en-US"), (r"(?i:colou?r)$", "#336699"),
    (r"^slug$|[a-z]Slug$", "a-name"), (r"(?i:time-?zone)|^tz$", "UTC"),
)]


class Unread(Exception):
    """A type written in a way this reader doesn't know: nothing is guessed from it."""


class Spent(Unread):
    """More types than llmproof goes through for one parameter."""


# ------------------------------------------------------------------ reading a type

_TOKEN = re.compile(r"""(?P<gap>\s+|//[^\n]*|/\*.*?\*/)
    |(?P<text>'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")|(?P<pattern>`(?:[^`\\]|\\.)*`)
    |(?P<number>\d(?:[\w.]|(?<=e)-)*)|(?P<name>[A-Za-z_$][\w$]*)|(?P<mark>=>|\.\.\.|.)""", re.S | re.X)
_PAIRS = {"(": ")", "[": "]", "{": "}", "<": ">"}
UNKNOWN = ("unknown",)  # a type read past, and not understood

# A type is a tuple: ("name", name, [arguments]), ("literal", recipe), ("union", [types]), ("both", [types]), ("list", type),
# ("row", [(type, optional, rest)]), ("object", [(name, type, optional)], type of any other member or None),
# ("mapped", name, type of the names it goes through, type of each member, optional: True, or None for "as it is there"),
# ("function", [(type, optional, rest)], type returned), ("member", type, type), ("keys", type), ("typeof", name), UNKNOWN.


class _Reader:
    def __init__(self, text: str):
        self.tokens: list[tuple[str, str, bool]] = []  # its kind, its text, and whether a new line comes before it
        line = False
        for match in _TOKEN.finditer(text):
            if match.lastgroup == "gap":
                line = line or "\n" in match.group()
            else:
                self.tokens.append((str(match.lastgroup), match.group(), line))
                line = False
        self.i = 0

    def peek(self, ahead: int = 0) -> str:
        return self.tokens[self.i + ahead][1] if self.i + ahead < len(self.tokens) else ""

    def kind(self, ahead: int = 0) -> str:
        return self.tokens[self.i + ahead][0] if self.i + ahead < len(self.tokens) else ""

    def fresh(self) -> bool:
        """Whether the next token starts a line."""
        return self.i < len(self.tokens) and self.tokens[self.i][2]

    def take(self, *wanted: str) -> bool:
        if self.peek() in wanted and self.kind() in ("mark", "name"):
            self.i += 1
            return True
        return False

    def need(self, wanted: str) -> None:
        if not self.take(wanted):
            raise Unread(f"{wanted} expected, not {self.peek()!r}")

    def past(self, opening: str) -> None:
        """Past the bracket that closes the one here."""
        self.need(opening)
        closing = [_PAIRS[opening]]
        while closing:
            mark = self.peek()
            if not mark:
                raise Unread("a bracket that nothing closes")
            if self.kind() == "mark" and mark in _PAIRS:
                closing.append(_PAIRS[mark])
            elif self.kind() == "mark" and mark == closing[-1]:
                closing.pop()
            self.i += 1

    # ---- types

    def type(self) -> tuple:
        found = self.one_of("|", lambda: self.one_of("&", self.prefixed, "both"), "union")
        if self.peek() == "extends" and not self.fresh():  # a condition: T extends string ? A : B
            self.i += 1
            self.type()
            for mark in "?:":
                self.need(mark)
                self.type()
            return UNKNOWN
        if self.peek() == "is" and not self.fresh():  # a type guard, which returns true or false
            self.i += 1
            self.type()
            return ("name", "boolean", [])
        return found

    def one_of(self, mark: str, read, kind: str) -> tuple:
        self.take(mark)
        parts = [read()]
        while self.take(mark):
            parts.append(read())
        return parts[0] if len(parts) == 1 else (kind, parts)

    def prefixed(self) -> tuple:
        if self.kind() == "name" and self.kind(1) in ("name", "text") or self.peek(1) in ("(", "[", "{"):
            if self.take("keyof"):
                return ("keys", self.prefixed())
            if self.take("readonly"):
                return self.prefixed()
            if self.peek() in ("unique", "infer", "asserts") and self.kind(1) == "name":
                self.i += 1
                self.prefixed()
                return UNKNOWN
        found = self.plain()
        while self.peek() == "[" and not self.fresh():
            self.i += 1
            if self.take("]"):
                found = ("list", found)
            else:
                found = ("member", found, self.type())
                self.need("]")
        return found

    def plain(self) -> tuple:
        kind, text = self.kind(), self.peek()
        if text == "(" and kind == "mark":
            if self.is_function():
                return self.function()
            self.i += 1
            found = self.type()
            self.need(")")
            return found
        if text == "<" and kind == "mark":  # a function with types of its own
            self.past("<")
            return self.function()
        if text == "{" and kind == "mark":
            return self.object()
        if text == "[" and kind == "mark":
            return self.row()
        self.i += 1
        if kind == "text":
            return ("literal", {"v": re.sub(r"\\(.)", r"\1", text[1:-1])})
        if kind == "pattern":
            return UNKNOWN if "${" in text else ("literal", {"v": text[1:-1]})
        if text == "-" and self.kind() == "number":
            self.i += 1
            return self.number("-" + self.peek(-1))
        if kind == "number":
            return self.number(text)
        if kind != "name":
            raise Unread(f"no type starts with {text!r}")
        if text in ("true", "false"):
            return ("literal", {"v": text == "true"})
        if text in ("new", "abstract"):
            self.take("new")
            if self.peek() == "<":
                self.past("<")
            self.function()
            return UNKNOWN
        if text == "import":  # import('./types').Money
            self.past("(")
            while self.take("."):
                self.i += 1
            if self.peek() == "<":
                self.past("<")
            return UNKNOWN
        name = text
        while self.peek() == "." and self.kind(1) == "name":
            name += "." + self.peek(1)
            self.i += 2
        if text == "typeof" and self.kind() == "name":
            name = self.peek()
            self.i += 1
            while self.peek() == "." and self.kind(1) == "name":
                name += "." + self.peek(1)
                self.i += 2
            return ("typeof", name)
        return ("name", name, self.arguments())

    @staticmethod
    def number(text: str) -> tuple:
        if text.endswith("n"):
            return ("literal", {"bi": str(int(text[:-1], 0))})
        plain = text.replace("_", "")
        try:
            return ("literal", {"v": int(plain, 0) if re.fullmatch(r"-?(?:0[xob]\w+|\d+)", plain, re.I) else float(plain)})
        except ValueError:
            raise Unread(text) from None

    def arguments(self) -> list:
        found: list = []
        if self.peek() == "<" and not self.fresh():
            self.i += 1
            while not self.take(">"):
                found.append(self.type())
                if not self.take(",") and self.peek() != ">":
                    raise Unread("the arguments of a type")
        return found

    def is_function(self) -> bool:
        """Whether the bracket here holds a function's parameters."""
        start = self.i
        try:
            self.past("(")
            return self.peek() == "=>"
        except Unread:
            return False
        finally:
            self.i = start

    def function(self) -> tuple:
        params = self.parameters()
        self.need("=>")
        return ("function", params, self.type())

    def parameters(self) -> list:
        """[(type, optional, rest)] of a bracketed list, which may have none of the types."""
        found = []
        self.need("(")
        while not self.take(")"):
            rest = self.take("...")
            name = None
            if self.peek() in ("{", "["):
                self.past(self.peek())
            else:
                name = self.peek()
                self.i += 1
            optional = self.take("?")
            of = self.type() if self.take(":") else ("name", "any", [])
            if name != "this":
                found.append((of, optional, rest))
            if not self.take(",") and self.peek() != ")":
                raise Unread("a function's parameters")
        return found

    def object(self) -> tuple:
        members: list = []
        others = None
        self.need("{")
        while not self.take("}"):
            if self.take(";", ","):
                continue
            if not members and others is None and "in" in (self.peek(2), self.peek(3), self.peek(4)) and "[" in (
                    self.peek(), self.peek(1), self.peek(2)):
                return self.mapped()
            if self.peek() in ("readonly", "get", "set", "static") and (self.kind(1) in ("name", "text") or self.peek(1) == "["):
                self.i += 1
            if self.take("["):  # [name: string]: the type of any other member
                if self.kind() != "name" or self.peek(1) != ":":
                    raise Unread("a name worked out")
                self.i += 2
                self.type()
                self.need("]")
                self.need(":")
                others = self.type()
                continue
            if self.kind() not in ("name", "text", "number") or (self.peek() == "new" and self.peek(1) == "("):
                raise Unread("an object that is called")  # a signature of its own
            name = re.sub(r"\\(.)", r"\1", self.peek()[1:-1]) if self.kind() == "text" else self.peek()
            self.i += 1
            optional = self.take("?")
            if self.peek() == "<":
                self.past("<")
            if self.peek() == "(":
                params = self.parameters()
                members.append((name, ("function", params, self.type() if self.take(":") else ("name", "any", [])), optional))
            else:
                members.append((name, self.type() if self.take(":") else ("name", "any", []), optional))
            if self.peek() not in (";", ",", "}") and not self.fresh():
                raise Unread(f"a member that ends in {self.peek()!r}")
        return ("object", members, others)

    def mapped(self) -> tuple:
        """{ [K in Names]: Item[K] }, from past its bracket on."""
        if self.take("+", "-"):
            self.need("readonly")
        self.take("readonly")
        self.need("[")
        name = self.peek()
        self.i += 1
        self.need("in")
        names = self.type()
        self.need("]")  # one that gives the names others (as) isn't read
        optional: bool | None = None
        if self.take("-"):
            self.need("?")
            optional = False
        elif self.take("+", "?"):
            self.take("?")
            optional = True
        of = self.type() if self.take(":") else ("name", "any", [])
        self.take(";", ",")
        self.need("}")
        return ("mapped", name, names, of, optional)

    def row(self) -> tuple:
        found = []
        self.need("[")
        while not self.take("]"):
            rest = self.take("...")
            named = self.kind() == "name" and (self.peek(1) == ":" or (self.peek(1) == "?" and self.peek(2) == ":"))
            optional = False
            if named:
                self.i += 1
                optional = self.take("?")
                self.need(":")
            of = self.type()
            found.append((of, optional or self.take("?"), rest))
            if not self.take(",") and self.peek() != "]":
                raise Unread("a list of types")
        return ("row", found)


def read(text: str) -> tuple:
    """The type a text holds, whole."""
    reader = _Reader(text)
    found = reader.type()
    if reader.i < len(reader.tokens):
        raise Unread(f"{reader.peek()!r} after the type")
    return found


# ------------------------------------------------------------------ values of a type

def unique(items: list) -> list:
    seen, out = set(), []
    for item in items:
        key = repr(item)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


TEXT: tuple = ("name", "string", [])
_TREE = ("union", [TEXT, ("literal", {"v": None})])  # what React draws: a text, or nothing
_ELEMENT = {"className": (TEXT, True), "id": (TEXT, True), "children": (_TREE, True)}  # of what any HTML element takes
_HTML = re.compile(r"\w*HTMLAttributes|HTMLProps|SVGProps|SVGAttributes|DetailedHTMLProps|DOMAttributes|HTMLMotionProps")
_EMPTY = re.compile(r"CSSProperties|AriaAttributes|Attributes|RefAttributes|ClassAttributes|VariantProps"
                    r"|(?:DateTime|Number|Collator|List|PluralRules|RelativeTime)Format(?:ter)?Options|RequestInit|ResponseInit")  # each member is optional
_HANDLER = re.compile(r"\w*EventHandler|Dispatch|Function|VoidFunction|EffectCallback")
_SAME = ("Readonly", "NonNullable", "Awaited")
_COMPONENT = {"FC": 0, "FunctionComponent": 0, "VFC": 0, "SFC": 0, "memo": 0, "NextPage": 0, "ForwardRefRenderFunction": 1,
              "forwardRef": 1}  # React's own types of a component: which of their arguments its props are
_KNOWN = re.compile(r"react(?:-dom)?|preact(?:/compat)?|next|class-variance-authority|clsx|framer-motion|motion/react|lucide-react"
                    r"|react-icons(?:/\w+)?|(?:node:)?(?:url|buffer)")  # the packages whose types it knows by name (Types.of_library)
_NOTHING = ({"v": None}, {"u": 1})
ANYTHING: list[dict] = [{"v": "hello"}, {"v": 1}, {"v": None}, {"o": []}, {"a": []}, {"v": True}, {"u": 1}, {"v": ""}, {"v": 0},
                        {"o": [["a", {"v": 1}]]}, {"a": [{"v": 1}, {"v": 2}]}, {"v": False}, {"v": -1}, {"v": 2.5}]


class Types:
    """tables: what your files declare, a table for each file, the function's own first: {name: {"text", "params"}}, with "typeof x"
    for a constant's type, its value's text ("const" where each member keeps its own value); {name: {"at", "name"}} for one that the
    file takes from another, by the place of that one's table; and {name: {"from", "name"}} for a package's.
    consts: the "numbers" and "strings" the function's code holds, those it compares with what goes by a name ("named"), and the
    "lengths" worth trying of a list or a text. generics: the function's own type parameters, as written."""

    DEEP = 8  # how far one written type nests before llmproof stops: 1 for an object, 2 for a list
    NAMES = 5  # and how far the types it names lead to one another

    def __init__(self, tables: list[dict] | None = None, consts: dict | None = None, generics: str = ""):
        self.tables, self.consts = tables or [{}], consts or {}
        self.budget = 0
        self.guessing = False  # whether a part that isn't known gets a value all the same (guesses)
        self.kept: dict[tuple, list] = {}  # the values of each type your files name, worked out once
        self.own = self._parameters(generics)

    @staticmethod
    def _parameters(text: str) -> list[tuple]:
        """[(name, the type it extends, its default)] of 'T extends string = "a", U'; a type is None where there is none."""
        reader, found = _Reader(text), []
        try:
            while reader.peek():
                if reader.peek() in ("const", "in", "out") and reader.kind(1) == "name":
                    reader.i += 1
                name = reader.peek()
                reader.i += 1
                bound = default = None
                if reader.take("extends"):
                    bound = reader.one_of("|", lambda: reader.one_of("&", reader.prefixed, "both"), "union")
                if reader.take("="):
                    default = reader.type()
                found.append((name, bound, default))
                if not reader.take(","):
                    break
        except Unread:
            pass
        return found

    def values(self, text: str, name: str = "", each: bool = False, place: int | None = None) -> list | None:
        """Values of a type, typical first; None where llmproof can't tell which there are. name: what goes by that type.
        each: of one item of the list that it is (...items: Item[]). place: of a function's argument, where the text is the type of
        the function: const total: Pricer = (a, b) => ..."""
        self.budget = 4000  # types looked at for one parameter: a schema's types can all name one another
        try:
            found = self.subject(text, each, place)
            return found and (self.known(found[0], found[1], 0, found[2], name) or None)
        except (Unread, RecursionError):
            return None

    def guesses(self, text: str, name: str = "", each: bool = False, place: int | None = None) -> list | None:
        """As ``values``, with a guess for each part of the type that isn't known; None where the whole of it isn't."""
        self.guessing = True
        try:
            return self.values(text, name, each, place)
        finally:
            self.guessing = False

    def simpler(self, text: str, value: dict, each: bool = False, place: int | None = None) -> list[tuple[tuple, dict | None]]:
        """Each way to make a value of a type simpler that the type allows: (the place in the value, what goes there, None for nothing).
        A list goes without an item, an object without a member it may lack, and the least that the type allows stands for more."""
        return self._changes(self._simpler, text, value, each, place)

    def longer(self, text: str, value: dict, items: int, each: bool = False, place: int | None = None) -> dict:
        """A value of a type with this many items in each of its lists: its own again and again, or typical ones."""
        return changed(value, self._changes(functools.partial(self._longer, items), text, value, each, place))

    def _changes(self, find, text: str, value: dict, each: bool, place: int | None) -> list:
        self.budget, self.guessing = 4000, True
        ways: list[tuple[tuple, dict | None]] = []
        try:
            found = self.subject(text, each, place)
            if found:
                find(*found, value, (), ways)
        except (Unread, RecursionError):
            pass
        finally:
            self.guessing = False
        return ways

    def _simpler(self, node: tuple, env: dict, inside: tuple, value: dict, at: tuple, ways: list) -> None:
        (kind, held), = value.items()
        if kind not in ("a", "o") or not held:
            return
        node, env, inside = self.shape(node, env, inside)
        least = min(self.of(node, env, 0, inside) or [value], key=weight)
        if weight(least) < weight(value):
            ways.append((at, least))
        node, env, inside = self._own(node, env, inside, value)
        if kind == "a":
            if node[0] == "list" and len(held) > 3:  # cut short at any place: a page of 20 takes 21 items to show
                ways += [(at, {"a": held[:n]}) for n in range(1, len(held))]
            for i, item in enumerate(held):
                if node[0] == "list":
                    ways.append(((*at, i), None))
                    self._simpler(node[1], env, inside, item, (*at, i), ways)
                elif node[0] == "row" and i < len(node[1]) and not node[1][i][2]:
                    self._simpler(node[1][i][0], env, inside, item, (*at, i), ways)
            return
        members = self.members(node, env, inside) or {}
        for name, item in held:
            if name in members:
                of, scope, under, optional = members[name]
                if optional:
                    ways.append(((*at, name), None))
                self._simpler(of, scope, under, item, (*at, name), ways)

    def _longer(self, items: int, node: tuple, env: dict, inside: tuple, value: dict, at: tuple, ways: list) -> None:
        (kind, held), = value.items()
        if kind not in ("a", "o"):
            return
        node, env, inside = self._own(node, env, inside, value)
        if kind == "a" and node[0] == "list" and len(held) < items:
            some = held or next((v["a"] for v in self.of(node, env, 0, inside) or [] if v.get("a")), [])
            ways += [(at, {"a": (some * items)[:items]})] if some else []
        elif kind == "o":
            members = self.members(node, env, inside) or {}
            for name, item in held:
                if name in members:
                    of, scope, under, _ = members[name]
                    self._longer(items, of, scope, under, item, (*at, name), ways)

    def _own(self, node: tuple, env: dict, inside: tuple, value: dict) -> tuple[tuple, dict, tuple]:
        """The type that a list or an object has, of those it may have: behind names, and the one of several that fits."""
        node, env, inside = self.shape(node, env, inside)
        if node[0] == "union":
            node, env, inside = self._part(node[1], env, inside, value) or (UNKNOWN, env, inside)
        if node[0] == "name" and node[2] and self.library(node[1], env) in ("Array", "ReadonlyArray"):
            node = ("list", node[2][0])
        return node, env, inside

    def _part(self, parts: list, env: dict, inside: tuple, value: dict) -> tuple[tuple, dict, tuple] | None:
        """Which of several types a value is of: the first with its members, and with the texts it has where they are fixed."""
        (kind, held), = value.items()
        for part in parts:
            node, scope, under = self.shape(part, env, inside)
            if node[0] == "union":
                found = self._part(node[1], scope, under, value)
                if found:
                    return found
            elif kind == "a" and (node[0] in ("list", "row") or (node[0] == "name" and node[2])):
                return node, scope, under
            elif kind == "o" and node[0] not in ("list", "row", "literal"):
                members, there = self.members(node, scope, under), {name: json.dumps(item) for name, item in held}
                if members is None or not there.keys() <= members.keys():
                    continue
                fixed = {n: self.shape(of, scope_, under_)[0] for n, (of, scope_, under_, _) in members.items()}
                if all(optional or n in there for n, (_, _, _, optional) in members.items()) and all(
                        there[n] == json.dumps(of[1]) for n, of in fixed.items() if n in there and of[0] == "literal"):
                    return node, scope, under
        return None

    def subject(self, text: str, each: bool, place: int | None) -> tuple[tuple, dict, tuple] | None:
        """The type of a parameter (as for ``values``), with its scope and the names it is under; None where the text doesn't say."""
        node, env, inside = read(text), self.scope(self.own, [], {}, 0), ()
        if place is not None:
            node, env, inside = self.shape(node, env, inside)
            if node[0] == "name":
                called, given = self.library(node[1], env), node[2]
                if called in _COMPONENT and place == 0 and len(given) > _COMPONENT[called]:
                    return given[_COMPONENT[called]], env, inside
                return (("literal", {"v": None}), env, inside) if called == "forwardRef" and place == 1 else None
            if node[0] != "function" or not node[1]:
                return None
            of, optional, each = node[1][min(place, len(node[1]) - 1)]
            if place >= len(node[1]) and not each:
                return None
            node = ("union", [of, ("name", "undefined", [])]) if optional else of
        if each:
            node, env, inside = self.shape(node, env, inside)
            if node[0] == "name" and node[2] and self.library(node[1], env) in ("Array", "ReadonlyArray"):
                node = node[2][0]
            elif node[0] == "list":
                node = node[1]
            else:
                return None
        return node, env, inside

    @staticmethod
    def scope(params: list[tuple], given: list, env: dict, at: int) -> dict:
        """What each type parameter stands for: the type given, its default, the type it extends, or any at all. "": the table of the
        file that the type is written in."""
        inner: dict = {"": at}
        for i, (name, bound, default) in enumerate(params):
            inner[name] = (given[i], env) if i < len(given) else (default or bound or ("union", [("name", "number", []), TEXT]), inner)
        return inner

    # ---- what a name stands for

    def declaration(self, name: str, env: dict) -> tuple[int, str, dict | None]:
        """(the table, the name in it, what it says) for a type that a text in this scope names; None for one no file declares."""
        at = env.get("", 0)
        for _ in range(12):
            found = self.tables[at].get(name) if at < len(self.tables) else None
            if found is None or "at" not in found:
                return at, name, found
            at, name = found["at"], found["name"]
        return at, name, None

    def library(self, name: str, env: dict) -> str | None:
        """What TypeScript, Node or React themselves call a type; None for one that is yours, or another package's."""
        _, _, found = self.declaration(name, env)
        first, _, last = name.rpartition(".")
        if name in env or (found is None and first and first.split(".")[0] not in ("React", "JSX", "NodeJS", "Intl")):
            return None
        if found is None:
            return last
        return found["name"].rpartition(".")[2] if _KNOWN.fullmatch(found.get("from") or "") else None

    def named(self, node: tuple, env: dict, inside: tuple) -> tuple[tuple, dict, tuple] | None:
        """The type that a name stands for, with its scope and the names it is under; None for one nothing declares."""
        _, name, given = node
        if name in env:
            of, scope = env[name]
            return of, scope, inside
        at, known, found = self.declaration(name, env)
        if found is None or not found.get("text"):
            return None
        return read(found["text"]), self.scope(self._parameters(found.get("params") or ""), given, env, at), (*inside, (at, known))

    def constant(self, name: str, env: dict) -> tuple[tuple, dict]:
        """The type of a constant your file sets to a literal, and its scope: each member's own value (as const), or its kind."""
        at, _, found = self.declaration(f"typeof {name}", env)
        if found is None or not found.get("text"):
            return UNKNOWN, {}
        of = read(found["text"])
        return of if found.get("const") else _widened(of), {"": at}

    def shape(self, node: tuple, env: dict, inside: tuple) -> tuple[tuple, dict, tuple]:
        """A type as it is built, behind the names that lead to it."""
        for _ in range(20):
            if node[0] == "typeof":
                node, env = self.constant(node[1], env)
            elif node[0] == "name" and node[2] and self.library(node[1], env) in _SAME:
                node = node[2][0]
            elif node[0] == "name":
                found = self.named(node, env, inside)
                if found is None:
                    return node, env, inside
                node, env, inside = found
            else:
                break
        return node, env, inside

    def members(self, node: tuple, env: dict, inside: tuple) -> dict | None:
        """{name: (type, scope, names it is under, optional)} of an object's members; None where they can't all be known."""
        self.spend()
        node, env, inside = self.shape(node, env, inside)
        if len(inside) > self.NAMES + 3:
            return None
        if node[0] == "object":
            return {name: (of, env, inside, optional) for name, of, optional in node[1]} if node[2] is None else None
        if node[0] == "mapped":
            _, called, names, of, optional = node
            keys = self.keys(names, env, inside)
            if keys is None:
                return None
            there = (self.members(names[1], env, inside) or {}) if names[0] == "keys" and optional is None else {}
            return {key: (of, {**env, called: (("literal", {"v": key}), env)}, inside, there[key][3] if key in there else bool(optional))
                    for key in keys}
        if node[0] == "both":
            found: dict = {}
            for part in node[1]:
                more = self.members(part, env, inside)
                if more is None and not self.guessing:
                    return None
                found.update(more or {})
            return found
        name, given = self.library(node[1], env) if node[0] == "name" else None, node[2] if node[0] == "name" else []
        if name is None:
            return None
        if name in ("Partial", "Required") and given:
            of_ = self.members(given[0], env, inside)
            return None if of_ is None else {k: (*v[:3], name == "Partial") for k, v in of_.items()}
        if name in ("Pick", "Omit") and len(given) == 2:
            of_, keys = self.members(given[0], env, inside), self.keys(given[1], env, inside)
            if of_ is None or keys is None:
                return None
            return {k: v for k, v in of_.items() if (k in keys) == (name == "Pick")}
        if name == "Record" and len(given) == 2:
            keys = self.keys(given[0], env, inside)
            return None if keys is None else {k: (given[1], env, inside, False) for k in keys}
        if name == "PropsWithChildren":
            of_ = self.members(given[0], env, inside) if given else {}
            return None if of_ is None else {**of_, "children": (_TREE, {}, (), True)}
        if name in ("ComponentProps", "ComponentPropsWithoutRef", "ComponentPropsWithRef") and given and given[0][0] == "literal" \
                or _HTML.fullmatch(name):
            return {k: (of, {}, (), optional) for k, (of, optional) in _ELEMENT.items()}
        return {} if _EMPTY.fullmatch(name) else None

    def keys(self, node: tuple, env: dict, inside: tuple) -> list | None:
        """The names a type of names allows: 'a' | 'b', or keyof another."""
        node, env, inside = self.shape(node, env, inside)
        if node[0] == "keys":
            of_ = self.members(node[1], env, inside)
            return None if of_ is None else list(of_)
        parts = node[1] if node[0] == "union" else [node]
        found: list[str] = []
        for part in parts:
            if part[0] == "literal" and "v" in part[1]:
                found.append(str(part[1]["v"]))
                continue
            more = self.keys(part, env, inside) if part is not node and part[0] in ("name", "keys", "union", "member") else None
            if more is None and (part[0] == "member" or (part[0] == "name" and part[2])):  # (typeof SIZES)[number], Exclude<Key, 'id'>
                values = self.of(part, env, 1, inside)
                more = [str(v["v"]) for v in values] if values and all(isinstance(v.get("v"), str) for v in values) else None
            if more is None:
                return None
            found += more
        return list(dict.fromkeys(found))

    def spend(self) -> None:
        self.budget -= 1
        if self.budget < 0:
            raise Spent

    # ---- values

    def of(self, node: tuple, env: dict, depth: int, inside: tuple, name: str = "") -> list | None:
        """Values of a type that is a part of another: as ``known``, with a guess for one that isn't where llmproof is guessing."""
        if not self.guessing:
            return self.known(node, env, depth, inside, name)
        try:
            found = self.known(node, env, depth, inside, name)
        except Spent:
            raise
        except Unread:
            found = None
        if found is not None:
            return found
        return ANYTHING[:4] if node[:2] == ("name", "any") else [{"a": []}] if node[0] in ("list", "row") else [{"o": []}]

    def known(self, node: tuple, env: dict, depth: int, inside: tuple, name: str = "") -> list | None:
        """Values of a type, typical first; none ([]) where one that ends can't be had (a tree in itself, never); None for a type
        that isn't known. name: what goes by it."""
        self.spend()
        if depth > self.DEEP:  # under a name, a member that may be left out is, and a list there is empty
            return [] if inside else None
        kind = node[0]
        if kind == "literal":
            return [node[1]]
        if kind == "union":
            return self.either([self.of(part, env, depth, inside, name) for part in node[1]])
        if kind == "both":
            return self.both(node[1], env, depth, inside, name)
        if kind == "list":
            return self.listed(self.of(node[1], env, depth + 2, inside, _singular(name)))
        if kind == "row":
            return self.row(node[1], env, depth, inside)
        if kind == "object":
            if node[2] is not None and not node[1]:
                return _by_any_name(self.of(node[2], env, depth + 1, inside))
            return self.object({n: (of, env, inside, optional) for n, of, optional in node[1]}, depth)
        if kind == "function":
            returned = self.of(node[2], env, depth + 1, inside)
            return None if returned is None else [{"f": returned[0] if returned else {"u": 1}}]
        if kind == "mapped":
            members = self.members(node, env, inside)
            if members is None and self.shape(node[2], env, inside)[0] == TEXT:
                return _by_any_name(self.of(node[3], env, depth + 1, inside))
            return None if members is None else self.object(members, depth)
        if kind == "keys":
            keys = self.keys(node, env, inside)
            return None if keys is None else [{"v": key} for key in keys]
        if kind == "member":
            return self.member(node, env, depth, inside, name)
        if kind == "typeof":
            of_, scope = self.constant(node[1], env)
            return self.of(of_, scope, depth, inside, name)
        return self.of_name(node, env, depth, inside, name) if kind == "name" else None

    @staticmethod
    def either(parts: list) -> list | None:
        """One of several types: the first value of each, then the rest."""
        if any(part is None for part in parts):
            return None
        return unique([part[0] for part in parts if part] + [value for part in parts for value in part[1:]])

    def listed(self, items: list | None) -> list | None:
        if not items:
            return None if items is None else [{"a": []}]
        first, rest = items[0], items[1:] or items
        found = [{"a": [first]}, {"a": []}, {"a": [first, rest[0]]}, {"a": [rest[-1], first, rest[0]]}]
        most, last = (first, rest[0]) if weight(first) < 40 else [min(items, key=weight)] * 2  # of what is large, the least
        found += [{"a": [*[most] * (n - 1), last]} for n in self.consts.get("lengths", []) if n <= 60]
        found += [{"a": items[i:i + 3]} for i in range(1, len(items), 3)][:16]  # each of the others, in company
        return unique(found)

    def row(self, slots: list, env: dict, depth: int, inside: tuple) -> list | None:
        known = []
        for of, _optional, rest in slots:
            values = self.of(of[1] if rest and of[0] == "list" else of, env, depth + 2, inside)
            if values is None or (rest and of[0] != "list"):
                return None
            if not values:
                return []
            known.append(values)
        return unique([{"a": [s[0] for s in known]}, {"a": [s[-1] for s in known]},
                       *([{"a": [s[0] for s, (_, optional, rest) in zip(known, slots) if not (optional or rest)]}]
                         if any(optional or rest for _, optional, rest in slots) else [])])

    def both(self, parts: list, env: dict, depth: int, inside: tuple, name: str) -> list | None:
        """Several types at once: their members together, for each choice where one is a union; a text with a mark on it
        (string & { __brand: 'Id' }) is the text."""
        shapes = [self.shape(part, env, inside) for part in parts]
        for i, (node, scope, under) in enumerate(shapes):
            if node[0] == "literal" or (node[0] == "name" and node[1] in ("string", "number", "bigint", "boolean")):
                return self.of(node, scope, depth, under, name)
            if node[0] == "union":
                rest: list[tuple] = [("name", f"&{n}", []) for n in range(len(shapes))]
                inner = {**env, **{f"&{n}": (of, scope_) for n, (of, scope_, _) in enumerate(shapes)}}
                return self.either([self.both([*rest[:i], ("name", "&this", []), *rest[i + 1:]], {**inner, "&this": (part, scope)},
                                              depth + 1, inside, name) for part in node[1]])
        members = self.members(("both", parts), env, inside)
        return None if members is None else self.object(members, depth)

    def member(self, node: tuple, env: dict, depth: int, inside: tuple, name: str) -> list | None:
        """Item['price'], Item[keyof Item], or (typeof SIZES)[number]."""
        of_, scope, under = self.shape(node[1], env, inside)
        at, at_scope, at_under = self.shape(node[2], env, inside)
        if of_[0] in ("list", "row") and at == ("name", "number", []):
            return self.of(of_[1], scope, depth, under, name) if of_[0] == "list" else self.either(
                [self.of(part, scope, depth, under, name) for part, _, _ in of_[1]])
        if of_[0] == "union":  # what any of them has there
            inner = {**scope, "&at": (at, at_scope)}
            return self.either([self.member(("member", part, ("name", "&at", [])), inner, depth, under, name) for part in of_[1]])
        keys, members = self.keys(at, at_scope, at_under), self.members(of_, scope, under)
        if not keys or members is None or any(key not in members for key in keys):
            return None
        return self.either([self.of(members[key][0], members[key][1], depth, members[key][2], name) for key in keys])

    def object(self, members: dict, depth: int) -> list | None:
        """Objects with these members: all of them; those that must be there, and the least of each; each member's other values, one at
        a time, and some at once."""
        known = []
        for name, (of, env, inside, optional) in members.items():
            values = self.of(of, env, depth + 1, inside, name)
            if values is None:
                return None
            if values:
                known.append((name, optional, values))
            elif not optional:
                return []  # a member that must be there, and never can
        typical = [[n, v[0]] for n, _, v in known]
        out = [{"o": typical}, {"o": [[n, v[0]] for n, optional, v in known if not optional]},
               {"o": [[n, min(v, key=weight)] for n, optional, v in known if not optional]}]  # the least: each list empty
        tried = max(2, 48 // max(len(known), 1)) if depth == 0 else 2  # of each member's other values
        for i, (name, optional, values) in enumerate(known):
            out += [{"o": [*typical[:i], [name, value], *typical[i + 1:]]} for value in values[1:1 + tried]]
            if optional and len(known) > 1:
                out.append({"o": typical[:i] + typical[i + 1:]})
        if depth == 0 and len(known) > 1:
            chance = random.Random(len(known))  # the same objects each time
            out += [{"o": [[n, chance.choice(v)] for n, optional, v in known if not optional or chance.random() < 0.8]} for _ in range(12)]
        return unique(out)

    def of_name(self, node: tuple, env: dict, depth: int, inside: tuple, name: str) -> list | None:
        _, called, given = node
        numbers, strings = self.consts.get("numbers", []), self.consts.get("strings", [])
        compared = self.consts.get("named", {}).get(name, [])  # with what goes by this name, in the function's code
        if called == "string":
            likely = [value for pattern, value in _BY_NAME if pattern.search(name)][:1]
            first = strings if depth == 0 and not inside else STRINGS[:1]  # the constants of the code are an argument's before a member's
            long = ["x" * n for n in self.consts.get("lengths", [])]
            return unique([{"v": s} for s in
                           [*(s for s in compared if isinstance(s, str)), *likely, *first, *strings, *STRINGS[:2], *long, *STRINGS]])
        if called == "number":
            return unique([{"v": n} for n in [NUMBERS[0], *(n for n in compared if not isinstance(n, str)), *numbers, *NUMBERS]])
        plain: dict[str, list] = {
            "boolean": [{"v": True}, {"v": False}], "bigint": [{"bi": n} for n in ("1", "0", "-1", "9007199254740993")],
            "null": [{"v": None}], "undefined": [{"u": 1}], "void": [{"u": 1}], "never": [], "Date": [{"d": d} for d in DATES],
            "unknown": ANYTHING,
        }
        if called in plain:
            return plain[called]
        theirs = self.library(called, env)
        if theirs is not None:
            return self.of_library(theirs, node, env, depth, inside, name)
        found = self.named(node, env, inside)
        if found is None:
            return None
        of_, scope, under = found
        if called in env:
            return self.of(of_, scope, depth, under, name)
        key = (under[-1], name, self.guessing)
        if not given and key in self.kept:
            return self.kept[key]
        if under.count(under[-1]) > 2 or len(under) > self.NAMES:
            return []  # a type that holds itself, or others that go on and on: this far is enough
        values = self.of(of_, scope, 0, under, name)
        if values and not given:
            self.kept[key] = values
        return values

    def of_library(self, called: str, node: tuple, env: dict, depth: int, inside: tuple, name: str) -> list | None:
        """Values of the types that TypeScript, Node and React have themselves, by the name they have there."""
        given = node[2]

        def of(i: int) -> list | None:
            return self.of(given[i], env, depth + 2, inside, _singular(name)) if i < len(given) else None

        if called in ("Array", "ReadonlyArray", "Iterable") and given:
            return self.listed(of(0))
        if called in ("Set", "ReadonlySet") and given:
            items = of(0)
            return None if items is None else unique([{"s": items[:1]}, {"s": []}, {"s": unique(items[:3])}])
        if called in ("Map", "ReadonlyMap") and len(given) == 2:
            keys, items = of(0), of(1)
            if keys is None or items is None:
                return None
            pairs = [[key, item] for key, item in zip(keys, items)]
            return unique([{"m": pairs[:1]}, {"m": []}, {"m": pairs[:2]}])
        if called in ("Promise", "PromiseLike") and given:
            items = self.of(given[0], env, depth, inside, name)
            return None if not items else [{"p": item} for item in items[:3]]
        if called == "Record" and len(given) == 2 and self.keys(given[0], env, inside) is None:
            whole = self.shape(given[0], env, inside)[0]
            return _by_any_name(of(1)) if whole in (TEXT, ("name", "number", []), ("name", "PropertyKey", [])) else None
        if called in ("NonNullable", "Exclude", "Extract") and given:
            values, other = self.of(given[0], env, depth, inside, name), of(1)
            if values is None or (called != "NonNullable" and other is None):
                return None
            return [v for v in values if ((v in (other or _NOTHING)) == (called == "Extract"))]
        if called in ("Readonly", "Awaited") and given:
            return self.of(given[0], env, depth, inside, name)
        if called in ("ReactNode", "ReactChild", "ReactText"):
            return [{"v": "hello"}, {"v": None}]
        if called in ("Ref", "LegacyRef", "ForwardedRef"):
            return [{"v": None}]
        if _HANDLER.fullmatch(called):
            return [{"f": {"u": 1}}]
        if called in _COMPONENT or called in ("ComponentType", "ElementType", "LucideIcon", "IconType"):
            return [{"f": {"v": None}}]  # a component that draws nothing
        if called == "ClassValue":  # clsx's: a class's name, or several of them, or none
            return [{"v": "a"}, {"v": None}, {"o": [["b", {"v": True}], ["c", {"v": False}]]}, {"a": [{"v": "a"}, {"v": "b"}]}]
        if called == "object":
            return [{"o": [["a", {"v": 1}]]}, {"o": []}]
        if called in MADE and not given:
            return [{"new": [called, args]} for args in MADE[called]]
        members = self.members(node, env, inside)
        return None if members is None else self.object(members, depth)


def weight(value: dict) -> int:
    """How many parts a value has: a long text is as light as a short one."""
    (kind, held), = value.items()
    if kind in ("a", "s"):
        return 1 + sum(map(weight, held))
    if kind in ("o", "m"):
        return 1 + sum(1 + weight(item) for _, item in held)
    return 1 + weight(held) if kind in ("f", "p") else 1


def changed(value: dict, ways: list) -> dict:
    """A value with each of these changes made in it (Types.simpler)."""
    whole = [what for at, what in ways if not at]
    (kind, held), = value.items()
    if whole or kind not in ("a", "o"):
        return min([what for what in whole if what] or [value], key=weight)
    out: list = []
    for i, item in enumerate(held):
        step, inner = (item[0], item[1]) if kind == "o" else (i, item)
        here = [(at[1:], what) for at, what in ways if at[0] == step]
        if ((), None) in here:
            continue
        made = changed(inner, here) if here else inner
        out.append([step, made] if kind == "o" else made)
    return {kind: out}


def tables(found) -> list[dict]:
    """What the harness says your files declare, each entry in a shape that Types reads: your code ran in the process that wrote it."""
    if not isinstance(found, list):
        return []

    def fits(entry) -> bool:
        return isinstance(entry, dict) and (
            (isinstance(entry.get("text"), str) and isinstance(entry.get("params"), str))
            or (isinstance(entry.get("name"), str) and (isinstance(entry.get("from"), str) or (
                isinstance(entry.get("at"), int) and 0 <= entry["at"] < len(found)))))

    return [{str(name): entry for name, entry in table.items() if fits(entry)} if isinstance(table, dict) else {} for table in found]


def _by_any_name(items: list | None) -> list | None:
    if not items:
        return None if items is None else [{"o": []}]
    return unique([{"o": [["a", items[0]]]}, {"o": []}, {"o": [["a", items[0]], ["b", items[-1]]]}])


def _singular(name: str) -> str:
    """What one of these is called: a date, for dates."""
    return name[:-1] if name.endswith("s") else name


def _widened(node: tuple) -> tuple:
    """The type TypeScript gives a value that isn't a constant to the last: a text, for 'a'."""
    if node[0] == "literal":
        value = node[1].get("v")
        return ("name", "boolean" if isinstance(value, bool) else "string" if isinstance(value, str) else "number", []) if value is not None else node
    if node[0] == "object":
        return ("object", [(name, _widened(of), optional) for name, of, optional in node[1]], node[2])
    if node[0] == "row":
        kinds = unique([_widened(of) for of, _, _ in node[1]])
        return ("list", kinds[0] if len(kinds) == 1 else ("union", kinds)) if kinds else ("list", UNKNOWN)
    return node
