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
const LIMIT = 200; // items kept from a long array, map, set or object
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
  if (typeof value === 'function') return { fn: value.name || 'anonymous' };
  if (seen.has(value)) return { cyc: 1 };
  if (depth > 6) return { deep: 1 };
  seen.add(value);
  try {
    const inner = (item) => recipe(item, depth + 1, seen);
    if (Array.isArray(value)) return { a: value.slice(0, LIMIT).map(inner) };
    if (value instanceof Date) return { d: Number.isNaN(value.getTime()) ? 'Invalid Date' : value.toISOString() };
    if (value instanceof Map) return { m: [...value].slice(0, LIMIT).map(([name, item]) => [inner(name), inner(item)]) };
    if (value instanceof Set) return { s: [...value].slice(0, LIMIT).map(inner) };
    if (value instanceof Error) return { err: [value.name, String(value.message)] };
    if (ArrayBuffer.isView(value)) return { ta: [value.constructor.name, Array.from(value).slice(0, LIMIT).map(Number)] };
    const entries = Object.keys(value).slice(0, LIMIT).map((name) => {
      try {
        return [name, inner(value[name])];
      } catch (error) {
        return [name, { err: [error?.name ?? 'Error', String(error?.message ?? error)] }];
      }
    });
    const proto = Object.getPrototypeOf(value);
    if (proto === Object.prototype || proto === null) return { o: entries };
    return { inst: [proto?.constructor?.name ?? 'Object', entries] };
  } finally {
    seen.delete(value);
  }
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
  return outcome;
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
  // The parameter list and return type of the function whose text starts at ``at``, as written
  // (with its TypeScript types), and where its parameter list starts.
  const text = source.slice(at, at + length);
  const arrow = text.match(/^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>/);
  if (arrow) return { params: arrow[1], returns: '' };
  let i = 0;
  let depth = 0; // inside <...> type parameters
  for (; i < text.length; i++) {
    const c = text[i];
    if (c === '<') depth++;
    else if (c === '>' && depth) depth--;
    else if (c === '(' && !depth) break;
  }
  const close = matching(text, i);
  if (close < 0) return { params: '', returns: '' };
  const rest = text.slice(close + 1);
  const returns = rest.match(/^\s*:\s*([^{=]*?)\s*(?:=>|\{)/);
  return { params: text.slice(i + 1, close), returns: returns ? returns[1] : '' };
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
    const { params, returns } = signature(source, from, to - from + 1);
    found.push({
      name, kind, params, returns,
      start: lineOf(source, from), end: lineOf(source, to),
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
  const exports = exported(mod);
  const [owner, ...rest] = name.split('.');
  const top = exports[owner];
  if (typeof top !== 'function') throw new Error(`${owner} is not an exported function`);
  if (kind === 'function') return (row) => top(...row.args.map(build));
  if (kind === 'class') return (row) => new top(...row.args.map(build));
  const member = rest[rest.length - 1];
  if (kind === 'static') return (row) => top[member](...row.args.map(build));
  return (row) => new top(...(row.self ?? []).map(build))[member](...row.args.map(build));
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
  const how = {}; // later: it gave a promise, and what it did is what that came to
  try {
    let value = call(row);
    if (value && typeof value.then === 'function') {
      how.later = true;
      value = await withTimeout(Promise.race([value, ended]), ms);
      if (value === TIMEOUT) return { k: 'timeout' };
    }
    return { k: 'ok', r: recipe(value), ...how };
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
    const stopAt = Date.now() + (spec.budget ?? 15) * 1000;
    for (let i = spec.start ?? 0; i < spec.inputs.length; i++) {
      if (Date.now() > stopAt) {
        Object.assign(entry, { stopped_at: i, budget_hit: true }); // the rest stay unrun, not failed
        break;
      }
      // Each call is written down before it runs and again with what it did: a call that never
      // returns is the last one without an outcome, and every earlier outcome survives it.
      write(job.progress, { key: spec.key, i }, 'a');
      const outcome = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
      if (i < (spec.repeat ?? 0) && !nondeterministic) {
        const again = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
        if (JSON.stringify(again) !== JSON.stringify(outcome)) nondeterministic = true;
      }
      write(job.progress, { key: spec.key, i, outcome, nondeterministic }, 'a');
    }
    save();
  }
  result.done = true;
  save();
  return leave;
}

const leave = await main(process.argv[2]);
leave(0); // don't wait for timers or sockets the code under test left behind
