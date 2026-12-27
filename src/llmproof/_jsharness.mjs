// llmproof's harness for JavaScript and TypeScript. It runs in your project's own Node (22.18 or
// later, which runs TypeScript by removing its types, or by transforming the TypeScript that has no
// JavaScript under it: enums, namespaces and parameter properties).
//
//   node --import llmproof-resolve.mjs llmproof_harness.mjs JOB.json
//
// "discover" imports one module and says where each function it exports sits in the file. "run"
// calls the changed functions on the inputs llmproof planned, and records what each call did.
// Values travel as JSON recipes, so no text is ever turned into code. Only Node's own modules are
// used, and every call is written down before it runs, so a call that never returns can be told
// apart from the ones that did. llmproof-guard.mjs (_jsguard.mjs) keeps what your code does off your
// machine: each call finds your files as they are and changes copies, no program starts, and nothing
// outside the process is reached. llmproof-resolve.mjs (_jsresolve.mjs) resolves imports the way
// TypeScript writes them, and stands in for a package only the program that runs the code provides;
// a call that used a stand-in is recorded as just that.

import module from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import zlib from 'node:zlib';
import { CALL, begin, guard, lack, lackOf, loaded, real } from './llmproof-guard.mjs';

// Node's own, whatever your code puts in their place
const { setImmediate, setTimeout, clearTimeout } = globalThis;
const now = performance.now.bind(performance);
const deflate = zlib.deflateRawSync;
const TIMEOUT = Symbol('timeout');
const ENDED = Symbol('ended');
const LIMIT = 200; // items kept from a long array, map, set or object, and read of a generator (jsapart.READ is one more)
const TOLD = new WeakMap(); // each callback that llmproof made: how often it was called, and with what the first times
let telling = 0; // whether what a callback is told is being written down: what that holds of other callbacks says nothing more
// What JavaScript itself says of a line of yours that misuses a value, from its start: Cannot read properties of null, say
const MISUSE = /^(?:Cannot (?:read|set) propert(?:y|ies) |Cannot (?:add|assign to read only|define|delete|redefine) property |Cannot (?:read|write) private member |Cannot (?:destructure |mix BigInt |use 'in' operator |create proxy )|Cannot convert (?:undefined or null|object|a BigInt value|a Symbol value) to |Assignment to constant variable|Class constructor .{0,200} cannot be invoked without 'new'|Right-hand side of 'instanceof' |Spread syntax requires |BigInts have no |Found non-callable @@iterator)|^.{1,400} is not (?:a function|a constructor|iterable|async iterable)(?:$| or its return value is not iterable$| \()/;
const [TYPE, REFERENCE, RANGE] = [TypeError.prototype, ReferenceError.prototype, RangeError.prototype];

// A place in a stack: an ES module's is a URL, a CommonJS file's a path
const PLACE = /^at (?:.*? \()?(?:async )?((?:file:\/\/\/|[A-Za-z]:[\\/]|\/).*?):(\d+):\d+\)?$/;
const OWN = /[\\/]llmproof[-_](?:guard|harness|resolve)\.mjs$/; // llmproof's own files

// ------------------------------------------------------------------ modules

// What llmproof-resolve.mjs shares: how often a stand-in was used, by which name, and the stand-ins themselves.
// The files it had your project's own compiler read are there by their text (compiled).
const HOST = globalThis[Symbol.for('llmproof.host')] ?? { touches: 0, last: null, stubs: new WeakSet(), thrown: new WeakMap(), compiled: new Map() };

// ------------------------------------------------------------------ values

function build(recipe) {
  const [[key, value]] = Object.entries(recipe);
  switch (key) {
    case 'v':
      return value;
    case 'u':
      return undefined;
    case 'n':
      return { NaN: NaN, Infinity: Infinity, '-Infinity': -Infinity, '-0': -0 }[value];
    case 'bi':
      return BigInt(value);
    case 'a':
      return value.map(build);
    case 'o':
      return Object.fromEntries(value.map(([name, item]) => [name, build(item)]));
    case 'f': {
      const told = [0, []];
      const [callback] = [(...args) => {
        hear(told, args);
        return build(value);
      }];
      TOLD.set(callback, told);
      return callback;
    }
    case 'p':
      return Promise.resolve(build(value));
    case 'new': // of one of Node's own classes (jstypes.MADE)
      return new globalThis[value[0]](...value[1].map(build));
    case 'd':
      return new Date(value);
    case 'm':
      return new Map(value.map(([name, item]) => [build(name), build(item)]));
    case 's':
      return new Set(value.map(build));
    default:
      throw new Error(`llmproof cannot build a value from recipe "${key}"`);
  }
}

// Notes what a callback is told, at once: the code may change it afterwards
function hear(told, args) {
  told[0] += 1;
  if (told[1].length >= 20) return;
  telling += 1;
  try {
    told[1].push(args.slice(0, 10).map((arg) => recipe(arg)));
  } finally {
    telling -= 1;
  }
}

function recipe(value, depth = 0, seen = new Set()) {
  if (value === undefined) return { u: 1 };
  if (value === null || typeof value === 'boolean') return { v: value };
  if (typeof value === 'string') return { v: value.length > 10000 ? `${value.slice(0, 10000)}...` : value };
  if (typeof value === 'number') {
    if (Number.isNaN(value)) return { n: 'NaN' };
    if (value === Infinity || value === -Infinity) return { n: String(value) };
    return Object.is(value, -0) ? { n: '-0' } : { v: value };
  }
  if (typeof value === 'bigint') return { bi: value.toString() };
  if (typeof value === 'symbol') return { sym: value.description ?? '' };
  if (typeof value === 'function') {
    const told = telling ? undefined : TOLD.get(value);
    return told?.[0] ? { calls: [told[0], [...told[1]]] } : { fn: value.name || 'anonymous' };
  }
  if (seen.has(value)) return { cyc: 1 };
  if (depth > 6) return { deep: 1 };
  seen.add(value);
  try {
    const inner = (item) => recipe(item, depth + 1, seen);
    const some = (items, how = inner) => [...items.slice(0, LIMIT).map(how), ...(items.length > LIMIT ? [{ cut: items.length }] : [])];
    if (Array.isArray(value)) return { a: some(value) };
    if (value instanceof Date) return { d: Number.isNaN(value.getTime()) ? 'Invalid Date' : value.toISOString() };
    if (value instanceof Map) return { m: some([...value], ([name, item]) => [inner(name), inner(item)]) };
    if (value instanceof Set) return { s: some([...value]) };
    if (ArrayBuffer.isView(value)) return { ta: [value.constructor.name, some(value.length === undefined ? [] : Array.from(value), Number)] };
    const wrong = value instanceof Error;
    const entries = Object.keys(value).filter((name) => !wrong || !OF_ERRORS.has(name)).slice(0, LIMIT).map((name) => {
      try {
        return [name, inner(value[name])];
      } catch (error) {
        return [name, { err: [error?.name ?? 'Error', String(error?.message ?? error)] }];
      }
    });
    const proto = Object.getPrototypeOf(value);
    if (proto === Object.prototype || proto === null) return { o: entries };
    const name = proto.constructor?.name ?? 'Object';
    if (READ_IN_TURN.has(name) && globalThis[name] === proto.constructor) return { it: [name, some([...value])] };
    const read = name === 'URL' && proto === URL.prototype ? [['href', { v: value.href }]] : getters(value, proto, inner);
    const held = { inst: [name, entries, ...(read.length ? [read] : [])] };
    if (!wrong) return held;
    return { err: [value.name, String(value.message), ...(entries.length + read.length ? [held] : [])] };
  } finally {
    seen.delete(value);
  }
}

const OF_ERRORS = new Set(['name', 'message', 'stack']); // what every error has: said apart, and where it was made says nothing
const READ_IN_TURN = new Set(['URLSearchParams', 'Headers', 'FormData']); // of Node's own: what they hold shows when they are read in turn

function getters(value, proto, inner) {
  // What the getters of a class of yours say of an object: code that reads `till.euros` can't tell one from a field.
  const found = new Map();
  for (let at = proto; at && at !== Object.prototype; at = Object.getPrototypeOf(at)) {
    const name = Object.getOwnPropertyDescriptor(at, 'constructor')?.value?.name;
    if (name && Object.getOwnPropertyDescriptor(globalThis, name) && globalThis[name]?.prototype === at) break; // one of Node's own
    for (const [key, { get }] of Object.entries(Object.getOwnPropertyDescriptors(at))) {
      if (!get || key.startsWith('_') || found.has(key) || Object.hasOwn(value, key)) continue;
      try {
        found.set(key, inner(value[key]));
      } catch {
        // one that can't be read says nothing
      }
    }
  }
  return [...found];
}

function byLanguage(error, message, first) {
  // Whether JavaScript itself threw this, and no `throw` of yours: by its class, and by what it says or where it was made,
  // which for what JavaScript comes with ([].reduce, new Map) is "<anonymous>". Your own `new Error('KEY is not defined')` never is.
  if (error?.code !== undefined) return error.code === 'ERR_INVALID_ARG_TYPE'; // Node's own: other codes are about a value (ERR_INVALID_URL)
  switch (error !== null && typeof error === 'object' ? Object.getPrototypeOf(error) : null) {
    case TYPE:
      return MISUSE.test(message) || /<anonymous>\)?$/.test(first);
    case REFERENCE:
      return true;
    case RANGE:
      return /^(?:Maximum call stack size exceeded|Invalid array length|Division by zero)/.test(message);
    default:
      return false;
  }
}

function failure(error) {
  if (error?.code === 'ERR_ACCESS_DENIED') lack('permission', String(error.permission ?? '')); // Node's own, which llmproof turns on
  const lost = lackOf(error);
  if (lost) lack(...lost);
  const name = error?.name ?? typeof error;
  const message = String(error?.message ?? error).slice(0, 500);
  const stack = String(error?.stack ?? '').split('\n').map((line) => line.trim()).filter((line) => line.startsWith('at ')).slice(0, 12);
  const outcome = { k: 'raise', x: [String(name)], msg: message, engine: byLanguage(error, message, stack[0] ?? '') };
  for (const [i, line] of stack.entries()) {
    const [, place, number] = line.match(PLACE) ?? [];
    if (!place || OWN.test(place)) continue;
    outcome.at = [place.startsWith('file:') ? fileURLToPath(place) : place, Number(number)];
    if (i === 0 && !outcome.engine && !/[\\/]node_modules[\\/]/.test(outcome.at[0])) outcome.deliberate = true; // made there, by a throw of your own
    break;
  }
  if (outcome.deliberate || !(error instanceof Error)) outcome.e = carried(error);
  return outcome;
}

const FOR_A_READER = new Set(['message', 'msg', 'detail', 'description']); // a text under these is words, one word too

function carried(error) {
  // What an error holds for the code that catches it, less its name and its message; of a value thrown that is no error, all of it.
  const { err, o, ...other } = recipe(error);
  if (err) return butForWords(err[2] ?? { inst: [error.constructor?.name ?? 'Error', []] });
  return butForWords(o ? { inst: ['Object', o] } : other); // one more name in it breaks nothing
}

function butForWords(held, name) {
  // A recorded value with a mark in the place of each text that is for a reader, by the blanks in it or by what it is called: no code goes by that.
  const [[kind, value]] = Object.entries(held);
  const within = (entries) => entries.map(([at, one]) => [at, butForWords(one, at)]);
  if (kind === 'v') return typeof value === 'string' && (FOR_A_READER.has(name) || /\s/.test(value)) ? { said: 1 } : held;
  if (kind === 'err') return { err: [value[0], '', ...value.slice(2).map((one) => butForWords(one))] };
  if (kind === 'a' || kind === 's') return { [kind]: value.map((one) => butForWords(one, name)) };
  if (kind === 'o') return { o: within(value) };
  return kind === 'inst' ? { inst: [value[0], ...value.slice(1).map(within)] } : held;
}

function unlike(one, other) {
  // The names under which two like errors hold something else: an id made up for each, the time.
  const [held, others] = [one, other].map((error) => new Map(error?.inst?.slice(1).flat() ?? []));
  return [...held].filter(([name, value]) => JSON.stringify(value) !== JSON.stringify(others.get(name))).map(([name]) => name);
}

// ------------------------------------------------------------------ finding functions in the source

function skipQuoted(text, at) {
  // From an opening quote, comment or template, the index just past its end.
  const quote = text[at];
  if (quote === '/' && text[at + 1] === '/') return text.indexOf('\n', at) < 0 ? text.length : text.indexOf('\n', at);
  if (quote === '/' && text[at + 1] === '*') return text.indexOf('*/', at + 2) < 0 ? text.length : text.indexOf('*/', at + 2) + 2;
  for (let i = at + 1; i < text.length; i++) {
    if (text[i] === '\\') i++;
    else if (text[i] === quote) return i + 1;
    else if (text[i] === '\n' && quote !== '`') return i; // no string goes over a line's end: an apostrophe in JSX, or in a pattern
  }
  return text.length;
}

function matching(text, at) {
  // The index of the bracket that closes the one at ``at``.
  const pairs = { '(': ')', '[': ']', '{': '}' };
  const stack = [];
  for (let i = at; i < text.length; i++) {
    const c = text[i];
    if (c === '"' || c === "'" || c === '`' || (c === '/' && (text[i + 1] === '/' || text[i + 1] === '*'))) {
      i = skipQuoted(text, i) - 1;
    } else if (pairs[c]) {
      stack.push(pairs[c]);
    } else if (c === stack[stack.length - 1]) {
      stack.pop();
      if (!stack.length) return i;
    }
  }
  return -1;
}

function signature(source, at, length) {
  // The parameter list of the function whose text starts at ``at``, as written (with its TypeScript types), and the type
  // parameters before it: T extends object, of <T extends object>(items: T[]). past: where what follows them starts.
  const text = source.slice(at, at + length);
  const arrow = text.match(/^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>/);
  if (arrow) return { params: arrow[1], generics: '', past: length };
  const opens = onward(text, 0, (c) => c === '(' || c === '<');
  const end = text[opens] === '<' ? onward(text, opens + 1, (c, i) => c === '>' && text[i - 1] !== '=') : -1;
  const start = end < 0 ? opens : onward(text, end + 1, (c) => c === '(');
  const close = matching(text, start);
  return {
    params: close < 0 ? '' : text.slice(start + 1, close),
    generics: end < 0 ? '' : text.slice(opens + 1, end),
    past: close < 0 ? length : close + 1,
  };
}

function constructorSpan(classText) {
  // Where a class's own constructor sits in the class's text, or null when it has none.
  let i = classText.indexOf('{');
  if (i < 0) return null;
  for (i += 1; i < classText.length; i++) {
    const c = classText[i];
    if (c === '"' || c === "'" || c === '`' || (c === '/' && (classText[i + 1] === '/' || classText[i + 1] === '*'))) {
      i = skipQuoted(classText, i) - 1;
    } else if (c === '{' || c === '(' || c === '[') {
      const close = matching(classText, i);
      if (close < 0) return null;
      i = close;
    } else if (classText.startsWith('constructor', i) && /\s*\(/.test(classText.slice(i + 11, i + 13))) {
      const open = classText.indexOf('(', i);
      const body = classText.indexOf('{', matching(classText, open));
      const end = matching(classText, body);
      return end < 0 ? null : [i, end + 1];
    }
  }
  return null;
}

function lineOf(text, at) {
  let line = 1;
  for (let i = 0; i < at; i++) if (text.charCodeAt(i) === 10) line++;
  return line;
}

function lineStarts(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) starts.push(i + 1);
  return starts;
}

function through(code, map, source, moved = 0) {
  // Compiled code, and where each place in it sits in the file as written, by its source map, or by its line where that never
  // moved (map: null). moved: how many characters llmproof's own code takes before the first line's. ends: for the end of a text.
  const made = lineStarts(code);
  const written = lineStarts(source);
  return {
    code, byLine: !map,
    at(i, ends = false) {
      let low = 0;
      let high = made.length - 1;
      while (low < high) {
        const mid = (low + high + 1) >> 1;
        if (made[mid] <= i) low = mid;
        else high = mid - 1;
      }
      if (!map) return ends ? (written[low + 1] ?? source.length + 1) - 1 : written[low] ?? -1;
      const entry = map.findEntry(low, i - made[low] - (low ? 0 : moved));
      if (entry.originalLine === undefined || entry.originalLine >= written.length) return -1;
      return written[entry.originalLine] + entry.originalColumn;
    },
  };
}

function layout(file, source) {
  // The code Node runs for a module, and where each place in it sits in the file as written. Removing
  // types leaves every place where it was. Transforming them (--experimental-transform-types, for enums,
  // namespaces and parameter properties) rewrites the code, as your project's own compiler does.
  const own = HOST.compiled.get(source);
  if (own) return through(own.code, own.map && new module.SourceMap(own.map), source, own.moved);
  const same = (at) => at;
  if (!/\.[cm]?ts$/.test(file) || typeof module.stripTypeScriptTypes !== 'function') return { code: source, at: same };
  if (process.features?.typescript !== 'transform') return { code: module.stripTypeScriptTypes(source), at: same };
  const full = module.stripTypeScriptTypes(source, { mode: 'transform', sourceMap: true });
  const marker = '\n//# sourceMappingURL=data:application/json;base64,';
  const cut = full.lastIndexOf(marker);
  if (cut < 0) return { code: full, at: () => -1 };
  const map = JSON.parse(Buffer.from(full.slice(cut + marker.length), 'base64').toString('utf8'));
  return through(full.slice(0, cut), new module.SourceMap(map), source);
}

function isClass(fn) {
  return Function.prototype.toString.call(fn).startsWith('class');
}

function exported(mod) {
  if (mod.default?.__esModule) return exported({ ...mod.default }); // an ES module, compiled to CommonJS
  const fromDefault = mod.default && typeof mod.default === 'object' ? mod.default : {}; // CommonJS: module.exports
  // a stand-in passed on is the host program's, not the module's own
  return Object.fromEntries(Object.entries({ ...fromDefault, ...mod }).filter(([, value]) => !HOST.stubs.has(value)));
}

function headOf(source, from, text) {
  // Where a function starts in the source, from the start of its line on: at its own name, or, for an arrow function, at its
  // parameters. text: the function, compiled.
  const [, named] = text.match(/^(?:async\s+)?(?:function\s*\*?|class)\s*([\w$]+)/) ?? [];
  const own = named ?? text.match(/^(?:async\s+)?\*?\s*([\w$]+)\s*\(/)?.[1];
  if (own && own !== 'async') {
    const at = source.slice(from, from + 500).search(new RegExp(`(?:(?:async\\s+)?(?:function\\s*\\*?|class)\\s*)?(?<![\\w$])${own.replace(/\$/g, '\\$')}\\s*[<({]`));
    return at < 0 ? from : from + at;
  }
  for (let i = from; i < Math.min(source.length, from + 500); i++) {
    if (source[i] !== '(') continue;
    const close = matching(source, i);
    if (close > 0 && /^\s*(?::[^=]*)?=>/.test(source.slice(close + 1, close + 300))) return i;
  }
  return from;
}

// What React's memo() and forwardRef() give is an object, with your function in it
const AROUND = { [Symbol.for('react.memo')]: 'type', [Symbol.for('react.forward_ref')]: 'render' };

function inside(value) {
  // The function under memo() and forwardRef(); undefined for an object that is neither
  let inner = value;
  try {
    while (inner && typeof inner === 'object') inner = inner[AROUND[inner.$$typeof]];
  } catch {
    return undefined; // one that can't be read
  }
  return typeof inner === 'function' ? inner : undefined;
}

function drawnBy(name, value, inner, text, file) {
  // 'component' for what React draws, 'hook' for a function that only a component can call; undefined for any other
  if (value !== inner || inner.prototype?.isReactComponent) return 'component';
  const called = name === 'default' ? inner.name : name;
  const draws = /\b_?jsx(?:s|DEV)?\b|\bcreateElement\b/.test(text); // its JSX, compiled
  if (/^[A-Z]/.test(called) ? draws || /\.[jt]sx$/.test(file) : draws && name === 'default') return 'component';
  return /^use[A-Z0-9]/.test(called) && /\buse[A-Z]\w*\)?\s*\(/.test(text.replace(/^(?:async\s+)?function\s*[\w$]*/, '')) ? 'hook' : undefined;
}

// ------------------------------------------------------------------ the types your files declare

const OPENS = { '(': ')', '[': ']', '{': '}', '<': '>' };

function onward(text, at, stop) {
  // The first place from ``at`` on, outside quotes, comments and any bracket that opens after it, where stop(character, place) holds
  const closing = [];
  for (let i = at; i < text.length; i++) {
    const c = text[i];
    if (c === '"' || c === "'" || c === '`' || (c === '/' && (text[i + 1] === '/' || text[i + 1] === '*'))) {
      i = skipQuoted(text, i) - 1;
      continue;
    }
    if (!closing.length && stop(c, i)) return i;
    if (OPENS[c]) closing.push(OPENS[c]);
    else if (c === closing.at(-1) && !(c === '>' && text[i - 1] === '=')) closing.pop(); // the > of => closes nothing
  }
  return text.length;
}

function parted(text, mark) {
  // What stands between the marks of a list
  const parts = [];
  for (let at = 0; at <= text.length;) {
    const end = onward(text, at, (c) => mark.includes(c));
    parts.push(text.slice(at, end).trim());
    at = end + 1;
  }
  return parts.filter(Boolean);
}

const PATTERN = /\/(?![*/])(?:[^\\/[\n]|\\.|\[(?:[^\\\]\n]|\\.)*\])+\//y;
const BEFORE_PATTERN = /(?:^|[(,=:[!&|?{};+\-*%<>~^\n]|\b(?:return|typeof|case|in|of|delete|void|throw|new|else|do|await|yield))\s*$/;

function uncommented(text) {
  // The text with spaces where its comments are, so that everything else stays where it was
  let out = '';
  let from = 0;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '"' || c === "'" || c === '`') {
      i = skipQuoted(text, i) - 1;
    } else if (c === '/' && (text[i + 1] === '/' || text[i + 1] === '*')) {
      const end = skipQuoted(text, i);
      out += text.slice(from, i) + text.slice(i, end).replace(/[^\n]/g, ' ');
      from = end;
      i = end - 1;
    } else if (c === '/' && BEFORE_PATTERN.test(text.slice(Math.max(0, i - 20), i))) {
      PATTERN.lastIndex = i; // a pattern, which may hold a quote
      i += (text.match(PATTERN)?.[0].length ?? 1) - 1;
    }
  }
  return out + text.slice(from);
}

const GOES_ON = /(?:[|&=<,(:?]|=>|\b(?:extends|keyof|typeof|readonly|infer|is|new|asserts|unique|abstract))$/;
const CARRIED_ON = /^(?:[|&?:]|=>|extends\b)/;

function typeFrom(text, at) {
  // The type written from ``at`` on: up to a bracket that closes one before it, a ; a , or a =, the { of a body, or a line's end
  // where neither line carries the type on
  const end = onward(text, at, (c, i) => {
    if (c === '>' || c === '=') return c === '>' ? text[i - 1] !== '=' : text[i + 1] !== '>';
    if (')]};,'.includes(c)) return true;
    if (c !== '\n' && c !== '{') return false;
    const before = text.slice(at, i).trimEnd();
    if (!before.trim() || GOES_ON.test(before)) return false;
    let next = i;
    while (c === '\n' && /\s/.test(text[next] ?? '')) next++;
    return c === '{' || !CARRIED_ON.test(text.slice(next, next + 10));
  });
  return text.slice(at, end).trim();
}

const DECLARES = /^(?:export[ \t]+)?(default[ \t]+)?(?:declare[ \t]+)?(interface|type|(?:const[ \t]+)?enum|(?:abstract[ \t]+)?class|const|let|var)[ \t]+([A-Za-z_$][\w$]*)/gm;
const HANDS_ON = /^(import|export)\s+(?:type\s+)?([\w$\s,{}*]*?)\s*\bfrom\s*(['"])([^'"\n]+)\3/gm;
const EXPORTS = /^export\s+(?:type\s+)?\{([^}]*)\}(?!\s*from\b)/gm;
const DEFAULT = /^export\s+default\s+([A-Za-z_$][\w$]*)\s*;?\s*$/gm;
const declaredIn = new Map(); // by file, what it declares, takes from other files and hands on: read once
let unread = 8_000_000; // characters left to read of declarations: the types of a few packages, whole
// The packages whose types llmproof knows by name (jstypes.Types.of_library): it goes into no file of theirs
const BY_NAME = /^(?:react|react-dom|preact|preact\/compat|next|class-variance-authority|clsx|framer-motion|motion\/react|lucide-react|react-icons(?:\/\w+)?)$/;

function renamed(list) {
  // [name there, name here] of each in { A, B as C, type D }
  return list.split(',').map((item) => item.trim().replace(/^type\s+(?=[\w$])/, '').split(/\s+as\s+/)).filter(([name]) => name)
    .map(([name, as = name]) => [name.trim(), as.trim()]);
}

function declarations(file) {
  if (declaredIn.has(file)) return declaredIn.get(file);
  const found = { text: '', names: new Map(), taken: new Map(), passed: new Map(), stars: [] };
  declaredIn.set(file, found);
  try {
    const written = real.readFileSync(file, 'utf8');
    unread -= written.length;
    if (unread < 0) return found;
    found.text = uncommented(written.replaceAll('\r\n', '\n'));
  } catch {
    return found; // one that can't be read declares nothing llmproof knows
  }
  for (const match of found.text.matchAll(DECLARES)) {
    const kind = match[2].split(/\s+/).at(-1);
    found.names.set(match[3], [...(found.names.get(match[3]) ?? []), [kind, match.index + match[0].length]]);
    if (match[1]) found.passed.set('default', { name: match[3] });
  }
  for (const [, way, clause, , specifier] of found.text.matchAll(HANDS_ON)) {
    const to = way === 'import' ? found.taken : found.passed;
    for (const [name, as] of renamed(clause.match(/\{([^}]*)\}/)?.[1] ?? '')) to.set(as, { specifier, name });
    const [, all] = clause.match(/\*\s*as\s+([\w$]+)/) ?? [];
    if (all) to.set(all, { specifier, name: '*' });
    else if (clause.includes('*')) found.stars.push(specifier);
    const [own] = clause.match(/^[A-Za-z_$][\w$]*/) ?? [];
    if (own && way === 'import') to.set(own, { specifier, name: 'default' });
  }
  for (const [, list] of found.text.matchAll(EXPORTS)) for (const [name, as] of renamed(list)) found.passed.set(as, { name });
  for (const [, name] of found.text.matchAll(DEFAULT)) found.passed.set('default', { name });
  return found;
}

function enumerated(body) {
  // [name, its value as written] of each of an enum's members; one worked out has no value llmproof knows
  let next = 0;
  return parted(body, ',').map((item) => {
    const [, quoted, plain, value] = item.match(/^(?:['"](.*?)['"]|([\w$]+))\s*(?:=\s*([^]+))?$/) ?? [];
    const written = value === undefined ? String(next) : value.trim();
    const number = /^-?[\d_]+(?:\.\d+)?$/.test(written);
    next = number ? Number(written.replaceAll('_', '')) + 1 : NaN;
    return [quoted ?? plain, (number && written !== 'NaN') || /^(['"])(?:(?!\1)[^\\\n]|\\.)*\1$/.test(written) ? written : undefined];
  }).filter(([name, value]) => name && value !== undefined);
}

function stated(text, places, of, member) {
  // What a declaration says its name stands for, as the text of a type: { params, text }, and const where each member of a constant
  // keeps its own value. of: asked for as `typeof name`. member: ['Red'], of Color.Red. No text for one llmproof can't tell (a class).
  let params = '';
  const parts = [];
  let settled = false;
  for (const [kind, from] of places) {
    let at = from;
    while (/\s/.test(text[at] ?? '')) at++;
    if (text[at] === '<') {
      const end = onward(text, at + 1, (c, i) => c === '>' && text[i - 1] !== '=');
      params ||= text.slice(at + 1, end);
      at = end + 1;
    }
    if (kind === 'interface' && !of) {
      const open = onward(text, at, (c) => c === '{');
      parts.push(...parted(text.slice(at, open).replace(/^\s*extends\b/, ''), ','), text.slice(open, matching(text, open) + 1));
    } else if (kind === 'type' && !of) {
      parts.push(typeFrom(text, onward(text, at, (c) => c === '=') + 1));
    } else if (kind === 'enum') {
      const open = text.indexOf('{', at);
      const members = enumerated(text.slice(open + 1, matching(text, open)));
      settled = true;
      if (of) parts.push(`{ ${members.map(([name, value]) => `${JSON.stringify(name)}: ${value}`).join(', ')} }`);
      else if (member.length) parts.push(members.find(([name]) => name === member[0])?.[1] ?? '');
      else parts.push(members.map(([, value]) => value).join(' | '));
    } else if (of && /^(?:const|let|var)$/.test(kind)) {
      if (text[at] === ':') {
        settled = true;
        parts.push(typeFrom(text, at + 1));
        continue;
      }
      at = onward(text, at, (c) => c === '=') + 1;
      const [frozen] = text.slice(at, at + 200).match(/^\s*(?:Object\.freeze\s*\()?\s*/);
      at += frozen.length;
      const end = '[{'.includes(text[at]) ? matching(text, at) + 1 : 0;
      const value = end ? text.slice(at, end) : typeFrom(text, at);
      settled = frozen.includes('(') || (kind === 'const' && (/^\s*as\s+const\b/.test(text.slice(end, end + 20)) || !end));
      parts.push(value.replace(/\s+as\s+const$/, ''));
    }
  }
  const whole = parts.length > 1 ? parts.map((part) => (/^[\w$.]+$|^\{/.test(part) ? part : `(${part})`)).join(' & ') : parts[0] ?? '';
  const inner = member.length && of && whole ? `(${whole})${member.map((name) => `['${name}']`).join('')}` : whole;
  return { params, text: inner, ...(settled ? { const: true } : {}) };
}

function declaration(file, name, outside = false, deep = 0) {
  // Where a type is declared that a file names, through its imports and what other files hand on: { file, name, params, text }, or
  // { from, name } for a package's; undefined for one no file declares. outside: another file asks for it.
  const [, of = '', first, rest = ''] = name.match(/^(typeof )?([\w$]+)((?:\.[\w$]+)*)$/) ?? [];
  if (deep > 12 || !first) return undefined;
  const { text, names, taken, passed, stars } = declarations(file);
  const onto = ({ specifier, name: there }) => {
    const next = there === '*' ? rest.slice(1) : there + rest;
    const other = BY_NAME.test(specifier) ? undefined : HOST.find?.(specifier, file);
    if (!next) return undefined;
    return other ? declaration(other, of + next, true, deep + 1) : { from: specifier, name: of + next };
  };
  const handed = outside ? passed.get(first) : undefined;
  if (handed) return handed.specifier ? onto(handed) : declaration(file, of + handed.name + rest, false, deep + 1);
  if (names.has(first)) return { file, name, ...stated(text, names.get(first), Boolean(of), rest.split('.').slice(1)) };
  if (taken.has(first)) return onto(taken.get(first));
  for (const specifier of outside ? stars : []) {
    const found = onto({ specifier, name: first });
    if (found?.file) return found;
  }
  return undefined;
}

function typesNamed(file, texts) {
  // What the types stand for that these texts of a file name, and those that each rests on: a table for each file that declares
  // some, the file's own first (jstypes.Types says how each entry reads)
  const files = [file];
  const tables = [Object.create(null)];
  const left = texts.map((text) => [0, text]);
  let room = 300_000;
  for (let n = 0; n < left.length && n < 2000 && room > 0; n++) {
    const [at, text] = left[n];
    const bare = text.replace(/'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"/g, "''");
    for (const [, of, name] of bare.matchAll(/(?<![\w$]|[^.]\.)(typeof\s+)?([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)/g)) {
      const asked = (of ? 'typeof ' : '') + name;
      if (asked in tables[at]) continue;
      const found = declaration(files[at], asked);
      if (!found) continue;
      if (!found.file) {
        tables[at][asked] = found;
        continue;
      }
      let to = files.indexOf(found.file);
      if (to < 0) {
        to = files.push(found.file) - 1;
        tables.push(Object.create(null));
      }
      if (to !== at || found.name !== asked) tables[at][asked] = { at: to, name: found.name };
      if (found.name in tables[to]) continue;
      const { file: _, name: known, ...said } = found;
      tables[to][known] = said;
      room -= said.text.length;
      left.push([to, `${said.params} ${said.text}`]);
    }
  }
  return tables;
}

function typedAs(source, from) {
  // The type written for a function where it is made, and not on its own parameters: const Badge: FC<Props> = (props) => ..., or
  // forwardRef<HTMLButtonElement, Props>((props, ref) => ...)
  const above = source.slice(Math.max(0, from - 2000), from);
  const head = [...above.matchAll(/^(?:export\s+)?(?:const|let|var)\s+[\w$]+\s*/gm)].at(-1);
  if (!head) return '';
  const start = head.index + head[0].length;
  let said = above[start] === ':' ? typeFrom(above, start + 1) : '';
  let at = said ? above.indexOf(said, start) + said.length : start;
  const past = (pattern) => { // what stands there, and past it
    const [found] = above.slice(at).match(pattern) ?? [''];
    at += found.length;
    return found.trim();
  };
  if (past(/^\s*=\s*/) !== '=') return '';
  while (!/^\s*(?:async\s*)?$/.test(above.slice(at))) { // each call it is wrapped in: memo(forwardRef<A, B>(
    const name = past(/^[\w$.]+\s*/);
    const end = above[at] === '<' ? onward(above, at + 1, (c, i) => c === '>' && above[i - 1] !== '=') : -1;
    if (end >= 0) {
      said ||= name + above.slice(at, end + 1);
      at = end + 1;
    }
    if (!name || !past(/^\s*\(\s*/)) return ''; // more stands between them: it is another's
  }
  return said;
}

const MODIFIERS = /(?:\b(?:export|default|declare|async|public|private|protected|static|override)\s+)+$/;

function overloads(source, from, called, kind) {
  // The signatures that callers see of a function written with several, first to last: each stands just above its code, or above
  // the next one, and has no body of its own.
  const name = `${(called ?? '').replace(/\W/g, '\\$&')}\\s*(?=[<(])`;
  const head = new RegExp(kind === 'function' ? `\\bfunction\\s*\\*?\\s*${name}`
    : `^[ \\t]*(?:(?:public|private|protected|static|override|async)[ \\t]+)*${name}`, 'gm');
  const found = [];
  let above = called ? source.slice(Math.max(0, from - 5000), from) : '';
  for (;;) {
    above = above.replace(MODIFIERS, '');
    const last = [...above.matchAll(head)].at(-1);
    if (!last) return found;
    const { params, generics, past } = signature(above, last.index, above.length - last.index);
    const rest = uncommented(above.slice(last.index + past)).trim();
    const returned = rest[0] === ':' ? typeFrom(rest, 1) : '';
    const after = returned ? rest.slice(rest.indexOf(returned, 1) + returned.length) : rest;
    if (after.replace(';', '').trim()) return found; // code of something else
    found.unshift({ params, generics });
    above = above.slice(0, last.index);
  }
}

// Its own name in its class, which may be any text: 'user.created'() {...}, of Hooks.prototype.user.created
const memberOf = (name, kind) => name.slice(name.indexOf('.') + (kind === 'static' ? '.' : '.prototype.').length);

function discover(mod, source, view, file) {
  const found = [];
  const seen = new Set();
  const add = (name, kind, fn, span, react) => {
    const text = Function.prototype.toString.call(fn);
    const at = span ? span[0] : view.code.indexOf(text);
    const length = span ? span[1] - span[0] : text.length;
    if (at < 0) return; // defined in another file (a re-export), or not plain source
    const line = view.at(at);
    if (line < 0) return;
    const from = view.byLine ? headOf(source, line, text) : line;
    const to = Math.max(from, view.at(at + length - 1, true));
    const { params, generics } = signature(source, from, to - from + 1);
    const called = kind === 'function' ? text.match(/^(?:async\s+)?function\s*\*?\s*([\w$]+)/)?.[1]
      : kind === 'class' ? 'constructor' : memberOf(name, kind);
    found.push({
      name, kind, params, generics, typed: kind === 'function' ? typedAs(source, from) : '',
      overloads: overloads(source, from, called, kind), start: lineOf(source, from), end: lineOf(source, to),
      async: fn.constructor?.name === 'AsyncFunction', react,
    });
  };
  for (const [name, value] of Object.entries(exported(mod))) {
    const inner = inside(value);
    if (!inner || seen.has(value)) continue;
    seen.add(value);
    const react = HOST.compiled.size ? drawnBy(name, value, inner, Function.prototype.toString.call(inner), file) : undefined;
    if (react || !isClass(value)) {
      add(name, 'function', inner, undefined, react);
      continue;
    }
    const classText = Function.prototype.toString.call(value);
    const classAt = view.code.indexOf(classText);
    const ctor = classAt < 0 ? null : constructorSpan(classText);
    if (ctor) add(name, 'class', value, [classAt + ctor[0], classAt + ctor[1]]);
    for (const [owner, kind, prefix] of [[value.prototype, 'method', `${name}.prototype.`], [value, 'static', `${name}.`]]) {
      for (const member of Object.getOwnPropertyNames(owner)) {
        const slot = Object.getOwnPropertyDescriptor(owner, member);
        if (['constructor', 'length', 'name', 'prototype'].includes(member) || typeof slot?.value !== 'function') continue;
        add(prefix + member, kind, slot.value);
      }
    }
  }
  return found;
}

// ------------------------------------------------------------------ calling

function resolveTarget(mod, name, kind) {
  // A function that makes the call of an input ready: what it is handed, by its place ("this" for a method's object), and how it runs.
  const exports = exported(mod);
  const [owner] = name.split('.', 1);
  const top = exports[owner];
  if (typeof top !== 'function') throw new Error(`${owner} is not an exported function`);
  const member = kind === 'function' || kind === 'class' ? '' : memberOf(name, kind);
  return (row) => {
    const object = kind === 'method' ? new top(...(row.self ?? []).map(build)) : undefined;
    const args = row.args.map(build);
    const run = kind === 'function' ? () => top(...args) : kind === 'class' ? () => new top(...args)
      : kind === 'static' ? () => top[member](...args) : () => object[member](...args);
    return { given: { ...args, ...(object === undefined ? {} : { this: object }) }, run };
  };
}

function left(given) {
  // How a call left each object it was handed, and what it told each callback.
  const found = Object.entries(given).filter(([, value]) => typeof value === 'function' || (typeof value === 'object' && value !== null));
  return found.length ? { m: Object.fromEntries(found.map(([at, value]) => [at, recipe(value)])) } : {};
}

function inTurn(value) {
  // Whether a value is read in turn, as a generator's is, and how: what it gives is what its function does.
  if (value === null || typeof value !== 'object' || typeof value.next !== 'function') return undefined;
  return typeof value[Symbol.asyncIterator] === 'function' ? 'async' : typeof value[Symbol.iterator] === 'function' ? 'sync' : undefined;
}

async function readInTurn(items, how) {
  const read = [];
  while (read.length <= LIMIT) {
    const { done, value } = how === 'async' ? await items.next() : items.next();
    if (done) return { a: read };
    read.push(recipe(value)); // as it is now: the next may be the same object, changed
  }
  await items.return?.();
  return { a: [...read.slice(0, LIMIT), { cut: null }] };
}

function withTimeout(promise, ms) {
  let timer;
  return Promise.race([promise, new Promise((resolve) => { timer = setTimeout(() => resolve(TIMEOUT), ms); })])
    .finally(() => clearTimeout(timer));
}

function raised(error) {
  try {
    return failure(error);
  } catch {
    return { k: 'raise', x: ['Error'], msg: '', engine: false }; // what was thrown can't even be read (a stand-in)
  }
}

let escaped; // the error that nothing caught, of the call that runs: it ends the process where your code runs for real

process.on('uncaughtException', (error) => { // a rejected promise that nothing handles too
  if (CALL.exit !== undefined) return;
  escaped = error;
  CALL.exit = 'uncaught';
  CALL.ended();
});

async function attempt(call, row, ms) {
  const ended = new Promise((resolve) => { CALL.ended = () => resolve(ENDED); }); // process.exit(), or an error that nothing caught
  const how = {}; // later: it gave a promise, and what it did is what that came to; drawn: what it gave was read in turn
  try {
    const { given, run } = call(row);
    let value = run();
    if (value && typeof value.then === 'function') {
      how.later = true;
      value = await withTimeout(Promise.race([value, ended]), ms);
      if (value === TIMEOUT) return { k: 'timeout' };
    }
    how.drawn = inTurn(value);
    const read = how.drawn && await withTimeout(Promise.race([readInTurn(value, how.drawn), ended]), ms);
    if (read === TIMEOUT) return { k: 'timeout' };
    return { k: 'ok', r: read && read !== ENDED ? read : recipe(value), ...how, ...left(given) };
  } catch (error) {
    return { ...raised(error), ...how };
  }
}

async function settled() {
  // What a call left going comes to its end here, as far as it works with files: an error in it is this call's.
  const stop = now() + 50;
  for (let turns = 0; turns < 3 || (now() < stop && process.getActiveResourcesInfo().some((name) => name.startsWith('FSReq'))); turns++) {
    await new Promise((resolve) => { setImmediate(resolve); });
  }
}

async function callOnce(call, row, ms) {
  const touched = HOST.touches;
  begin();
  let outcome = await attempt(call, row, ms);
  await settled();
  if (CALL.exit === 'uncaught') outcome = { ...raised(escaped), k: 'uncaught' };
  else if (CALL.exit !== undefined) outcome = { k: 'exit', code: CALL.exit };
  // A call that used a stand-in, or reached for another machine, tells nothing about the code: the host program's
  // own module, or the other machine, would have answered.
  const lacks = [...CALL.lacks.values()];
  const machines = lacks.filter(([kind]) => kind === 'machine').map(([, name]) => name);
  if (machines.length) return { k: 'host', network: machines.findLast(Boolean) ?? '' };
  if (HOST.touches !== touched) {
    const { module: name, types, member } = HOST.last;
    return { k: 'host', module: name, types, member };
  }
  if (CALL.told.length) outcome.ran = { told: CALL.told };
  if (lacks.length) Object.assign(outcome, { lacks, asked: lacks }); // what it went without (lacks.py)
  return outcome;
}

function importError(error) {
  if (CALL.exit !== undefined && CALL.exit !== 'uncaught') {
    return { kind: 'import', code: 'LLMPROOF_EXIT', detail: `it ends the process as it loads (${error?.message})` };
  }
  const used = HOST.thrown.get(error);
  if (used) {
    const what = used.member === 'default' ? used.module : `${used.module}.${used.member}`;
    return {
      kind: 'import', code: 'LLMPROOF_HOST_AT_LOAD',
      detail: `it uses ${what} as it loads, and only the program that runs this code provides ${used.module}`,
    };
  }
  try {
    return {
      kind: 'import', code: typeof error?.code === 'string' ? error.code : null,
      detail: `${error?.name ?? 'Error'}: ${error?.message ?? error}\n${error?.stack ?? ''}`.slice(0, 3000),
    };
  } catch {
    return { kind: 'import', code: null, detail: 'it threw something that cannot be read as it loads' };
  }
}

// ------------------------------------------------------------------ main

function write(file, record, flag = 'w') {
  // One record: how long it is, then its JSON, compressed (jsengine._records). Windows' own antivirus takes up to 16 seconds over
  // 10 KB of the same as text, each time the file opens. The simplest functions Node has write it: its others find their way
  // through what stands in for them.
  const number = real.openSync(file, flag);
  const body = deflate(JSON.stringify(record));
  const size = Buffer.alloc(4);
  size.writeUInt32LE(body.length);
  const bytes = Buffer.concat([size, body]);
  for (let at = 0; at < bytes.length;) at += real.writeSync(number, bytes, at);
  real.closeSync(number);
}

async function main(jobPath) {
  const job = JSON.parse(real.readFileSync(jobPath, 'utf8'));
  const result = { error: null, done: false };
  const save = () => write(job.out, result);
  const leave = guard(job.guard);
  process.argv.length = 2; // your code is given no arguments, and none of llmproof's
  let mod;
  try {
    mod = await import(pathToFileURL(job.file).href);
    await settled();
    loaded();
  } catch (error) {
    result.error = importError(error);
    save();
    return leave;
  }
  if (job.mode === 'discover') {
    const source = real.readFileSync(job.source ?? job.file, 'utf8');
    result.callables = discover(mod, source, layout(job.file, source), job.file);
    if (job.types) {
      result.types = typesNamed(job.source, result.callables.flatMap(({ params, generics, typed, overloads: more }) => [
        params, generics, typed, ...more.flatMap((one) => [one.params, one.generics])]));
    }
    save();
    return leave;
  }
  result.targets = {};
  for (const spec of job.targets) {
    const entry = { status: 'ran' };
    result.targets[spec.key] = entry;
    let call;
    try {
      call = resolveTarget(mod, spec.name, spec.kind);
    } catch (error) {
      Object.assign(entry, { status: 'skipped', reason: String(error?.message ?? error) });
      continue;
    }
    let nondeterministic = false;
    let unsteady = false; // what it leaves in its arguments, where what it gives is the same each time
    const varies = new Set(); // and what its errors hold that is something else each time, by name
    const stopAt = Date.now() + (spec.budget ?? 15) * 1000;
    for (const i of spec.todo) {
      if (Date.now() > stopAt) break; // the rest stay unrun, not failed
      // Each call is written down before it runs and again with what it did: a call that never
      // returns is the last one without an outcome, and every earlier outcome survives it.
      write(job.progress, { key: spec.key, i }, 'a');
      const outcome = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
      if (i < (spec.repeat ?? 0) && !nondeterministic) {
        const again = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
        const [once, twice] = [outcome, again].map(({ m, e, msg, ...rest }) => [JSON.stringify([rest, e?.inst ? 0 : e]), JSON.stringify(m)]);
        unlike(outcome.e, again.e).forEach((name) => varies.add(name));
        nondeterministic = once[0] !== twice[0];
        unsteady ||= once[1] !== twice[1];
      }
      write(job.progress, { key: spec.key, i, outcome, nondeterministic, unsteady, varies: [...varies] }, 'a');
    }
    save();
  }
  result.done = true;
  save();
  return leave;
}

const leave = await main(process.argv[2]);
leave(0); // don't wait for timers or sockets the code under test left behind
