"""JavaScript projects as their own build reads them: the names their configuration gives files, what a build makes of a
stylesheet or a picture, and TypeScript and JSX that Node can't run as it is written.

The tests that need a real compiler find it in tests/js, once installed there (npm ci --ignore-scripts), or in the folder that
LLMPROOF_TEST_PACKAGES names."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from llmproof import jsengine, report
from llmproof.engine import Options, check

NODE, WHY = jsengine.find_node(None)
pytestmark = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")

RESOLVER = Path(jsengine.__file__).with_name("_jsresolve.mjs")
IGNORED = {".gitignore": "node_modules/\n.llmproof/\n", "package.json": '{"name": "shop", "type": "module"}\n'}
PROBE = """import path from 'node:path';
import { pathToFileURL } from 'node:url';
const loaded = await import(pathToFileURL(path.resolve(process.argv[2])).href);
const { answer } = loaded.default?.__esModule ? loaded.default : loaded;
console.log(JSON.stringify(typeof answer === 'function' ? await answer() : answer));
"""


def _write(folder: Path, files: dict) -> Path:
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(text.encode("utf-8"))
    return folder


def _answer(folder: Path, rel: str, kept: Path | None = None) -> object:
    """The value a file exports as ``answer``, loaded with llmproof's resolver alone; kept: your project's compiler reads it, and
    what it made is kept there."""
    probe = folder / "probe.mjs"
    probe.write_bytes(PROBE.encode())
    env = {name: value for name, value in os.environ.items() if not name.startswith(("LLMPROOF_", "NODE_"))}
    if kept is not None:
        kept.mkdir(exist_ok=True)
        env["LLMPROOF_COMPILE"] = str(kept)
    run = subprocess.run([NODE, "--disable-warning=ExperimentalWarning", "--import", RESOLVER.as_uri(), str(probe), rel], cwd=folder,
                         env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr[:3000]
    return json.loads(run.stdout)


def _check(repo: Path, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=30, mutants=False, **extra))


def _by_hand(repo: Path, finding) -> subprocess.CompletedProcess:
    """A finding's test, run as the finding says."""
    node, *args = finding.command.split()
    env = {name: value for name, value in os.environ.items() if not name.startswith(("LLMPROOF_", "NODE_"))}
    return subprocess.run([NODE, *args], cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)


# ------------------------------------------------------------------ the names a project gives its own files

PRICES = {"src/lib/prices.ts": "export const rate: number = 9;\n", "src/lib/index.ts": "export const rate: number = 5;\n"}


@pytest.mark.parametrize("files, specifier, answer", [
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}, "@/lib/prices", 9, id="paths"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}, "@/lib/prices.js", 9, id="paths-with-.js"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}, "@/lib", 5, id="paths-to-a-folder"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"baseUrl": "./src", "paths": {"~lib/*": ["lib/*"]}}}'}, "~lib/prices", 9,
                 id="paths-from-baseUrl"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"baseUrl": "src"}}'}, "lib/prices", 9, id="baseUrl-alone"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"prices": ["./src/lib/prices.ts"]}}}'}, "prices", 9, id="a-whole-name"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./gone/*", "./src/*"]}}}'}, "@/lib/prices", 9,
                 id="the-second-place"),
    pytest.param({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./gone/*"], "@/lib/*": ["./src/lib/*"]}}}'}, "@/lib/prices", 9,
                 id="the-closest-pattern"),
    pytest.param({"tsconfig.json": '\ufeff{\n  // where the app is\n  "compilerOptions": {\n    "paths": { "@/*": ["./src/*"], }, /* one */\n'
                                   '    "types": ["https://example.com/*"],\n  },\n}\n'}, "@/lib/prices", 9, id="comments-and-commas"),
    pytest.param({"tsconfig.json": '{"extends": "./config/base.json"}',
                  "config/base.json": '{"compilerOptions": {"paths": {"@/*": ["../src/*"]}}}'}, "@/lib/prices", 9, id="extends"),
    pytest.param({"tsconfig.json": '{"extends": ["@shop/tsconfig/app.json"]}',
                  "node_modules/@shop/tsconfig/package.json": '{"name": "@shop/tsconfig"}',
                  "node_modules/@shop/tsconfig/app.json": '{"compilerOptions": {"paths": {"@/*": ["../../../src/*"]}}}'},
                 "@/lib/prices", 9, id="extends-a-package"),
    pytest.param({"tsconfig.json": '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}',
                  "tsconfig.app.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}, "@/lib/prices", 9, id="references"),
    pytest.param({"tsconfig.json": '{"extends": "./tsconfig.json"}'}, "@/lib/prices", 9, id="one-that-extends-itself"),
    pytest.param({"jsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}, "@/lib/prices", 9, id="jsconfig"),
    pytest.param({}, "@/lib/prices", 9, id="none-but-the-custom"),
    pytest.param({}, "~/lib/prices", 9, id="the-other-custom"),
    pytest.param({"tsconfig.json": "{ not json"}, "@/lib/prices", 9, id="one-that-can't-be-read"),
])
def test_a_name_your_configuration_gives_a_file_leads_to_it(tmp_path, files, specifier, answer):
    # Node knows none of them, so a project that uses one ('@/lib/price', in most front ends) stopped at its first import.
    _write(tmp_path, {**IGNORED, **PRICES, **files, "src/pages/cart.ts": f"import {{ rate }} from '{specifier}';\nexport const answer = rate;\n"})
    assert _answer(tmp_path, "src/pages/cart.ts") == answer


def test_a_package_that_is_installed_comes_before_a_custom_name_and_a_missing_file_is_still_missing(tmp_path):
    package = {"node_modules/@/lib/package.json": '{"name": "@/lib", "main": "main.js"}', "node_modules/@/lib/main.js": "exports.rate = 1;\n"}
    _write(tmp_path / "one", {**IGNORED, **PRICES, **package, "src/cart.ts": "import { rate } from '@/lib';\nexport const answer = rate;\n"})
    assert _answer(tmp_path / "one", "src/cart.ts") == 1
    gone = "export const answer = () => import('@/lib/gone').catch((error) => [error.code, error.message.split(' imported')[0]]);\n"
    _write(tmp_path / "other", {**IGNORED, **PRICES, "src/gone.ts": gone})
    assert _answer(tmp_path / "other", "src/gone.ts") == ["ERR_MODULE_NOT_FOUND", "Cannot find package '@/lib'"]


def test_what_a_build_makes_of_files_that_hold_no_code_is_there_to_import(tmp_path):
    # Node refuses each ("Unknown file extension .css"), so a component that imports its stylesheet couldn't be loaded at all.
    code = """import './page.css';
import styles from './page.module.css';
import logo from './logo.svg';
import photo from './photo.png?url';
import poem from './poem.txt';
import shader from './wave.glsl?raw';
import query from './query.gql';
import 'server-only';
import local from 'next/font/local';
export const answer = [styles.button, logo, photo, poem, shader, query, local({ src: './a.woff2' }).className];
"""
    files = {"src/page.css": "body {}\n", "src/page.module.css": ".button {}\n", "src/logo.svg": "<svg/>", "src/photo.png": "png", "src/poem.txt": "Roses\n",
             "src/wave.glsl": "void main() {}", "src/query.gql": "{ me }", "src/page.ts": code}
    _write(tmp_path, {**IGNORED, **files})
    assert _answer(tmp_path, "src/page.ts") == ["button", "/assets/logo.svg", "/assets/photo.png", "Roses\n", "void main() {}", "{ me }", "font"]
    # In a Next.js project, a picture is an object with its size
    _write(tmp_path, {"node_modules/next/package.json": '{"name": "next", "version": "16.4.6"}', "src/next.ts": "import logo from './logo.svg';\nexport const answer = logo;\n"})
    assert _answer(tmp_path, "src/next.ts") == {"src": "/_next/static/media/logo.svg", "height": 100, "width": 100}


# ------------------------------------------------------------------ your project's own compiler

def test_which_package_compiles_a_file_and_which_versions_hold_no_compiler(tmp_path):
    def install(where: str, name: str, version: str) -> None:
        _write(tmp_path, {f"{where}/{name}/package.json": json.dumps({"name": name, "version": version})})

    rel = "apps/web/src/Cart.tsx"
    assert jsengine.compiler(tmp_path, rel) is None
    install("node_modules/.pnpm/node_modules", "jiti", "2.7.0")  # where pnpm keeps what others need
    assert jsengine.compiler(tmp_path, rel) == "jiti"
    install("node_modules", "jiti", "1.21.7")  # which reads no JSX, and is the one your files find first
    assert jsengine.compiler(tmp_path, rel) is None
    install("apps/web/node_modules", "jiti", "2.1.0")
    assert jsengine.compiler(tmp_path, rel) == "jiti"
    install("node_modules", "typescript", "7.0.2")  # no function in it compiles one file
    assert jsengine.compiler(tmp_path, rel) == "jiti"
    install("apps/web/node_modules", "typescript", "5.9.3")
    assert jsengine.compiler(tmp_path, rel) == "typescript"
    assert jsengine.runs(tmp_path, rel) and jsengine.runs(tmp_path, "src/price.ts") and not jsengine.runs(tmp_path, "src/Card.vue")
    assert not jsengine.runs(tmp_path, "apps/web/src/Cart.test.tsx") and not jsengine.runs(tmp_path, "apps/web/dist/Cart.jsx")


def test_the_resolver_and_the_engine_look_for_the_same_compilers(tmp_path):
    (tmp_path / "names.mjs").write_bytes(f"import {{ COMPILERS }} from {json.dumps(RESOLVER.as_uri())};\nconsole.log(JSON.stringify(COMPILERS));\n".encode())
    run = subprocess.run([NODE, str(tmp_path / "names.mjs")], capture_output=True, text=True, timeout=60)
    assert json.loads(run.stdout) == list(jsengine.COMPILERS)


WRITTEN = {
    "a type imported like a value": ("""import { EventEmitter, EventEmitterOptions } from 'node:events';
import { Money, rate } from './money';
export const total = (price: Money, options?: EventEmitterOptions): number => price.cents * rate;
export const answer = [total({ cents: 5 }), typeof EventEmitter];
""", [15, "function"]),
    "a decorator": ("""function twice(target: object, name: string, slot: PropertyDescriptor) {
  const own = slot.value;
  slot.value = function (n: number) { return own.call(this, n) * 2; };
}
class Till { constructor(private rate = 3) {} @twice total(n: number) { return n * this.rate; } }
export const answer = new Till().total(5);
""", 30),
    "an enum and a namespace": ("""export enum Size { Small = 1, Large }
namespace Sizes { export const all = [Size.Small, Size.Large]; }
export const answer = [Sizes.all, Size[2]];
""", [[1, 2], "Large"]),
    "JSX": ("""import { createElement } from 'react';
export const row = (name: string) => <li key={name} className="row">{name}</li>;
const { type, key, props } = row('tea');
export const answer = [type, key, props, typeof (<></>).type, createElement('b').type];
""", ["li", "tea", {"className": "row", "children": "tea"}, "symbol", "b"]),
    "a font, by Next.js": ("""import { Inter } from 'next/font/google';
export const answer = Inter({ subsets: ['latin'] }).className;
""", "font"),
    "what only a CommonJS module has": ("""import path from 'node:path';
const { rate } = require('./money');
export const answer = [path.basename(__filename), path.basename(__dirname), rate, module.exports === exports];
""", ["case.tsx", "src", 3, True]),
    "import.meta": ("""export const answer = [import.meta.url.endsWith('/src/case.tsx'), import.meta.env.DEV, import.meta.filename === __filename, import.meta.env.VITE_KEY ?? null];
""", [True, True, True, None]),
    "two files that import each other": ("""import { other } from './circle';
export const own = () => 'own';
export const answer = other();
""", "own again"),
    "a package written for require": ("""import { pick } from 'old-kit';
import kit from 'old-kit';
import * as all from 'old-kit';
export const answer = [pick([4, 5]), kit.pick([6]), all.pick([7])];
""", [4, 6, 7]),
    "a package for import alone": ("""import { half } from 'new-kit';
export const answer = half(8);
""", 4),
    "data": ("""import prices from './prices.json';
export const answer = prices.tea;
""", 2),
}
BESIDE = {
    "src/money.ts": "export interface Money { cents: number }\nexport const rate = 3;\n",
    "src/circle.ts": "import { own } from './case';\nexport const other = () => own() + ' again';\n",
    "src/prices.json": '{"tea": 2}\n',
    # the names it gives are set in a way that Node can't see before it runs
    "node_modules/old-kit/package.json": '{"name": "old-kit", "main": "main.js"}',
    "node_modules/old-kit/main.js": "const kit = { ['pi' + 'ck']: (list) => list[0] };\nmodule.exports = kit;\n",
    "node_modules/new-kit/package.json": '{"name": "new-kit", "type": "module", "exports": {"import": "./main.js"}}',
    "node_modules/new-kit/main.js": "export const half = (n) => n / 2;\n",
    "tsconfig.json": '{"compilerOptions": {"jsx": "react-jsx", "experimentalDecorators": true}}',
}


@pytest.mark.parametrize("compiler", ["typescript", "jiti"])
@pytest.mark.parametrize("name", WRITTEN)
def test_typescript_and_jsx_that_node_cant_run_as_it_is_written_runs_as_your_compiler_makes_it(tmp_path, js_packages, name, compiler):
    source, answer = WRITTEN[name]
    _write(tmp_path, {**IGNORED, **BESIDE, "src/case.tsx": source})
    js_packages(tmp_path, compiler, "react")
    assert _answer(tmp_path, "src/case.tsx", tmp_path / "kept") == answer


def test_what_your_compiler_made_of_a_file_is_kept_and_read_for_that_text_and_configuration_alone(tmp_path, js_packages):
    # A check starts Node some ten times, and loading TypeScript takes a third of a second each time.
    _write(tmp_path, {**IGNORED, **BESIDE, "src/case.tsx": WRITTEN["an enum and a namespace"][0]})
    js_packages(tmp_path, "typescript")
    kept = tmp_path / "kept"
    assert _answer(tmp_path, "src/case.tsx", kept) == [[1, 2], "Large"]
    (made,) = kept.iterdir()
    made.write_text(made.read_text(encoding="utf-8").replace("exports.answer = [", "exports.answer = ['kept', "), encoding="utf-8")
    assert _answer(tmp_path, "src/case.tsx", kept) == ["kept", [1, 2], "Large"]
    for changed in ({"src/case.tsx": WRITTEN["an enum and a namespace"][0] + "\n"}, {"tsconfig.json": '{"compilerOptions": {"target": "ES2020"}}'}):
        _write(tmp_path, changed)
        assert _answer(tmp_path, "src/case.tsx", kept) == [[1, 2], "Large"]
    made.write_text("{ cut off", encoding="utf-8")
    _write(tmp_path, {"src/case.tsx": WRITTEN["an enum and a namespace"][0], "tsconfig.json": BESIDE["tsconfig.json"]})
    assert _answer(tmp_path, "src/case.tsx", kept) == [[1, 2], "Large"]


# ------------------------------------------------------------------ whole checks

CART = """import { memo, useState } from 'react';
import { money, Money } from '@/lib/money';
import logo from './logo.svg';
import './cart.css';

export interface Line { price: Money; quantity: number }

/** What a line of the cart comes to, in cents. */
export function total(price: number, quantity: number): number {
  if (quantity > 10) {
    return price * quantity * 0.9;
  }
  return price * quantity;
}

export function Cart({ lines }: { lines: Line[] }) {
  const [open] = useState(true);
  return (
    <ul className="cart">
      <img src={logo} />
      {open && lines.map((line, i) => <li key={i}>{money(total(line.price.cents, line.quantity))}</li>)}
    </ul>
  );
}
"""
SHOP = {**IGNORED, "src/Cart.tsx": CART, "src/cart.css": ".cart { color: red }\n", "src/logo.svg": "<svg/>\n",
        "src/lib/money.ts": "export type Money = { cents: number };\nexport const money = (cents: number): string => `$${(cents / 100).toFixed(2)}`;\n",
        "tsconfig.json": '{"compilerOptions": {"jsx": "react-jsx", "paths": {"@/*": ["./src/*"]}}}\n'}
# Written under what is there, beside JSX on many lines: a crash is at the line it is on in the file, whatever the compiler makes of it
LAST = """
export const lastWord = (text: string): string => {
  const words = text.split(' ').filter(Boolean);
  return words[words.length - 1].toLowerCase();
};
"""


@pytest.mark.parametrize("compiler", ["typescript", "jiti"])
def test_a_function_in_a_file_with_jsx_is_checked_and_what_it_broke_is_proven_by_a_test_that_runs_by_hand(make_repo, js_packages, compiler):
    # Such a file, and any that imported one, stopped the check: Node reads neither JSX, nor '@/', nor a stylesheet.
    changed = CART.replace("quantity > 10", "quantity >= 10") + LAST
    repo = make_repo(SHOP, {"src/Cart.tsx": changed})
    js_packages(repo, compiler, "react", "react-dom")
    result = _check(repo)
    assert result.stopped is None and result.stats.functions == 2, (result.stopped, result.notes)
    found = {f.function: f for f in result.findings}
    assert set(found) == {"src/Cart.tsx:total", "src/Cart.tsx:lastWord"}, result.notes
    line = changed.splitlines().index("export function total(price: number, quantity: number): number {") + 1
    assert (found["src/Cart.tsx:total"].kind, found["src/Cart.tsx:total"].line) == ("changed", line)
    crash = found["src/Cart.tsx:lastWord"]
    assert crash.kind == "crash" and crash.suspect["code"] == "return words[words.length - 1].toLowerCase();", crash.suspect
    assert f"your project's own {compiler} compiled the files llmproof ran, as Node can't run them as they are written" in result.notes
    assert not result.stats.unrunnable
    by_hand = _by_hand(repo, found["src/Cart.tsx:total"])
    assert by_hand.returncode == 1 and "AssertionError" in by_hand.stdout, by_hand.stdout + by_hand.stderr
    (repo / "src/Cart.tsx").write_bytes(CART.encode())
    by_hand = _by_hand(repo, found["src/Cart.tsx:total"])
    assert by_hand.returncode == 0, by_hand.stdout + by_hand.stderr


def test_changed_components_and_hooks_are_named_as_not_checked_and_never_as_no_change(make_repo, js_packages):
    # Called like a function, a component that uses a hook throws in both versions, and seemed to have been checked.
    hook = "import { useState } from 'react';\n\nexport function useCount(start: number) {\n  return useState(start + 0);\n}\n"
    repo = make_repo({**SHOP, "src/useCount.ts": hook}, {"src/Cart.tsx": CART.replace("useState(true)", "useState(false)"),
                                                        "src/useCount.ts": hook.replace("+ 0", "+ 1")})
    js_packages(repo, "typescript", "react")
    result = _check(repo)
    assert result.stopped is None and not result.findings and not result.changed, (result.stopped, result.notes)
    assert "2 changed React components and hooks were not checked, as llmproof can't render one yet: src/Cart.tsx:Cart, " \
           "src/useCount.ts:useCount" in result.notes, result.notes
    assert result.stats.unrunnable == ["src/Cart.tsx", "src/useCount.ts"]
    assert report.summary(result) == (f"HELD: nothing llmproof can check yet changed since {result.base}; "
                                      "2 changed files in JSX were not checked (see the notes).")
    result.stats.unrunnable = ["src/useCount.ts"]
    assert "; 1 changed file was not checked (see the notes)." in report.summary(result)
