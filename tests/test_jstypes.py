"""What a TypeScript type allows, for the types your files name: interfaces, aliases, enums, and those of the packages you use.

Found on 24 December 2026, on four real projects: a function that takes an interface, an alias or an imported type was called with
numbers and strings, so nearly every call threw the same error in both versions, and the function counted as checked. Only types
written out in place were read: of the 127 functions of one project that take anything, llmproof knew what 44 take.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from llmproof import jsengine, jstypes, report
from llmproof.engine import Options, check

NODE, WHY = jsengine.find_node(None)
needs_node = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")


def _js(text: str, tables: list | None = None, name: str = "", guess: bool = False, **more) -> list | None:
    """A type's values, written as JavaScript."""
    types = jstypes.Types(tables, more.pop("consts", None), more.pop("generics", ""))
    found = (types.guesses if guess else types.values)(text, name, **more)
    return None if found is None else [jsengine.js_value(value) for value in found]


def _table(**types) -> dict:
    """What the harness says a file declares: {name: its text}, or (its text, its parameters)."""
    return {name: {"text": of if isinstance(of, str) else of[0], "params": "" if isinstance(of, str) else of[1]}
            for name, of in types.items()}


SHOP = [
    {**_table(Money="{ amount: number; currency: Currency }", Currency="'USD' | 'EUR'",
              Page=("{ items: T[]; next?: Cursor }", "T, Cursor = string"), Named="{ name: string }", Priced="Named & { price: Money }",
              Shape="{ kind: 'round'; radius: number } | { kind: 'square'; side: number }", Tree="{ value: number; branches: Tree[] }",
              Endless="{ next: Endless }", Later="() => Promise<Money>", Ids="Record<string, Money>", Flags="{ [K in Currency]: boolean }",
              Stock="{ readonly sku: string, count?: number | null; tags: readonly string[] }", Lost="{ id: number; from: Elsewhere }",
              Handler="(event: Named, more?: number) => void", Maybe=("T | null", "T extends object")),
     "Color": {"text": "'red' | 'blue'", "params": ""}, "Color.Red": {"text": "'red'", "params": ""},
     "typeof SIZES": {"text": "['s', 'm']", "params": "", "const": True}, "typeof RATES": {"text": "{ usd: 1, eur: 2 }", "params": ""},
     "Item": {"at": 1, "name": "Product"}, "Icon": {"from": "some-icons", "name": "Icon"}, "Node": {"from": "react", "name": "ReactNode"}},
    _table(Product="{ id: string; owner: Owner }", Owner="{ email: string }"),
]
MONEY = '{"amount": 1, "currency": "USD"}'


@pytest.mark.parametrize("text, first", [
    ("Money", MONEY), ("Money[]", f"[{MONEY}]"), ("Money | null", MONEY), ("Priced", f'{{"name": "hello", "price": {MONEY}}}'),
    ("Page<Money>", f'{{"items": [{MONEY}], "next": "hello"}}'), ("Page<Currency, number>", '{"items": ["USD"], "next": 1}'),
    ("Item", '{"id": "hello", "owner": {"email": "ann@example.com"}}'),  # of another file, with that file's own names
    ("Shape", '{"kind": "round", "radius": 1}'), ("Color", '"red"'), ("Color.Red", '"red"'), ("(typeof SIZES)[number]", '"s"'),
    ("keyof typeof RATES", '"usd"'), ("typeof RATES", '{"usd": 1, "eur": 1}'), ("Money['currency']", '"USD"'),
    ("Pick<Money, 'amount'>", '{"amount": 1}'), ("Omit<Money, 'amount'>", '{"currency": "USD"}'), ("Partial<Money>", MONEY),
    ("Record<Currency, number>", '{"USD": 1, "EUR": 1}'), ("Flags", '{"USD": true, "EUR": true}'), ("Ids", f'{{"a": {MONEY}}}'),
    ("Exclude<Currency, 'USD'>", '"EUR"'), ("Later", f"() => Promise.resolve({MONEY})"), ("Handler", "() => undefined"),
    ("Promise<Named>", 'Promise.resolve({"name": "hello"})'), ("Map<string, Money>", f'new Map([["hello", {MONEY}]])'),
    ("Maybe<Named>", '{"name": "hello"}'), ("Node", '"hello"'), ("URL", 'new URL("https://example.com/a?b=1#c")'),
    ("Stock", '{"sku": "hello", "count": 1, "tags": ["hello"]}'), ("{ a: 1 } & { b?: 'x' }", '{"a": 1, "b": "x"}'),
    ("Named & { tag: Currency } | undefined", '{"name": "hello", "tag": "USD"}'), ("string & { __brand: 'Id' }", '"hello"'),
    ("[Money, ...string[]]", f'[{MONEY}, "hello"]'), ("Required<Pick<Stock, 'count'>>", '{"count": 1}'),
    ("Tree", '{"value": 1, "branches": [{"value": 1, "branches": []}]}'),
])
def test_the_typical_value_of_a_type_your_files_name(text, first):
    assert _js(text, SHOP)[0] == first


def test_a_text_is_a_word_before_it_is_empty_or_long():
    # The long texts came first of all where the code held none of its own: a call read big("xxxxxxxxxxxxxxxxxxxxxx", ...).
    for consts in ({"lengths": [59, 60, 61, 40]}, {"lengths": [40], "strings": ["paid"]}):
        texts = [json.loads(text) for text in _js("string", consts=consts)]
        assert texts[:2] == (["paid", "hello"] if "strings" in consts else ["hello", ""])
        assert {"x" * n for n in consts["lengths"]} < set(texts) and _js("{ a: string }", consts=consts)[0] == '{"a": "hello"}'


@pytest.mark.parametrize("text", ["string", "number", "Currency | null", "number[]", "Money"])
def test_each_value_an_item_may_have_is_in_a_list_too(text):
    # Only the first, the second and the last were: a new function that trips over an empty text in a list was held, because the
    # function's own strings and lengths came before the empty one.
    consts = {"strings": ["one", "two", "three"], "numbers": [7, 8], "lengths": [12, 40]}
    items, lists = _js(text, SHOP, consts=consts), _js(f"({text})[]", SHOP, consts=consts)
    assert len(items) > 1 and [item for item in items if not any(item in found for found in lists)] == []


@pytest.mark.parametrize("text, held", [
    ("Money", {'{"amount": 0, "currency": "USD"}', '{"amount": 1, "currency": "EUR"}'}),
    ("Page<Money>", {'{"items": []}', f'{{"items": [{MONEY}]}}'}),  # what may be left out is, once
    ("Shape", {'{"kind": "square", "side": 1}', '{"kind": "round", "radius": 0}'}),
    ("Money | null", {"null"}), ("Money[]", {"[]"}), ("Partial<Money>", {"{}", '{"amount": 1}', '{"currency": "USD"}'}),
    ("Stock", {'{"sku": "hello", "tags": []}', '{"sku": "hello", "count": null, "tags": ["hello"]}'}),
    ("(typeof SIZES)[number]", {'"m"'}), ("Tree", {'{"value": 1, "branches": []}'}),
])
def test_the_other_values_a_type_allows_are_tried_too(text, held):
    assert held <= set(_js(text, SHOP))


@pytest.mark.parametrize("text", ["Lost", "Lost[]", "{ a: Lost }", "Icon", "Elsewhere", "Elsewhere<Money>", "Money['gone']", "T extends string ? 1 : 2",
                                  "`a-${string}`", "{ (a: number): string }", "{ new (): Money }", "any", "Money &", "", "Endless", "never"])
def test_a_type_with_a_part_nothing_declares_has_no_values(text):
    # A crash on a guess is no proof: the function is compared with its old version all the same (guesses), and never blamed.
    assert _js(text, SHOP) is None


def test_only_the_part_that_is_not_known_is_guessed():
    assert _js("Lost", SHOP, guess=True)[0] == '{"id": 1, "from": {}}'
    assert _js("{ a: Lost; b: Money[] }", SHOP, guess=True)[0] == f'{{"a": {{"id": 1, "from": {{}}}}, "b": [{MONEY}]}}'
    assert _js("Money &", SHOP, guess=True) is None  # nothing to go by at all


def test_unknown_allows_anything_and_any_is_no_type():
    # A function that takes unknown says it copes with whatever comes. any says that nobody looked.
    assert {'"hello"', "1", "null", "{}", "[]", "undefined", '{"a": 1}'} <= set(_js("unknown"))
    assert _js("{ data: unknown }")[0] == '{"data": "hello"}' and _js("any") is None


def test_the_functions_own_type_parameters_stand_for_what_they_extend():
    assert _js("T", SHOP, generics="T extends Money")[0] == MONEY
    assert _js("T[]", SHOP, generics="const T extends { id: number } = { id: 1 }, K extends keyof T")[0] == '[{"id": 1}]'
    assert _js("K", SHOP, generics="T extends Money, K extends keyof T") == ['"amount"', '"currency"']
    assert _js("T", generics="T")[0] == "1"  # any type at all: a number is one


def test_a_type_written_for_a_whole_function_gives_each_argument_its_own():
    pricer = SHOP + [_table()]
    pricer[0] = {**SHOP[0], **_table(Pricer="(cart: Page<Money>, rate?: number, ...codes: string[]) => number")}
    assert _js("Pricer", pricer, place=0)[0].startswith('{"items": [')
    assert _js("Pricer", pricer, place=1)[0] == "1" and "undefined" in _js("Pricer", pricer, place=1)
    assert _js("Pricer", pricer, place=2)[0] == _js("Pricer", pricer, place=3)[0] == '"hello"'
    assert _js("(a: number) => void", place=1) is None  # it takes no second one
    assert _js("FC<Money>", [{**SHOP[0], "FC": {"from": "react", "name": "FC"}}], place=0)[0] == MONEY
    assert _js("Money", SHOP, place=0) is None  # no function's type


def test_a_rest_parameters_type_is_that_of_a_list_and_each_argument_is_an_item_of_it():
    assert _js("Money[]", SHOP, each=True)[0] == MONEY and _js("Array<Currency>", SHOP, each=True) == ['"USD"', '"EUR"']
    assert _js("Money", SHOP, each=True) is None


def test_a_strings_name_says_what_it_is_likely_to_hold():
    values = json.loads(_js("{ email: string; createdAt: string; imageUrl: string; slug: string; title: string; end: string }")[0])
    assert values == {"email": "ann@example.com", "createdAt": "2024-01-15T10:30:00.000Z", "imageUrl": "https://example.com/a.png",
                      "slug": "a-name", "title": "hello", "end": "2024-01-15T10:30:00.000Z"}


def test_what_the_code_compares_a_member_with_comes_first_for_that_member():
    code = ["export function due(o: Order, plan: string): number {", "  if (o.status === 'paid' || o.count > 12) return 0;",
            "  switch (o.kind) { case 'gift': return 1; case \"loan\": return 2; }", "  if (typeof o.note === 'string') return 3;",
            "  return 'pro' === plan ? 4 : 5;", "}"]
    consts = jsengine._code_constants(code, 1, 6)
    assert consts["named"] == {"status": ["paid"], "count": [11, 12, 13], "kind": ["gift", "loan"], "plan": ["pro"], "typeof": ["string"]}
    values = _js("{ status: string; kind: string; count: number; note: string }", consts=consts)
    assert json.loads(values[0]) == {"status": "paid", "kind": "gift", "count": 1, "note": "hello"}
    assert {json.loads(value).get("count") for value in values} >= {11, 12, 13} and '"loan"' in "".join(values)
    assert _js("string", name="plan", consts=consts)[0] == '"pro"'


def test_types_that_name_one_another_without_end_are_given_up_on_soon():
    # A database's types all lead to one another: each has twenty members, and each member the same again.
    each = {f"T{i}": "{ " + "; ".join(f"m{j}: T{(i + j) % 30}[]" for j in range(20)) + " }" for i in range(30)}
    types = jstypes.Types([_table(**each)])
    values = types.values("T0")
    assert types.budget > -5 and (values is None or len(json.dumps(values)) < 5_000_000)


# ------------------------------------------------------------------ what TypeScript itself says of them

@needs_node
def test_typescript_accepts_every_value_llmproof_calls_valid(make_repo, js_packages):
    # "Every argument matches the function's declared types" is what a crash on a new function rests on: the compiler is the judge.
    source = """interface Named { name: string; alias?: string | null }
export interface Money { amount: number; currency: 'USD' | 'EUR' }
export interface Line extends Named { readonly price: Money; tags: readonly string[]; size: (typeof SIZES)[number]; more?: Line[] }
export type Page<T, Cursor = string> = { items: T[]; next?: Cursor; total: bigint };
export enum Color { Red = 'red', Blue = 'blue' }
export const SIZES = ['s', 'm'] as const;
export const RATES = { usd: 1, eur: 1.1 };
export type Event = { type: 'add'; line: Line } | { type: 'drop'; at: number; why?: string } | { type: 'clear' };
export type Patch = Partial<Omit<Line, 'price'>> & Pick<Money, 'currency'>;
export type Table = { [K in Money['currency']]?: number };
export type Store = { get(key: string): Promise<Money | null>; set: (key: string, value: Money) => void; seen: Map<string, Set<number>> };
"""
    kinds = ["Line", "Page<Line>", "Page<Money, number>", "Event", "Event[]", "Patch", "Table", "Store", "keyof typeof RATES", "typeof RATES",
             "Record<string, Line>", "Record<Money['currency'], Line | undefined>", "[Money, string?, ...number[]]", "NonNullable<Line['alias']>",
             "Required<Pick<Line, 'alias' | 'more'>>", "Exclude<Event['type'], 'add'>", "Readonly<Page<Date>>", "Array<Line['price']>",
             "() => Line", "Promise<Page<string>>", "URL | RegExp | Error", "{ data: unknown; at: Date; list: [number, string][] }"]
    calls = "\n".join(f"export function f{i}(given: {kind}): void {{ void given; }}" for i, kind in enumerate(kinds))
    repo = make_repo({"src/types.ts": source + calls, ".gitignore": "node_modules/\n", "package.json": '{"type": "module"}',
                      "tsconfig.json": json.dumps({"compilerOptions": {"strict": True, "noEmit": True, "target": "es2022", "module": "nodenext",
                                                                       "lib": ["es2022", "dom"], "types": []}, "include": ["src"]})})
    js_packages(repo, "typescript")
    tables = _found(repo, "src/types.ts")
    lines = [f"import {{ {', '.join(f'f{i}' for i in range(len(kinds)))} }} from './types.js';"]
    for i, kind in enumerate(kinds):
        values = _js(kind, tables)
        assert values, kind
        lines += [f"f{i}({value});" for value in values]
    (repo / "src/calls.ts").write_text("\n".join(lines), encoding="utf-8")
    run = subprocess.run([NODE, str(repo / "node_modules/typescript/lib/tsc.js"), "-p", "."], cwd=repo, capture_output=True, text=True,
                         encoding="utf-8", timeout=110)
    refused = [lines[int(line.split("(")[1].split(",")[0]) - 1] + "  " + line for line in run.stdout.splitlines() if line.startswith("src/calls")]
    assert len(lines) > 300 and run.returncode == 0, "\n".join(refused[:5]) or run.stdout[:2000]


# ------------------------------------------------------------------ where a type is declared

def _found(repo, rel: str) -> list[dict]:
    """What the harness finds of the types that a file's functions name."""
    ws = jsengine.sandbox.Workspace(project=repo)
    try:
        run = jsengine._JsRun(repo, SimpleNamespace(sha="HEAD"), [], None, Options(path=str(repo), python=sys.executable), ws, print,
                               SimpleNamespace(notes=[]), NODE)
        callables, tables, error = run.discover(rel)
        assert callables, error
        return tables
    finally:
        ws.cleanup()


def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=60, mutants=False, max_findings=40, **extra))


PROJECT = {
    "package.json": '{"name": "shop", "type": "module"}', ".gitignore": "node_modules/\n.llmproof/\n",
    "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}',
    "src/types/index.ts": "export type * from './money.ts';\nexport type { Row as OrderRow } from './order';\nexport { type Buyer } from './buyer';\n",
    "src/types/money.ts": "export interface Money { amounts: number[] }\nexport enum Color { Red = 'red', Blue = 'blue' }\n"
                          "export const SIZES = ['s', 'm'] as const;\nexport const FEES = { card: [1], cash: [2] };\n",
    "src/types/order.ts": "import type { Money } from '.';\ninterface Base { sums: Money[] }\nexport interface Row extends Base { id: number }\n",
    "src/types/buyer.d.ts": "export type Buyer = { orders: { id: string }[] };\n",
    "src/types/shapes.ts": "export type Box<T, Extra = { depth: number }> = { held: T[]; extra?: Extra };\n",
    "src/types/theme.ts": "export default interface Theme { fonts: string[] }\n",
    "node_modules/kit/package.json": '{"name": "kit", "version": "1.0.0", "main": "main.js", "types": "types/index.d.ts"}',
    "node_modules/kit/main.js": "exports.kit = 1;\n",
    "node_modules/kit/types/index.d.ts": "import { Part } from './part';\nexport interface Kit { parts: Part[]; made?: Date }\nexport { Part };\n",
    "node_modules/kit/types/part.d.ts": "export declare type Part = { code: string };\n",
    "node_modules/old/package.json": '{"name": "old", "main": "main.js"}', "node_modules/old/main.js": "exports.old = 1;\n",
    "node_modules/@types/old/package.json": '{"name": "@types/old", "types": "index.d.ts"}',
    "node_modules/@types/old/index.d.ts": "export interface Old { rows: number[] }\n",
}
ROUTES = """import type { Money, OrderRow, Buyer } from '@/types';
import * as shapes from './types/shapes.ts';
import type Theme from './types/theme.ts';
import type { Kit } from 'kit';
import type { Old } from 'old';
import { Color, SIZES, FEES } from './types/money.ts';

type Local = { names: Buyer['orders'] };
type Reader<In> = (given: In, more?: number) => string;
const first = (list: { toString(): string }[]) => list[0].toString();

export const alias = (m: Money): string => first(m.amounts);
export const renamed = (row: OrderRow): string => first(row.sums);
export const declared = (buyer: Buyer): string => first(buyer.orders);
export const star = (box: shapes.Box<Money>): string => first(box.held);
export const byDefault = (theme: Theme): string => first(theme.fonts);
export const packaged = (kit: Kit): string => first(kit.parts);
export const typesOf = (old: Old): string => first(old.rows);
export const local = (x: Local): string => first(x.names);
export const member = (color: Color): string => first(({ red: [1] } as Record<string, number[]>)[color]);
export const each = (size: (typeof SIZES)[number]): string => first(({ s: [1] } as Record<string, number[]>)[size]);
export const key = (fee: keyof typeof FEES): string => first(({ card: [1] } as Record<string, number[]>)[fee]);
export const whole: Reader<Local> = (x) => first(x.names);
export function generic<T extends Money>(m: T): string { return first(m.amounts); }
export class Desk {
  constructor(readonly buyer: Buyer) {}
  first(): string { return first(this.buyer.orders); }
}
"""


@needs_node
def test_a_type_is_found_wherever_your_files_or_your_packages_declare_it(make_repo):
    result = _check(make_repo(PROJECT, {"src/routes.ts": ROUTES}))
    calls = {f.function.split(":")[1]: f.call for f in result.findings if f.kind == "crash" and f.checked}
    assert calls == {
        "alias": 'alias({"amounts": []})', "renamed": 'renamed({"sums": [], "id": 1})', "declared": 'declared({"orders": []})',
        "star": 'star({"held": []})', "byDefault": 'byDefault({"fonts": []})', "packaged": 'packaged({"parts": []})',
        "typesOf": 'typesOf({"rows": []})', "local": 'local({"names": []})', "member": 'member("blue")', "each": 'each("m")',
        "key": 'key("cash")', "whole": 'whole({"names": []})', "generic": 'generic({"amounts": []})',
        "Desk#first": 'new Desk({"orders": []}).first()'}, report.summary(result)


@needs_node
def test_two_files_that_each_declare_a_type_by_one_name_keep_their_own(make_repo):
    result = _check(make_repo(PROJECT, {
        "src/usd.ts": "export type Price = { cents: number[] };\nexport type Usd = { price: Price };\n",
        "src/eur.ts": "import type { Usd } from './usd.ts';\ntype Price = { euros: number };\n"
                      "export const sum = (p: Price, u: Usd): number => p.euros.toFixed(2).length + u.price.cents[0].valueOf();\n"}))
    assert [f.call for f in result.findings] == ['sum({"euros": 1}, {"price": {"cents": []}})'], report.summary(result)


# ------------------------------------------------------------------ whole checks

CART = """import type { Cart } from './types';

export function total(cart: Cart): number {
  const sum = cart.lines.reduce((t, line) => t + line.product.price.amounts[0] * line.quantity, 0);
  return cart.coupon ? sum * (1 - cart.coupon.percent / 100) : sum;
}
"""
CARTS = """import type { Money } from './money.ts';
export interface Product { id: string; title: string; price: Money; images: { url: string; alt?: string }[]; related?: Product[] }
export interface Line { product: Product; quantity: number; note?: string }
export interface Cart { id: string; lines: Line[]; coupon?: { code: string; percent: number }; email?: string; createdAt: Date }
"""


@needs_node
def test_a_change_is_proven_on_the_least_object_that_shows_it(make_repo):
    # The whole cart is 40 lines of a proof: what makes no difference goes, as long as the types let it.
    files = {**PROJECT, "src/types.ts": CARTS.replace("./money.ts", "./types/money.ts"), "src/total.ts": CART}
    repo = make_repo(files, {"src/total.ts": CART.replace("percent / 100", "percent")})
    result = _check(repo)
    finding = result.findings[0]
    product = '{"id": "hello", "title": "hello", "price": {"amounts": [1]}, "images": []}'
    assert finding.kind == "changed" and finding.checked and finding.call == (
        f'total({{"id": "hello", "lines": [{{"product": {product}, "quantity": 1}}], '
        '"coupon": {"code": "hello", "percent": 1}, "createdAt": new Date("2024-01-15T10:30:00.000Z")})'), report.summary(result)
    assert (finding.expected, finding.actual) == ("returned 0.99", "returned 0")
    node, *args = finding.command.split()
    env = {name: value for name, value in os.environ.items() if not name.startswith(("LLMPROOF_", "NODE_"))}
    run = subprocess.run([NODE, *args], cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 1 and "0.99" in run.stdout, run.stdout + run.stderr


@needs_node
def test_a_function_whose_type_llmproof_cant_read_is_compared_and_never_blamed(make_repo):
    # Widget comes from a package that isn't there. What the old version did with a guess at it is behaviour; that a new function
    # trips over the guess says nothing.
    source = ("import type { Widget } from 'gone';\n\nexport function label(w: { name: string; of: Widget }): string {\n"
              "  return w.name + '!';\n}\n")
    changed = source.replace("'!'", "'?'") + "\nexport function part(w: { of: Widget }): number {\n  return w.of.parts[0].length;\n}\n"
    result = _check(make_repo({**PROJECT, "src/label.ts": source}, {"src/label.ts": changed}))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "src/label.ts:label")], report.summary(result)
    assert result.stats.functions == 1 and any(note.startswith("skipped src/label.ts:part: each input") for note in result.notes)


@needs_node
def test_types_that_cannot_be_read_and_odd_names_cost_no_function_its_check(make_repo):
    # A package whose package.json is broken, or isn't there, and a method whose name is a sign: each stopped the reader of types, and
    # with it the check of the whole file.
    source = ("import type { Odd } from 'odd';\nimport type { Bare } from 'bare';\n\nexport function next(n: number, o?: Odd, b?: Bare): number {\n"
              "  return n + 1;\n}\n\nexport class Sum {\n  static '*'(a: number): number;\n  static '*'(a: number, b?: number): number { return a + (b ?? 0); }\n"
              "  static '(?'(a: number): number { return a * 2; }\n}\n\nexport class Hooks {\n"
              "  'user.created'(id: number): string { return 'user ' + id; }\n}\n")
    repo = make_repo({**PROJECT, "src/sum.ts": source}, {"src/sum.ts": source.replace("n + 1", "n + 2").replace("(b ?? 0)", "(b ?? 1)")
                                                         .replace("'user ' +", "'User ' +")})
    for name, text in (("odd/package.json", "{"), ("odd/index.js", "exports.x = 1;\n"), ("bare/index.js", "exports.x = 1;\n")):
        path = repo / "node_modules" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = _check(repo)
    found = {f.function: f.call for f in result.findings if f.kind == "changed" and f.checked}
    assert found == {"src/sum.ts:next": "next(1)", "src/sum.ts:Sum.*": 'Sum["*"](1)', "src/sum.ts:Hooks#user.created":
                     'new Hooks()["user.created"](1)'}, (found, result.notes, result.stopped)


@needs_node
def test_a_call_with_only_what_must_be_given_and_one_with_none_or_many_of_the_rest_are_tried(make_repo):
    # A parameter that may be left out was, one at a time, and a rest parameter got one argument, always: each of these was held.
    source = ("export function price(n: number, unit?: string, mark?: string): string {\n"
              "  if (unit === undefined && mark === undefined) return 'about ' + n;\n  return n + (unit ?? '') + (mark ?? '');\n}\n\n"
              "export function path(...parts: string[]): string {\n  return '/' + parts.join('/');\n}\n\n"
              "export function where(...parts: string[]): string {\n  return parts.length === 0 ? 'root' : parts[0];\n}\n\n"
              "export function total(first: number, ...more: { n: number; note?: string }[]): number {\n"
              "  return more.reduce((sum, { n }) => sum + n, first);\n}\n")
    changed = source
    for old, new in (("'about '", "'around '"), ("join('/')", "join(':')"), ("'root'", "'home'"),
                     ("more.reduce((sum, { n }) => sum + n, first)", "first + (more.at(-1)?.n ?? 0)")):
        changed = changed.replace(old, new)
    result = _check(make_repo({**PROJECT, "src/a.ts": source}, {"src/a.ts": changed}))
    assert {f.function: f.call for f in result.findings if f.checked} == {
        "src/a.ts:price": "price(1)", "src/a.ts:path": 'path("/", ":")', "src/a.ts:where": "where()",
        "src/a.ts:total": 'total(1, {"n": 1}, {"n": 1})'}, report.summary(result)


@needs_node
def test_which_input_is_valid_is_told_call_by_call(make_repo):
    # Your own tests call a function wrongly on purpose, and "every argument matches the function's declared types" was said of that
    # call. A type that can't be read, of a parameter that may be left out, says nothing against a call that leaves it out.
    source = ("import type { Odd } from 'gone';\n\nexport function label(name: string): string {\n  return name.trim();\n}\n\n"
              "export function head(words: string[], odd?: Odd): string {\n  return words[0].trim() + (odd ? odd.mark.trim() : '');\n}\n")
    calls = ("import assert from 'node:assert';\nimport test from 'node:test';\nimport { label } from './name.ts';\n\n"
             "test('label wants a text', () => {\n  assert.throws(() => label(null));\n  assert.throws(() => label());\n});\n")
    result = _check(make_repo(PROJECT, {"src/name.ts": source, "src/name.test.js": calls}))
    assert [(f.kind, f.call) for f in result.findings] == [("crash", "head([])")], report.summary(result)


@needs_node
def test_a_function_a_promise_and_an_address_can_be_an_argument_of_a_proof(make_repo):
    source = ("import type { Money } from '@/types';\ntype Get = (id: string) => Promise<Money>;\n\n"
              "export async function read(get: Get, at: URL, ready: Promise<Money>): Promise<string> {\n"
              "  const [one, two] = [await get('a'), await ready];\n  return at.hostname + one.amounts.length + two.amounts.length;\n}\n")
    result = _check(make_repo({**PROJECT, "src/read.ts": source}, {"src/read.ts": source.replace("at.hostname", "at.host + '/'")}))
    finding = result.findings[0]
    assert finding.checked and finding.call.startswith("read(() => Promise.resolve({") and 'new URL("https://example.com' in finding.call
    assert (finding.expected, finding.actual) == ('returned "example.com11"', 'returned "example.com/11"'), report.summary(result)


@needs_node
def test_a_crash_the_change_fixes_is_shown_on_a_small_input_too(make_repo):
    old = CART.replace("cart.coupon ? sum * (1 - cart.coupon.percent / 100) : sum", "sum + cart.email!.length")
    files = {**PROJECT, "src/types.ts": CARTS.replace("./money.ts", "./types/money.ts"), "src/total.ts": old}
    result = _check(make_repo(files, {"src/total.ts": old.replace("cart.email!.length", "(cart.email ?? '').length")}))
    assert result.verdict == "held" and len(result.intended) == 1, report.summary(result)
    assert result.intended[0]["call"] == 'total({"id": "hello", "lines": [], "createdAt": new Date("2024-01-15T10:30:00.000Z")})'


@needs_node
def test_a_function_written_with_several_signatures_is_called_as_one_of_them_says(make_repo):
    # What its code takes, a: Tint | number and two that may be left out, is not what callers may send: no one may send a Tint and two
    # numbers. TypeScript refuses that call, and llmproof made it on a real project.
    tints = ("type Tint = { r: number; g: number };\n\n/** From its parts. */\nexport function hex(tint: Tint): string\n"
             "export function hex(r: number, g: number): string\nexport function hex(a: Tint | number, g?: number): string {\n"
             "  const { r } = typeof a === 'number' ? { r: a } : a;\n"
             "  if (typeof a !== 'number' && g !== undefined) return (null as any).both;\n  return `${r}`;\n}\n\n"
             "export class Pen {\n  draw(at: number): string;\n  draw(marks: string[]): string;\n"
             "  draw(what: any): string { return typeof what === 'number' ? 'one' : what[0].trim(); }\n}\n")
    result = _check(make_repo(PROJECT, {"src/tint.ts": tints}))
    assert [f.call for f in result.findings] == ["new Pen().draw([])"], report.summary(result)
    assert result.stats.functions == 2


PAGE = "export function page(items: string[]): string[] {\n  return items.slice(0, 20);\n}\n"
BULK = "export function due(items: { price: number }[]): number {\n  const sum = items.reduce((t, i) => t + i.price, 0);\n" \
       "  return items.length > 12 ? sum * 0.9 : sum;\n}\n"
CUT = "export function brief(title: string): string {\n  return title.length > 60 ? title.slice(0, 57) + '...' : title;\n}\n"


@needs_node
@pytest.mark.parametrize("source, was, now", [(PAGE, "20", "25"), (BULK, "> 12", ">= 12"), (CUT, "> 60", "> 61")], ids=["page", "bulk", "brief"])
def test_a_change_that_only_a_long_list_or_text_shows_is_proven(make_repo, source, was, now):
    # No list had more than three items, and no text more than 40 characters: each of these was held.
    result = _check(make_repo({**PROJECT, "src/a.ts": source}, {"src/a.ts": source.replace(was, now)}))
    assert result.verdict == "proven" and result.findings[0].checked, report.summary(result)
    lengths = {"20": 21, "> 12": 12, "> 60": 61}  # the shortest that shows it
    shown = json.loads(result.findings[0].call.split("(", 1)[1][:-1])
    assert len(shown) == lengths[was], result.findings[0].call


@needs_node
def test_a_function_that_reads_fixed_places_of_a_list_is_not_blamed_for_a_short_one(make_repo):
    # The points of a pose always come 33 at a time, whatever their type says. One that forgets the empty list is another matter.
    source = ("export type Point = { x: number; y: number };\nconst HIP = 23;\n\n"
              "export function height(points: Point[], scale: number): number {\n  return (points[HIP].y - points[11].y) * scale;\n}\n\n"
              "export function top(points: Point[]): number {\n  return points[0].y;\n}\n\n"
              "export function middle(shape: { points: Point[] }): number {\n  return shape.points[HIP].x;\n}\n")
    result = _check(make_repo(PROJECT, {"src/pose.ts": source}))
    assert [f.call for f in result.findings] == ["top([])"], report.summary(result)
    assert sum("so llmproof takes it that callers give it long ones" in note for note in result.notes) == 2, result.notes


# ------------------------------------------------------------------ making a value simpler

def test_each_way_to_make_a_value_simpler_leaves_one_the_type_allows():
    types = jstypes.Types(SHOP)
    value = {"o": [["items", {"a": [{"o": [["amount", {"v": 7}], ["currency", {"v": "EUR"}]]}, {"o": [["amount", {"v": 1}], ["currency", {"v": "USD"}]]}]}],
                   ["next", {"v": "x"}]]}
    ways = types.simpler("Page<Money>", value)
    assert [at for at, _ in ways] == [(), ("items",), ("items", 0), ("items", 1), ("next",)]
    assert jsengine.js_value(jstypes.changed(value, ways[2:3])) == '{"items": [{"amount": 1, "currency": "USD"}], "next": "x"}'
    assert jsengine.js_value(jstypes.changed(value, [ways[1], ways[4]])) == '{"items": []}'
    assert jstypes.changed(value, ways) == ways[0][1] == {"o": [["items", {"a": []}]]}
    assert not types.simpler("Page<Money>", ways[0][1])  # nothing is less
    assert not types.simpler("[number, string]", {"a": [{"v": 1}, {"v": "a"}]})  # and a pair keeps both
    assert [at for at, _ in types.simpler("Shape | Named", {"o": [["kind", {"v": "square"}], ["side", {"v": 1}]]})] == [()]


# ------------------------------------------------------------------ what your own code can say

@pytest.mark.parametrize("found", [None, 3, "x", {}, [3, None, "x"], [{"A": 3}], [{"A": {"text": 5, "params": ""}}], [{"A": {"text": "x"}}],
                                   [{"A": {"at": 9, "name": "B"}}], [{"A": {"at": -1, "name": "B"}}], [{"A": {"at": "0", "name": "B"}}],
                                   [{"A": {"from": 1, "name": "B"}}], [{"A": {"from": "react"}}]])
def test_what_the_harness_says_of_your_types_is_read_as_it_should_be_or_not_at_all(found):
    # The code under test ran in the process that wrote it.
    tables = jstypes.tables(found)
    assert all(table == {} for table in tables)
    assert jstypes.Types(tables or None).values("A") is None


def test_a_type_that_names_itself_or_nests_without_end_ends():
    loop = [{"A": {"at": 0, "name": "A"}, "B": {"text": "B", "params": ""}, "C": {"text": "C[]", "params": ""},
             "D": {"text": "D | D", "params": ""}, "E": {"text": "Partial<E>", "params": ""}, "F": {"text": "F['a']", "params": ""}}]
    assert [_js(name, loop) for name in "ABDEF"] == [None] * 5
    assert _js("C", loop) is not None  # a list of lists of lists, empty in the end
    assert _js("(" * 5000 + "string" + ")" * 5000) is None and _js("[" * 3000, loop) is None
