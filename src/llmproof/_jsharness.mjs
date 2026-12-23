// llmproof's harness for JavaScript and TypeScript. It runs in your project's own Node (22.18 or
// later, which runs TypeScript by removing its types, or by transforming the TypeScript that has no
// JavaScript under it: enums, namespaces and parameter properties).
//
//   node --import llmproof-resolve.mjs llmproof_harness.mjs JOB.json
//
// "discover" imports one module and says where each function it exports sits in the file. "run"
// calls the changed functions on the inputs llmproof planned, and records what each call did.
// Values travel as JSON recipes, so no text is ever turned into code. Only Node's own modules are
// used, connections to other machines are refused, and every call is written down before it runs,
// so a call that never returns can be told apart from the ones that did. llmproof-resolve.mjs
// (_jsresolve.mjs) resolves imports the way TypeScript writes them, and stands in for a package only
// the program that runs the code provides; a call that used a stand-in is recorded as just that.

import dgram from 'node:dgram';
import dns from 'node:dns';
import { appendFileSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import module from 'node:module';
import net from 'node:net';
import { fileURLToPath, pathToFileURL } from 'node:url';

const TIMEOUT = Symbol('timeout');
const LIMIT = 200; // items kept from a long array, map, set or object
const ENGINE_ERROR = /is not a function|is not iterable|Cannot read propert|Cannot set propert|is not defined|is not a constructor|Maximum call stack|Invalid array length|Cannot convert|Cannot destructure|of undefined|of null/;

// ------------------------------------------------------------------ the network

function isLocal(host) {
  if (host === undefined || host === null) return true; // Node's default host is this machine
  const name = String(host).replace(/^\[|\]$/g, '').toLowerCase();
  if (name === '' || name === 'localhost') return true;
  if (net.isIPv4(name)) return name.startsWith('127.');
  if (net.isIPv6(name)) return name === '::1' || /^::ffff:127\./.test(name);
  return false; // a name only DNS can answer, even 127.example.com
}

// Each time the code reached for another machine: refused here, or sent to the run's proxy. A call that did tells
// nothing about the code, since the other machine would have answered it (see callOnce).
const NETWORK = { uses: 0, last: '' };

function reached(host) {
  NETWORK.uses += 1;
  if (host !== undefined && host !== null && host !== '') NETWORK.last = String(host); // a name found stays found
}

function blocked(what, host) {
  reached(host);
  return Object.assign(new Error(`llmproof blocked a network ${what} ${host}`), { code: 'ECONNREFUSED' });
}

function proxies() {
  // Where the run's proxy listens (HTTP_PROXY and the like), as host:port: whatever goes there is for another machine.
  const found = new Set();
  for (const name of ['HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy']) {
    try {
      const url = new URL(process.env[name]);
      const port = url.port || (url.protocol === 'https:' ? '443' : '80');
      const host = url.hostname.replace(/^\[|\]$/g, '');
      for (const alias of host === '127.0.0.1' || host === 'localhost' ? ['127.0.0.1', 'localhost'] : [host]) {
        found.add(`${alias}:${port}`);
      }
    } catch {
      // not set, or no URL
    }
  }
  return found;
}

function hostOf(target) {
  // The machine a URL, its text or a Request names, or undefined.
  try {
    if (typeof target === 'string' || target instanceof URL) return new URL(target).hostname;
    if (target && typeof target.url === 'string') return new URL(target.url).hostname;
  } catch {
    // no URL: Node says why when the request is made
  }
  return undefined;
}

function requestHost(args) {
  // The machine http.request(url?, options?, callback?) is for: the options' host first, as Node reads them.
  const [first, second] = args;
  const options = [second, first].find((item) => item && typeof item === 'object' && !(item instanceof URL));
  if (options && (options.hostname || options.host)) return options.hostname || options.host;
  if (typeof first === 'string' || first instanceof URL) return hostOf(first);
  return 'localhost'; // Node's default
}

function blockNetwork() {
  const proxy = proxies();
  const connect = net.Socket.prototype.connect;
  net.Socket.prototype.connect = function (...args) {
    const first = Array.isArray(args[0]) ? args[0][0] : args[0]; // Node passes its own calls as [options, callback]
    let host;
    let path;
    let port;
    if (first && typeof first === 'object') ({ host, path, port } = first);
    else if (typeof first === 'string' && !/^\d+$/.test(first)) path = first; // a local socket file or pipe
    else [port, host] = [first, typeof args[1] === 'string' ? args[1] : undefined];
    if (path === undefined && !isLocal(host)) throw blocked('connection to', host);
    if (path === undefined && proxy.has(`${host ?? 'localhost'}:${port}`)) reached(''); // for a machine it doesn't name
    return connect.apply(this, args); // through the run's proxy too: llmproof's own listener refuses it at once
  };
  const fetchFirst = globalThis.fetch;
  if (typeof fetchFirst === 'function') {
    globalThis.fetch = function fetch(input, init) {
      const host = hostOf(input);
      if (host !== undefined && !isLocal(host)) {
        return Promise.reject(Object.assign(new TypeError('fetch failed'), { cause: blocked('request to', host) }));
      }
      return fetchFirst.call(this, input, init);
    };
  }
  for (const library of [http, https]) {
    for (const method of ['request', 'get']) {
      const first = library[method];
      library[method] = function (...args) {
        const host = requestHost(args);
        if (!isLocal(host)) throw blocked('request to', host);
        return first.apply(this, args);
      };
    }
  }
  const lookup = dns.lookup;
  dns.lookup = function (host, ...rest) {
    if (isLocal(host)) return lookup.call(this, host, ...rest);
    const callback = rest.find((item) => typeof item === 'function');
    if (!callback) throw blocked('lookup of', host);
    process.nextTick(callback, blocked('lookup of', host));
    return {};
  };
  const lookupPromise = dns.promises.lookup;
  dns.promises.lookup = async function (host, ...rest) {
    if (!isLocal(host)) throw blocked('lookup of', host);
    return lookupPromise.call(this, host, ...rest);
  };
  const send = dgram.Socket.prototype.send;
  dgram.Socket.prototype.send = function (...args) {
    const address = args.slice(1).filter((item) => typeof item === 'string').pop();
    if (address !== undefined && !isLocal(address)) throw blocked('send to', address);
    return send.apply(this, args);
  };
  module.syncBuiltinESMExports(); // so that `import { get } from 'node:https'` gets these too, not only https.get
}

// ------------------------------------------------------------------ modules

// What llmproof-resolve.mjs shares: how often a stand-in was used, by which name, and the stand-ins themselves.
const HOST = globalThis[Symbol.for('llmproof.host')] ?? { touches: 0, last: null, stubs: new WeakSet(), thrown: new WeakMap() };

function registerSwaps(swaps) {
  // A swap serves another file's text for one module: the old version, or a planted bug.
  if (typeof module.registerHooks !== 'function') return;
  module.registerHooks({
    load(url, context, nextLoad) {
      const loaded = nextLoad(url, context);
      const swap = swaps[url];
      return swap === undefined ? loaded : { ...loaded, source: readFileSync(swap) };
    },
  });
}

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

function failure(error) {
  const name = error?.name ?? typeof error;
  const message = String(error?.message ?? error).slice(0, 500);
  const outcome = { k: 'raise', x: [String(name)], msg: message, engine: ENGINE_ERROR.test(message) };
  for (const line of String(error?.stack ?? '').split('\n').slice(1, 12)) {
    const match = line.trim().match(/(file:\/\/\/[^\s)]+?):(\d+):\d+\)?\s*$/);
    if (match) {
      outcome.at = [fileURLToPath(match[1]), Number(match[2])];
      break;
    }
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

function layout(file, source) {
  // The code Node runs for a module, and where each place in it sits in the file as written. Removing
  // types leaves every place where it was. Transforming them (--experimental-transform-types, for enums,
  // namespaces and parameter properties) rewrites the code, and its source map says where each place came from.
  const same = (at) => at;
  if (!/\.[cm]?ts$/.test(file) || typeof module.stripTypeScriptTypes !== 'function') return { code: source, at: same };
  if (process.features?.typescript !== 'transform') return { code: module.stripTypeScriptTypes(source), at: same };
  const full = module.stripTypeScriptTypes(source, { mode: 'transform', sourceMap: true });
  const marker = '\n//# sourceMappingURL=data:application/json;base64,';
  const cut = full.lastIndexOf(marker);
  if (cut < 0) return { code: full, at: () => -1 };
  const map = new module.SourceMap(JSON.parse(Buffer.from(full.slice(cut + marker.length), 'base64').toString('utf8')));
  const code = full.slice(0, cut);
  const made = lineStarts(code);
  const written = lineStarts(source);
  return {
    code,
    at(i) {
      let low = 0;
      let high = made.length - 1;
      while (low < high) {
        const mid = (low + high + 1) >> 1;
        if (made[mid] <= i) low = mid;
        else high = mid - 1;
      }
      const entry = map.findEntry(low, i - made[low]);
      if (entry.originalLine === undefined || entry.originalLine >= written.length) return -1;
      return written[entry.originalLine] + entry.originalColumn;
    },
  };
}

function isClass(fn) {
  return Function.prototype.toString.call(fn).startsWith('class');
}

function exported(mod) {
  const fromDefault = mod.default && typeof mod.default === 'object' ? mod.default : {}; // CommonJS: module.exports
  // a stand-in passed on is the host program's, not the module's own
  return Object.fromEntries(Object.entries({ ...fromDefault, ...mod }).filter(([, value]) => !HOST.stubs.has(value)));
}

function discover(mod, source, view) {
  const found = [];
  const seen = new Set();
  const add = (name, kind, fn, span) => {
    const text = Function.prototype.toString.call(fn);
    const at = span ? span[0] : view.code.indexOf(text);
    const length = span ? span[1] - span[0] : text.length;
    if (at < 0) return; // defined in another file (a re-export), or not plain source
    const from = view.at(at);
    if (from < 0) return;
    const to = Math.max(from, view.at(at + length - 1));
    const { params, returns } = signature(source, from, to - from + 1);
    found.push({
      name, kind, params, returns,
      start: lineOf(source, from), end: lineOf(source, to),
      async: fn.constructor?.name === 'AsyncFunction',
    });
  };
  for (const [name, value] of Object.entries(exported(mod))) {
    if (typeof value !== 'function' || seen.has(value)) continue;
    seen.add(value);
    if (!isClass(value)) {
      add(name, 'function', value);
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

async function attempt(call, row, ms) {
  try {
    let value = call(row);
    if (value && typeof value.then === 'function') {
      value = await withTimeout(value, ms);
      if (value === TIMEOUT) return { k: 'timeout' };
    }
    return { k: 'ok', r: recipe(value) };
  } catch (error) {
    try {
      return failure(error);
    } catch {
      return { k: 'raise', x: ['Error'], msg: '', engine: false }; // what was thrown can't even be read (a stand-in)
    }
  }
}

async function callOnce(call, row, ms) {
  // A call that used a stand-in, or reached for another machine, tells nothing about the code: the host program's
  // own module, or the other machine, would have answered.
  const touched = HOST.touches;
  const uses = NETWORK.uses;
  NETWORK.last = '';
  const outcome = await attempt(call, row, ms);
  if (NETWORK.uses !== uses) return { k: 'host', network: NETWORK.last };
  if (HOST.touches === touched) return outcome;
  const { module: name, types, member } = HOST.last;
  return { k: 'host', module: name, types, member };
}

function importError(error) {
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

async function main(jobPath) {
  const job = JSON.parse(readFileSync(jobPath, 'utf8'));
  const result = { error: null };
  const save = () => writeFileSync(job.out, JSON.stringify(result));
  if (job.no_network !== false) blockNetwork();
  registerSwaps(Object.fromEntries(Object.entries(job.swaps ?? {}).map(([file, swap]) => [pathToFileURL(file).href, swap])));
  process.chdir(job.sandbox);
  let mod;
  try {
    mod = await import(pathToFileURL(job.file).href);
  } catch (error) {
    result.error = importError(error);
    save();
    return;
  }
  if (job.mode === 'discover') {
    const source = readFileSync(job.file, 'utf8');
    result.callables = discover(mod, source, layout(job.file, source));
    save();
    return;
  }
  result.targets = {};
  for (const spec of job.targets) {
    const entry = { status: 'ran', outcomes: [], nondeterministic: false };
    result.targets[spec.key] = entry;
    let call;
    try {
      call = resolveTarget(mod, spec.name, spec.kind);
    } catch (error) {
      Object.assign(entry, { status: 'skipped', reason: String(error?.message ?? error) });
      continue;
    }
    entry.outcomes = Array(spec.inputs.length).fill(null);
    const stopAt = Date.now() + (spec.budget ?? 15) * 1000;
    for (let i = spec.start ?? 0; i < spec.inputs.length; i++) {
      if (Date.now() > stopAt) {
        Object.assign(entry, { stopped_at: i, budget_hit: true }); // the rest stay unrun, not failed
        break;
      }
      // Each call is written down before it runs and again with what it did: a call that never
      // returns is the last one without an outcome, and every earlier outcome survives it.
      appendFileSync(job.progress, `${JSON.stringify({ key: spec.key, i })}\n`);
      const outcome = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
      if (i < (spec.repeat ?? 0) && !entry.nondeterministic) {
        const again = await callOnce(call, spec.inputs[i], (spec.call_timeout ?? 2) * 1000);
        if (JSON.stringify(again) !== JSON.stringify(outcome)) entry.nondeterministic = true;
      }
      entry.outcomes[i] = outcome;
      appendFileSync(job.progress, `${JSON.stringify({ key: spec.key, i, outcome, nondeterministic: entry.nondeterministic })}\n`);
    }
    save();
  }
  save();
}

await main(process.argv[2]);
process.exit(0); // don't wait for timers or sockets the code under test left behind
