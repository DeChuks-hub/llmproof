// What the JavaScript llmproof calls may do to your machine: nothing that lasts.
//
// llmproof calls your functions on inputs it makes up, so a `saveUsers([])`, a `git push` or a `DELETE FROM users` would
// really be carried out. With this file in place:
// - your code finds your project's files where they are, and changes copies of them (FILES): the next call starts from
//   your files as they are. A file whose name says it holds secrets (.env, a key) isn't there for it, unless git keeps it.
//   The old version runs in the same place, and finds each file the change touched as the old commit has it;
// - no program starts (PROGRAMS): each ends at once, as if it had done what it was asked, and what it was asked is noted;
// - nothing that runs on your machine already is reached (REACH): a connection to it is refused as if nothing listened there,
//   and a signal reaches your code's own process alone. A server your code starts itself answers, on this machine only.
//
// llmproof's harness (_jsharness.mjs) puts all this in place before it loads your code, and so does the copy of this file beside
// the tests llmproof writes, which each of them imports first. It stops what code does by accident, and is no security boundary: a
// package's native code (a .node file) that opens files or connections itself gets past it. The harness also runs with Node's own
// permission model on, which refuses any write outside llmproof's temporary folder, and any program.
//
// It uses only Node's own modules, and nothing in it turns text into code.

import childProcess from 'node:child_process';
import dgram from 'node:dgram';
import dns from 'node:dns';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import module from 'node:module';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { PassThrough, Readable } from 'node:stream';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { promisify, types } from 'node:util';
import { isMainThread } from 'node:worker_threads';

export const real = { ...fs, promises: { ...fs.promises } }; // Node's own, whatever stands in for them later
const WINDOWS = process.platform === 'win32';
const SAME_CASE = WINDOWS || process.platform === 'darwin'; // systems that ignore case in a file's name
const LARGEST = 20 * 1024 * 1024; // bytes of a file, or of a folder's files together, that are copied
const PID = 4194305; // a process that never started: Linux numbers none higher than 4194304
// Names that say a file holds secrets, as _files.py has them, and those of modules, which hold code whatever they are called
const PRIVATE = /(?:^|\/)(?:\.env[^/]*|\.netrc|\.pypirc|\.npmrc|\.git-credentials|id_[a-z0-9]+|[^/]*\.(?:pem|key|p12|pfx|jks|keystore)|[^/]*(?:credential|secret)[^/]*|\.(?:ssh|aws|azure|gnupg|kube|docker)\/.*)$/i;
const MODULES = /\.(?:[cm]?[jt]sx?|node|wasm|vue|svelte)$/i;

// ------------------------------------------------------------------ what a call did, and went without

export const CALL = {
  told: [], // the programs it asked for, as text
  lacks: new Map(), // what it went without: "kind name" -> [kind, name]
  ends: 0, // how each program it asks for ends: 0, it did what it was asked; 1, it failed; null, it isn't installed
  said: '', // and what each says
  exit: undefined, // the code your code ended the process with, or 'uncaught' for an error nothing caught: nothing after it counts
  ended: () => {}, // called as it does
};

export function lack(kind, name) {
  if (CALL.exit === undefined) CALL.lacks.set(`${kind} ${name}`, [kind, name]);
}

const MADE = new Map(); // what each error of llmproof's making says -> what your code went without there: [kind, name]

function refused(error, kind, name) {
  // An error for what llmproof keeps from your code, which may meet it again later, or hand it on in one of its own.
  lack(kind, name);
  MADE.set(error.message, [kind, name]);
  return error;
}

export function lackOf(error) {
  // What an error came of the want of, if llmproof made it, or one it came from; undefined for any other.
  for (let [one, depth] = [error, 0]; one && depth < 5; [one, depth] = [one.cause, depth + 1]) {
    for (const [said, lacks] of MADE) if (String(one.message).includes(said)) return lacks;
  }
  return undefined;
}

// ------------------------------------------------------------------ your files

const FILES = {
  root: '', // your project's folder, in full
  copies: '', // llmproof's folder for copies
  shared: new Set(), // the files git keeps whose names say they hold secrets, from the project's folder
  old: new Map(), // for the old version: what the change touched -> [its path, where the old one is, or null for none]
  withheld: new Set(), // and what the old commit has there that llmproof has no copy of
  first: new Map(), // what loading your code changed, which each call starts from
  firstUnlinked: new Set(), // and the links of yours it took away (unlinked)
  moved: new Map(), // what this call has: a path -> [the path, where what is there now is, or null for nothing]
  opened: new Map(), // the files it opened: their numbers -> their paths
  number: 0,
  prefix: '', // what this Node puts before the folder mkdir gives back
  folders: new Map(), // a folder -> the same with each link on its way followed
  unlinked: new Set(), // the links of yours that this call took away, or put something else in the place of
  sockets: new Set(), // where the sockets are that your code made at a path
};

const key = (full) => (SAME_CASE ? full.toLowerCase() : full);
const inside = (full, folder) => key(full) === key(folder) || key(full).startsWith(key(folder.endsWith(path.sep) ? folder : folder + path.sep));

function asText(given) {
  // The path your code gives, as text, or undefined for what is none (a file that is open already, or a mistake Node names).
  if (typeof given === 'string') return given.includes('\0') ? undefined : given;
  if (types.isUint8Array(given)) return Buffer.from(given.buffer, given.byteOffset, given.byteLength).toString();
  if (given instanceof URL && given.protocol === 'file:') {
    try {
      return fileURLToPath(given);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

function fullPath(text) {
  const full = path.resolve(text);
  return WINDOWS && full.startsWith('\\\\?\\') && /^[a-z]:\\/i.test(full.slice(4)) ? full.slice(4) : full;
}

function follow(full, itself = false) {
  // A path with each link of yours on its way followed, as the system does. itself: not one that the path itself is.
  const folder = path.dirname(full);
  if (folder === full || isDevice(full)) return full;
  for (const link of FILES.unlinked) if (inside(full, link)) return full;
  const found = path.join(followed(folder), path.basename(full));
  return !itself && seen(found, true)?.isSymbolicLink() ? followed(found) : found;
}

function seen(place, itself = false) {
  // What the system says of what is at a place, or undefined for nothing: below a file too, which some systems call an error of its own.
  // itself: of a link, not of what it leads to.
  try {
    return (itself ? real.lstatSync : real.statSync)(place, { throwIfNoEntry: false });
  } catch (error) {
    if (error.code !== 'ENOTDIR') throw error;
    return undefined;
  }
}

function followed(folder) {
  let found = FILES.folders.get(folder);
  if (found === undefined) {
    try {
      found = real.realpathSync(folder);
    } catch {
      const above = path.dirname(folder);
      return above === folder ? folder : path.join(followed(above), path.basename(folder)); // it isn't there, for now
    }
    FILES.folders.set(folder, found);
  }
  return found;
}

const isDevice = (full) => (WINDOWS ? /^\\\\[.?]\\/.test(full) || /(?:^|\\)(?:nul|con|aux|prn|conin\$|conout\$|(?:com|lpt)\d)$/i.test(full)
  : /^\/(?:dev|proc|sys)\//.test(full) && !full.startsWith('/dev/shm/'));
const passes = (full) => inside(full, FILES.copies) || isDevice(full); // llmproof's own, and no files of yours

function isKept(full) {
  // Whether a file holds secrets, as far as its name says, and git doesn't keep it.
  for (const base of [FILES.root, os.homedir()]) {
    if (!inside(full, base) || key(full) === key(base)) continue;
    const rel = path.relative(base, full).split(path.sep).join('/');
    return PRIVATE.test(rel) && !MODULES.test(rel) && !rel.includes('node_modules/') && !FILES.shared.has(SAME_CASE ? rel.toLowerCase() : rel);
  }
  return false;
}

function fresh(full) {
  // A new place in llmproof's folder, for something of this name.
  FILES.number += 1;
  const folder = path.join(FILES.copies, String(CALLS.number), String(FILES.number));
  real.mkdirSync(folder, { recursive: true });
  return path.join(folder, path.basename(full) || 'root');
}

function nowhere(full) {
  // A place with nothing at it, in no folder.
  FILES.number += 1;
  return path.join(FILES.copies, String(CALLS.number), `none-${FILES.number}`, path.basename(full) || 'none');
}

function missing(full) {
  // A place with nothing at it for a path that has nothing: below a file where that is, which has errors of its own.
  let above = path.dirname(full);
  while (kindOf(at(above)) === '' && path.dirname(above) !== above) above = path.dirname(above);
  return ['', 'folder'].includes(kindOf(at(above))) ? nowhere(full) : path.join(emptyFile(above), path.relative(above, full));
}

function at(full) {
  // Where what is at this path is now: a copy, the old version's file, or your own.
  if (passes(full)) return full;
  const held = nearest(FILES.moved, full) ?? nearest(FILES.old, full); // the call's own changes came last
  if (held) {
    if (held[1] !== null) return path.join(held[1], path.relative(held[0], full));
    if (FILES.withheld.has(key(full))) lack('kept file', shown(full));
    return nowhere(full);
  }
  if (!isKept(full)) return full;
  if (real.existsSync(full)) lack('kept file', shown(full));
  return nowhere(full);
}

function nearest(held, full) {
  // What is held of a path, or of the nearest folder it is in: [the path, where what is there is, or null for nothing].
  for (let here = full; held.size; here = path.dirname(here)) {
    const found = held.get(key(here));
    if (found || path.dirname(here) === here) return found;
  }
  return undefined;
}

function kindOf(place) {
  // What is at a place: 'file', 'folder', 'other', or '' for nothing.
  const found = seen(place);
  return !found ? '' : found.isFile() ? 'file' : found.isDirectory() ? 'folder' : 'other';
}

const there = (full) => seen(at(full), true) !== undefined;

function changes(folder) {
  // What the call, or the old version, has otherwise directly in a folder: its name -> [the name, where it is, or null for nothing].
  const found = new Map();
  for (const [name, held] of [...FILES.old, ...FILES.moved]) {
    if (key(path.dirname(held[0])) === key(folder) && name !== key(folder)) found.set(name, [path.basename(held[0]), held[1]]);
  }
  return found;
}

function listing(full) {
  // What is directly in a folder now, as entries of Node's own.
  const place = at(full);
  const found = real.readdirSync(place, { withFileTypes: true }).filter((entry) => place !== full || !isKept(path.join(full, entry.name)));
  const otherwise = changes(full);
  if (!otherwise.size) return found;
  const names = new Map(found.map((entry) => [key(path.join(full, entry.name)), entry]));
  for (const [name, [called, where]] of otherwise) {
    const entry = where === null ? undefined
      : real.readdirSync(path.dirname(where), { withFileTypes: true }).find((one) => one.name === path.basename(where));
    if (entry) names.set(name, Object.assign(entry, { name: names.get(name)?.name ?? called }));
    else names.delete(name);
  }
  const order = WINDOWS ? (a, b) => (a.name.toUpperCase() < b.name.toUpperCase() ? -1 : 1) // as Windows keeps them
    : (a, b) => Buffer.compare(Buffer.from(a.name), Buffer.from(b.name)); // as Node sorts them elsewhere
  return [...names.values()].sort(order);
}

function isAsItWas(full) {
  // Whether what is directly in a folder of yours is what your code would find there itself.
  return at(full) === full && !changes(full).size && !real.readdirSync(full).some((name) => isKept(path.join(full, name)));
}

function listed(full, text, options) {
  // What readdir gives for a folder as it is now, and, where it is asked to, all in it: a folder at a time, in the order Node has them.
  const { withFileTypes: typed, recursive, encoding } = typeof options === 'string' ? { encoding: options } : options ?? {};
  const found = [];
  for (const rels = ['']; rels.length;) {
    const rel = rels.shift();
    for (const entry of listing(path.join(full, rel))) {
      const name = rel ? path.join(rel, entry.name) : entry.name; // Node 24 on Windows joins '' and 'conf' as '.\\conf'
      if (recursive && kindOf(at(follow(path.join(full, name)))) === 'folder') rels.push(name);
      const called = encoding === 'buffer' ? Buffer.from(typed ? entry.name : name) : typed ? entry.name : name;
      found.push(typed ? inFolder(Object.assign(entry, { name: called }), rel ? path.join(text, rel) : text) : called);
    }
  }
  return found;
}

function inFolder(entry, folder) {
  // A folder's entry, said to be in the folder your code named.
  entry.parentPath = folder;
  if ('path' in entry) Object.defineProperty(entry, 'path', { value: folder, configurable: true, writable: true });
  return entry;
}

function copyOne(from, to) {
  // Copy a file as it is, with the time it was last changed.
  real.copyFileSync(from, to);
  const { atimeMs, mtimeMs, mode } = real.statSync(from);
  if (mode & 0o200) real.utimesSync(to, atimeMs / 1000, mtimeMs / 1000);
}

function gather(full, place, budget = { left: LARGEST }) {
  // Copy a folder as it is now, with all that is in it.
  real.mkdirSync(place, { recursive: true });
  for (const entry of listing(full)) {
    const [from, to] = [path.join(full, entry.name), path.join(place, entry.name)];
    if (entry.isSymbolicLink()) lack('link', shown(from)); // Node's permission model lets nobody make another
    if (entry.isDirectory()) gather(from, to, budget);
    if (!entry.isFile()) continue;
    budget.left -= 1000 + real.statSync(at(from)).size;
    if (budget.left < 0) throw tooLarge(full);
    copyOne(at(from), to);
  }
}

function tooLarge(full) {
  return refused(Object.assign(new Error(`EACCES: llmproof copies no more than 20 MB for a call to change, open '${full}'`),
    { errno: -4092, code: 'EACCES', syscall: 'open', path: full }), 'large file', shown(full));
}

function shown(full) {
  // A path alike on every machine: from your project's folder, where it is in it.
  for (const [folder, stands] of [[FILES.root, ''], [os.homedir(), '~/']]) {
    if (inside(full, folder)) return stands + path.relative(folder, full).split(path.sep).join('/') || '.';
  }
  return full;
}

function own(full, anew = false) {
  // Where this call may change what is at this path: its own copy, made now if need be. A path with nothing at it gets a place of
  // its own too, unless its folder isn't there. anew: a file is about to be written from its start, so nothing of it is copied.
  if (isDevice(full)) return fresh('device'); // written to for nothing
  const place = at(full);
  const kind = kindOf(place);
  if ((kind && (isOwn(place) || FILES.sockets.has(place))) || passes(full)) return place;
  if (!kind && kindOf(at(path.dirname(full))) !== 'folder') return missing(full);
  const made = newPlace(full);
  if (kind === 'folder') {
    gather(full, made);
  } else if (kind) {
    const { size, mode } = real.statSync(place);
    if (kind === 'other' || (anew && mode & 0o200)) real.writeFileSync(made, '', { mode });
    else if (size > LARGEST) throw tooLarge(full);
    else copyOne(place, made);
  }
  has(full, made);
  return made;
}

const isOwn = (place) => inside(place, path.join(FILES.copies, String(CALLS.number)));

function newPlace(full) {
  // Where something new at a path is to be: in its folder, where that is a copy of this call's, or in a place of its own.
  const folder = at(path.dirname(full));
  return isOwn(folder) && kindOf(folder) === 'folder' ? path.join(folder, path.basename(full)) : fresh(full);
}

function has(full, place) {
  // What is at a path now is at this place, or nothing is (null).
  for (const name of [...FILES.moved.keys()]) if (inside(name, key(full))) FILES.moved.delete(name);
  const folder = at(path.dirname(full));
  const here = path.join(folder, path.basename(full));
  if (isOwn(folder) && (place === null || place === here)) {
    if (place === null) real.rmSync(here, { recursive: true, force: true });
  } else {
    FILES.moved.set(key(full), [full, place]);
  }
}

class Spot {
  // A path your code gives a function, and where what the function is to work on is.
  constructor(given, text, itself = false) {
    const full = text === '' ? '' : fullPath(text);
    this.given = given;
    this.text = text;
    this.full = text === '' ? '' : follow(full, itself);
    this.said = WINDOWS ? full : text; // how the system's own errors name it
    this.place = text === '' ? nowhere('') : this.full;
  }

  to(place) {
    this.place = place;
    return this;
  }

  get argument() {
    return this.place === this.full && FILES.folder === FILES.here ? this.given : this.place; // your own words, where they do
  }
}

function spotOf(given, itself) {
  const text = asText(given);
  return text === undefined ? undefined : new Spot(given, text, itself);
}

function named(error, spots) {
  // An error with each path as your code gave it, not where llmproof keeps it.
  if (!error || typeof error !== 'object') return error;
  for (const spot of spots) {
    const place = spot?.file ?? spot?.place;
    if (!spot || place === spot.said) continue;
    const said = /^ERR_FS_/.test(error.code) || error.syscall === 'mkdtemp' ? spot.text : spot.said;
    for (const part of ['message', 'stack', 'path', 'dest']) {
      if (typeof error[part] !== 'string' || !error[part].includes(place)) continue;
      error[part] = error[part].split(`\\\\?\\${place}`).join(`\\\\?\\${spot.full}`).split(place).join(said);
    }
  }
  return error;
}

function instead(function_, args, spots) {
  // The function on these arguments, with the errors it raises named so.
  try {
    return function_(...args);
  } catch (error) {
    throw named(error, spots);
  }
}

// The functions that do what they do where a path leads: 'look' at it, 'list' it, 'change' it, or write it 'anew'
const ONE_PATH = {
  access: 'look', stat: 'look', lstat: 'look', statfs: 'look', readFile: 'look', readlink: 'look', readdir: 'list', opendir: 'list',
  watch: 'look', openAsBlob: 'look', watchFile: 'look', unwatchFile: 'look', open: 'open', writeFile: 'anew', appendFile: 'change',
  truncate: 'change', chmod: 'change', chown: 'change', lchown: 'change', lchmod: 'change', utimes: 'change', lutimes: 'change',
};
const { O_WRONLY, O_RDWR, O_CREAT, O_TRUNC, O_APPEND, O_EXCL } = fs.constants;

const ITSELF = new Set(['lstat', 'readlink', 'lchown', 'lchmod', 'lutimes']); // these don't follow a link

function placeFor(name, how, given, rest) {
  // Where a function of ONE_PATH is to do what it does; or undefined where your code gave it no path.
  const spot = spotOf(given, ITSELF.has(name));
  if (!spot || spot.text === '') return spot;
  const { full } = spot;
  let does = how;
  if (how === 'open' || how === 'anew') {
    const flag = how === 'anew' ? rest[1]?.flag ?? 'w' : typeof rest[0] === 'function' ? 'r' : rest[0] ?? 'r';
    const [writes, whole] = typeof flag === 'number' ? [flag & (O_WRONLY | O_RDWR | O_CREAT | O_TRUNC | O_APPEND), (flag & O_TRUNC) && !(flag & O_EXCL)]
      : [!/^rs?$/.test(flag), /^w\+?$/.test(flag)];
    does = !writes ? 'look' : whole ? 'anew' : 'change';
  } else if (name === 'access' && rest[0] & fs.constants.W_OK) {
    does = there(full) ? 'change' : 'look';
  }
  if (how === 'anew' || name === 'appendFile') unflushed(rest);
  if (does === 'look' || does === 'list') return spot.to(at(full));
  return spot.to(kindOf(at(full)) === 'folder' ? emptyFolder(full) : own(full, does === 'anew')); // Node says what it can't do to one
}

function unflushed(rest) {
  // Nothing is to be on the disk for good, and Node's permission model refuses to see to it.
  if (rest[1]?.flush !== undefined && typeof rest[1].flush === 'boolean') rest[1] = { ...rest[1], flush: false };
}

function finished(name, value, spot, rest) {
  // What such a function gives, with your paths in it.
  if (name === 'open') noteOpened(value, spot);
  return name === 'opendir' && spot ? opened(value, spot, rest[0]) : value;
}

function opened(folder, spot, options) {
  // What opendir gives, with what is in the folder now.
  if (!folder || isAsItWas(spot.full)) return folder;
  const left = listed(spot.full, spot.text, { ...options, withFileTypes: true });
  const { read } = folder;
  Object.defineProperty(folder, 'path', { value: spot.text, configurable: true });
  folder.readSync = () => left.shift() ?? null;
  folder.read = (done) => (typeof done === 'function' ? read.call(folder, (error) => done(error, error ? undefined : left.shift() ?? null))
    : read.call(folder).then(() => left.shift() ?? null));
  folder.entries = async function* () {
    try {
      while (left.length) yield left.shift();
    } finally {
      await folder.close();
    }
  };
  folder[Symbol.asyncIterator] = folder.entries;
  return folder;
}

// ---- files your code has open, which Node's permission model lets it change only through their paths

function noteOpened(value, spot) {
  const number = typeof value === 'number' ? value : value?.fd;
  if (Number.isInteger(number) && spot) FILES.opened.set(number, spot.full);
  if (value && typeof value === 'object') byHandle(Object.getPrototypeOf(value));
}

const BY_NUMBER = { fchmod: 'chmod', fchown: 'chown', futimes: 'utimes' };

function byHandle(prototype) {
  // FileHandle's own, once one is seen.
  for (const name of ['chmod', 'chown', 'utimes', 'sync', 'datasync']) {
    const original = prototype[name];
    if (typeof original !== 'function' || original.byLlmproof) continue;
    prototype[name] = likeIt(async function (...args) {
      const full = FILES.opened.get(this.fd);
      if (this.fd < 0 || full === undefined) return original.apply(this, args); // it is closed, and Node says so
      return fs.promises[name] ? fs.promises[name](full, ...args) : undefined; // a copy needn't be on the disk for good
    }, original);
    prototype[name].byLlmproof = true;
  }
}

function standInForOpened() {
  const checked = (name, number) => {
    // What Node says of a number of no open file, or of none
    try {
      real.fstatSync(number);
    } catch (error) {
      for (const part of ['message', 'stack', 'syscall']) if (error[part]) error[part] = error[part].replace('fstat', name);
      throw error;
    }
  };
  const all = {
    ...Object.fromEntries(['fsync', 'fdatasync'].map((name) => [name, (number) => checked(name, number)])),
    ...Object.fromEntries(Object.entries(BY_NUMBER).map(([name, does]) => [name, (number, ...args) => {
      checked(name, number);
      if (FILES.opened.has(number)) fs[`${does}Sync`](FILES.opened.get(number), ...args);
    }])),
  };
  for (const [name, does] of Object.entries(all)) standIn(name, does);
}

// ---- the functions that take a path away, make one, or have two of them, each as it is done at once (Sync)

const AT_ONCE = {
  realpath(given, options) {
    // Node follows the path itself, a part at a time, and names the first that isn't there.
    const spot = spotOf(given);
    if (spot.text !== '') spot.to(at(spot.full));
    try {
      return realOf(spot, real.realpathSync(spot.argument, options));
    } catch (error) {
      if (spot.place === spot.full || typeof error?.path !== 'string') throw error;
      let gone = spot.full;
      while (kindOf(at(path.dirname(gone))) === '' && path.dirname(gone) !== gone) gone = path.dirname(gone);
      throw named(error, [{ place: error.path, said: gone, full: gone }]);
    }
  },
  unlink(given) {
    const spot = spotOf(given, true);
    const kind = kindNow(spot);
    spot.to(kind === 'folder' ? emptyFolder(spot.full) : kind === 'link' ? emptyFile(spot.full) : kind ? own(spot.full) : missing(spot.full));
    instead(real.unlinkSync, [spot.place], [spot]);
    if (kind === 'link') FILES.unlinked.add(spot.full);
    has(spot.full, null);
  },
  rmdir(given, options) {
    const spot = spotOf(given, true);
    const kind = kindNow(spot);
    spot.to(kind === 'folder' ? emptyFolder(spot.full) : kind ? own(spot.full) : missing(spot.full));
    if (kind === 'folder' && listing(spot.full).length) real.writeFileSync(path.join(spot.place, 'one'), '');
    instead(real.rmdirSync, [spot.place, options], [spot]);
    has(spot.full, null);
  },
  rm(given, options) {
    const spot = spotOf(given, true);
    const kind = kindNow(spot);
    spot.to(kind === 'folder' ? emptyFolder(spot.full) : kind === 'link' ? emptyFile(spot.full) : kind ? own(spot.full, true) : missing(spot.full));
    instead(real.rmSync, [spot.place, options], [spot]);
    if (kind === 'link') FILES.unlinked.add(spot.full);
    if (kind) has(spot.full, null);
  },
  mkdir(given, options) {
    const spot = spotOf(given);
    const deep = Boolean(options && typeof options === 'object' && options.recursive);
    const kind = kindNow(spot);
    if (kind === 'folder' && deep) return undefined;
    const added = [];
    let above = path.dirname(spot.full);
    for (; deep && !kind && kindOf(at(above)) === '' && path.dirname(above) !== above; above = path.dirname(above)) added.unshift(above);
    const over = kindOf(at(above));
    if (over === 'folder') {
      for (const folder of added) {
        const place = newPlace(folder);
        real.mkdirSync(place);
        has(folder, place);
      }
    }
    if (kind) spot.to(kind === 'folder' ? emptyFolder(spot.full) : emptyFile(spot.full));
    else if (over === 'folder') spot.to(newPlace(spot.full));
    else spot.to(over ? path.join(emptyFile(above), path.relative(above, spot.full)) : missing(spot.full));
    instead(real.mkdirSync, options === undefined || options === null ? [spot.place] : [spot.place, options], [spot]);
    has(spot.full, spot.place);
    return deep ? firstMade(spot, added[0] ?? spot.full) : undefined;
  },
  mkdtemp(prefix, options) {
    const spot = spotOf(prefix);
    const whole = fullPath(spot.text || '.');
    const [folder, stem] = spot.text === '' || /[\\/]$/.test(spot.text) ? [followed(whole), ''] : [followed(path.dirname(whole)), path.basename(whole)];
    spot.to((kindOf(at(folder)) === 'folder' ? newPlace(path.join(folder, 'x')) : missing(path.join(folder, 'x'))).slice(0, -1) + stem);
    const made = instead(real.mkdtempSync, [spot.place, 'utf8'], [spot]);
    has(path.join(folder, stem + made.slice(-6)), made);
    const given = spot.text + made.slice(-6);
    return options === 'buffer' || options?.encoding === 'buffer' ? Buffer.from(given) : given;
  },
  rename(from, to) {
    const [old, next] = [spotOf(from, true), spotOf(to, true)];
    const [was, before] = [kindNow(old), kindNow(next)];
    if (was === 'link') { // no link can be made: what it leads to is there in its place
      const leads = at(follow(old.full));
      FILES.unlinked.add(old.full);
      has(old.full, null);
      return has(next.full, leads);
    }
    old.to(was ? own(old.full) : missing(old.full));
    if (key(next.full) !== key(old.full) && inside(next.full, old.full)) next.to(path.join(old.place, path.relative(old.full, next.full)));
    else next.to(before === 'file' ? own(next.full, true) : own(next.full));
    instead(real.renameSync, [old.place, next.place], [old, next]);
    if (key(old.full) !== key(next.full)) has(old.full, null);
    has(next.full, next.place);
  },
  copyFile(from, to, mode) {
    const [old, next] = [spotOf(from), spotOf(to)];
    old.to(at(old.full));
    next.to(own(next.full, !(mode & fs.constants.COPYFILE_EXCL) && kindNow(next) === 'file' && kindNow(old) === 'file'));
    return instead(real.copyFileSync, [old.place, next.place, mode], [old, next]);
  },
  link(from, to) {
    const [old, next] = [spotOf(from), spotOf(to)];
    old.to(kindNow(old) ? own(old.full) : missing(old.full));
    next.to(own(next.full));
    return instead(real.linkSync, [old.place, next.place], [old, next]);
  },
  symlink(target, given) {
    // Node's permission model lets no code make a link, as Windows lets few programs.
    const spot = spotOf(given);
    lack('link', shown(spot.full));
    throw Object.assign(new Error(`EPERM: operation not permitted, symlink '${asText(target)}' -> '${spot.said}'`),
      { errno: WINDOWS ? -4048 : -1, code: 'EPERM', syscall: 'symlink', path: asText(target), dest: spot.said });
  },
};

function firstMade(spot, full) {
  // The first folder that mkdir made, as Node gives it back: in full on Windows, and else as much of the path your code gave as leads there.
  if (WINDOWS) return FILES.prefix + full;
  for (let part = spot.text; ; part = path.dirname(part)) {
    if (key(follow(fullPath(part))) === key(full)) return part;
    if (path.dirname(part) === part) return full;
  }
}

function kindNow(spot) {
  // What is at a path now, 'link' for one that the path itself is.
  if (spot.text === '') return '';
  const found = seen(at(spot.full), true);
  return !found ? '' : found.isSymbolicLink() ? 'link' : kindOf(at(spot.full));
}

const realOf = (spot, found) => (spot.place === spot.full ? found : typeof found === 'string' ? spot.full : Buffer.from(spot.full));

function realpathNative(given, options) {
  // As the system follows it, at once.
  if (asText(given) === undefined || passes(fullPath(asText(given)))) return real.realpathSync.native(given, options);
  const spot = spotOf(given);
  if (spot.text !== '') spot.to(at(spot.full));
  return realOf(spot, instead(real.realpathSync.native, [spot.argument, options], [spot]));
}

function emptyFolder(full) {
  const place = fresh(full);
  real.mkdirSync(place);
  return place;
}

function emptyFile(full) {
  const place = fresh(full);
  real.writeFileSync(place, '');
  return place;
}

function copyAll(does, from, to, options) {
  // fs.cp, by the function that does it at once or later: with the folders it needs, and your paths for your filter.
  const [old, next] = [spotOf(from), spotOf(to)];
  const kind = kindNow(old);
  old.to(kind ? at(old.full) : missing(old.full));
  if (kind === 'folder' && !passes(old.full)) gather(old.full, old.to(fresh(old.full)).place);
  if (inside(next.full, old.full)) {
    next.to(path.join(old.place, path.relative(old.full, next.full))); // onto itself, or into itself: Node refuses
  } else {
    if (kind && kindOf(at(path.dirname(next.full))) === '') AT_ONCE.mkdir(path.dirname(next.full), { recursive: true });
    next.to(own(next.full));
  }
  const filter = options?.filter;
  if (typeof filter === 'function') {
    const yours = (place, spot) => (place === spot.place ? spot.text : path.join(spot.text, path.relative(spot.place, place)));
    options = { ...options, filter: (one, other) => filter(yours(one, old), yours(other, next)) };
  }
  return instead(does, [old.place, next.place, options], [old, next]);
}

const later = (function_) => (...args) => { process.nextTick(function_, ...args); };

function likeIt(made, original) {
  // What stands in for a function of Node's has its name, and what else it has.
  for (const name of Reflect.ownKeys(original)) {
    if (name === 'prototype' || name === 'arguments' || name === 'caller') continue;
    Object.defineProperty(made, name, { ...Object.getOwnPropertyDescriptor(original, name), configurable: true });
  }
  return made;
}

function standIn(name, once) {
  // A function that does at once what each of Node's three of this name does (nameSync, name, promises.name).
  if (real[`${name}Sync`]) fs[`${name}Sync`] = likeIt(once, real[`${name}Sync`]);
  fs[name] = likeIt(calledBack(once, real[name]), real[name]);
  if (real.promises[name]) fs.promises[name] = likeIt(async (...args) => once(...args), real.promises[name]);
}

const calledBack = (once, original) => (...args) => {
  // What such a function gives at once, told to the last argument later.
  const done = args.pop();
  if (typeof done !== 'function') return original(...args, done); // Node says what is wrong with it
  let found;
  try {
    found = once(...args);
  } catch (error) {
    if (/^ERR_(?:INVALID_ARG|OUT_OF_RANGE)/.test(error?.code)) throw error;
    return later(done)(error);
  }
  return found === undefined ? later(done)(null) : later(done)(null, found);
};

const anew = (spot, options) => kindOf(at(spot.full)) === 'folder' && !passes(spot.full) && (options?.recursive || !isAsItWas(spot.full));

function standInForFiles() {
  const pathsOf = { rename: 2, copyFile: 2, link: 2, symlink: 2 };
  for (const [name, how] of Object.entries(ONE_PATH)) {
    const atOnce = (original) => (given, ...rest) => {
      const spot = placeFor(name, how, given, rest);
      if (!spot) return original(given, ...rest);
      if (name === 'readdir' && anew(spot, rest[0])) return listed(spot.full, spot.text, rest[0]);
      return finished(name, instead(original, [spot.argument, ...rest], [spot]), spot, rest);
    };
    const byCallback = (original) => (given, ...rest) => {
      const done = rest[rest.length - 1];
      if (typeof done !== 'function' || ['watch', 'watchFile', 'unwatchFile'].includes(name)) return atOnce(original)(given, ...rest);
      let spot;
      try {
        spot = placeFor(name, how, given, rest);
        if (spot && name === 'readdir' && anew(spot, rest[0])) return later(done)(null, listed(spot.full, spot.text, rest[0]));
      } catch (error) {
        return later(done)(error);
      }
      if (!spot) return original(given, ...rest);
      rest[rest.length - 1] = (error, ...found) => done(error && named(error, [spot]), ...found.map((value) => finished(name, value, spot, rest)));
      return instead(original, [spot.argument, ...rest], [spot]);
    };
    if (real[`${name}Sync`]) fs[`${name}Sync`] = likeIt(atOnce(real[`${name}Sync`]), real[`${name}Sync`]);
    if (real[name]) fs[name] = likeIt(byCallback(real[name]), real[name]);
    const promised = real.promises[name];
    if (promised) {
      fs.promises[name] = likeIt(name === 'watch' ? atOnce(promised) : async (given, ...rest) => {
        const spot = placeFor(name, how, given, rest);
        if (!spot) return promised(given, ...rest);
        if (name === 'readdir' && anew(spot, rest[0])) return listed(spot.full, spot.text, rest[0]);
        try {
          return finished(name, await promised(spot.argument, ...rest), spot, rest);
        } catch (error) {
          throw named(error, [spot]);
        }
      }, promised);
    }
  }
  for (const [name, does] of Object.entries(AT_ONCE)) {
    const original = real[`${name}Sync`];
    standIn(name, (...args) => {
      const paths = args.slice(0, pathsOf[name] ?? 1);
      if (paths.some((given) => asText(given) === undefined)) return original(...args); // Node says what is wrong with it
      if (paths.every((given) => passes(fullPath(asText(given))))) return original(...args); // llmproof's own
      return does(...args);
    });
  }
  fs.realpathSync.native = likeIt(realpathNative, real.realpathSync.native);
  fs.realpath.native = likeIt(calledBack(realpathNative, real.realpath.native), real.realpath.native);
  fs.promises.realpath = likeIt(async (...args) => realpathNative(...args), real.promises.realpath);
  const cp = (original) => (from, to, ...rest) => (asText(from) === undefined || asText(to) === undefined ? original(from, to, ...rest)
    : copyAll(original, from, to, ...rest));
  fs.cpSync = likeIt(cp(real.cpSync), real.cpSync);
  fs.promises.cp = likeIt(async (...args) => cp(real.promises.cp)(...args), real.promises.cp);
  fs.cp = likeIt((...args) => {
    const done = args.pop();
    if (typeof done !== 'function') return real.cp(...args, done);
    fs.promises.cp(...args).then(() => done(null), done);
    return undefined;
  }, real.cp);
  if (real.mkdtempDisposableSync) {
    const disposable = (made, remove) => ({ path: made, remove, [Symbol.dispose]: remove });
    fs.mkdtempDisposableSync = likeIt((...args) => {
      const made = fs.mkdtempSync(...args);
      return disposable(made, () => fs.rmSync(made, { recursive: true, force: true }));
    }, real.mkdtempDisposableSync);
    fs.promises.mkdtempDisposable = likeIt(async (...args) => {
      const made = await fs.promises.mkdtemp(...args);
      const remove = () => fs.promises.rm(made, { recursive: true, force: true });
      return { path: made, remove, [Symbol.asyncDispose]: remove };
    }, real.promises.mkdtempDisposable);
  }
  fs.existsSync = likeIt((given) => {
    try {
      const text = asText(given);
      return text === undefined ? real.existsSync(given) : text !== '' && real.existsSync(at(follow(fullPath(text))));
    } catch {
      return false;
    }
  }, real.existsSync);
  fs.exists = likeIt((given, done) => (typeof done === 'function' ? later(done)(fs.existsSync(given)) : real.exists(given, done)), real.exists);
  Object.defineProperty(fs.exists, promisify.custom, { value: async (given) => fs.existsSync(given), configurable: true });
  standInForOpened();
}

// ---- the folder your code runs in, which may be one that only this call has

function standInForFolder() {
  const { cwd, chdir } = process;
  FILES.here = FILES.folder = cwd();
  process.cwd = likeIt(() => FILES.folder, cwd);
  if (!isMainThread) return; // a worker can't change it, and says so
  process.chdir = likeIt((folder) => {
    if (typeof folder !== 'string') return chdir(folder);
    const spot = new Spot(folder, folder);
    const place = folder === '' ? spot.place : at(spot.full);
    try {
      chdir(place);
    } catch (error) {
      const [ours, given] = [`'${FILES.here}' -> '${place}'`, `'${FILES.folder}' -> '${folder}'`];
      for (const part of ['message', 'stack']) error[part] = error[part].split(ours).join(given);
      throw Object.assign(error, { path: FILES.folder, dest: folder });
    }
    FILES.here = cwd();
    FILES.folder = place === spot.full ? FILES.here : spot.full;
    return undefined;
  }, chdir);
}

// ---- databases, whose files SQLite opens itself: it is given this call's own copies of them

const BESIDE = ['-journal', '-wal', '-shm']; // what SQLite keeps beside a database, under its name
// The parts of a statement: a comment, its end, one that opens another file by its name, and anything else, a quoted text as a whole
const SQL = /--[^\n]*|\/\*[^]*?\*\/|;|\b(attach(?:\s+database)?|vacuum(?:\s+(?:\w+|"[^"]*"))?\s+into)\b(\s*)('(?:[^']|'')*'|"(?:[^"]|"")*")?(\s*\|\|)?|'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|\w+|[^]/gi;

function databaseSpot(given, uris = true) {
  // Where SQLite is to open a database of yours, with the name to give it for that (file); undefined for one it keeps in memory.
  // uris: whether it reads 'file:app.db?mode=ro' as one.
  const said = given instanceof URL ? given.href : asText(given);
  if (said === undefined) return undefined;
  const [, uri, query = ''] = (uris && said.match(/^file:(?:\/\/[^/?#]*)?([^?#]*)(?:\?([^#]*))?/)) || [];
  let name = uri ?? said;
  try {
    name = uri === undefined ? said : decodeURIComponent(WINDOWS ? uri.replace(/^\/(?=[a-z]:)/i, '') : uri);
  } catch {
    // SQLite takes it as it is written
  }
  if (name === '' || name === ':memory:' || /(?:^|&)(?:mode=memory|vfs=memdb)(?:&|$)/.test(query)) return undefined;
  const spot = new Spot(given, name);
  if (passes(spot.full)) return undefined;
  const place = at(spot.full);
  const kind = kindOf(place);
  const large = kind === 'file' && !isOwn(place) && real.statSync(place).size > LARGEST;
  if (large && !uris) throw tooLarge(spot.full);
  if (large) lack('large file', shown(spot.full)); // read where it is, and SQLite changes nothing there
  spot.to(large ? place : kind === 'folder' ? emptyFolder(spot.full) : ownDatabase(spot.full));
  const how = [query, large ? 'immutable=1' : ''].filter(Boolean).join('&');
  spot.said = said; // SQLite's errors name it as your code does
  spot.file = uri === undefined && !large ? spot.place : `${pathToFileURL(spot.place).href}${how && `?${how}`}`;
  return spot;
}

function ownDatabase(full) {
  // This call's own copy of a database, with what SQLite keeps beside it: what was written last may be there still.
  const place = own(full);
  for (const end of BESIDE) {
    const beside = at(full + end);
    if (beside === place + end) continue;
    if (end !== '-shm' && kindOf(beside) === 'file') copyOne(beside, place + end);
    has(full + end, place + end);
  }
  return place;
}

function openingOwn(sql, spots) {
  // A statement with each file it opens (ATTACH 'other.db', VACUUM INTO 'copy.db') led to this call's own copy.
  if (typeof sql !== 'string' || !/\b(?:attach|vacuum)\b/i.test(sql)) return sql;
  let starts = true;
  return sql.replace(SQL, (part, does, space, quoted, joined, start) => {
    if (/^(?:\s|--|\/\*)/.test(part)) return part;
    const first = starts;
    starts = part === ';';
    if (!does || !first) return part;
    if (!quoted || joined) {
      const [statement] = sql.slice(start, start + 60).split(/[\n;]/);
      throw refused(Object.assign(new Error(`unable to open database: llmproof can't tell which, before it is opened: ${statement}`),
        { code: 'ERR_SQLITE_ERROR', errcode: 14 }), 'attached', statement);
    }
    const spot = databaseSpot(quoted.slice(1, -1).replaceAll(quoted[0].repeat(2), quoted[0]));
    if (!spot) return part;
    spots.push(spot);
    return `${does}${space}'${spot.file.replaceAll("'", "''")}'`;
  });
}

function yourPath(place) {
  // Your path for what this call has at a place.
  for (const [full, where] of FILES.moved.values()) if (place && where && inside(place, where)) return path.join(full, path.relative(where, place));
  return place;
}

// What an argument of such code is: a database's name, a statement, a folder it keeps, or the options of a picture
const database = (uris) => (given, spots) => {
  const spot = databaseSpot(given, uris);
  if (spot) spots.push(spot);
  return spot ? spot.file : given;
};
const [uri, file] = [database(true), database(false)];
const sql = (given, spots) => openingOwn(given, spots);
const folder = (given, spots) => {
  const spot = nativeSpot(given);
  if (!spot || passes(spot.full)) return given;
  spots.push(spot.to(own(spot.full)));
  return spot.place;
};
const nativeSpot = (given) => {
  const spot = spotOf(given);
  return spot && Object.assign(spot, { said: spot.text }); // its errors name a path as your code does
};
const picture = (options, spots, depth = 4) => {
  // Each file they name, at any depth: those it reads, and the one it writes (fileOut). Yours stay as you gave them.
  if (!options || typeof options !== 'object' || ArrayBuffer.isView(options) || !depth) return options;
  if (Array.isArray(options)) return options.map((one) => picture(one, spots, depth - 1));
  const given = Object.create(options);
  for (const [name, value] of Object.entries(options)) {
    const spot = (name === 'file' || name === 'fileOut') && value ? nativeSpot(value) : undefined;
    if (spot) spots.push(spot.to(name === 'file' ? at(spot.full) : own(spot.full, true)));
    const found = spot ? spot.argument : picture(value, spots, depth - 1);
    if (found !== value) given[name] = found;
  }
  return given;
};

function leading(original, kinds) {
  // A function or a class whose arguments of these kinds name files: each is led to this call's own copy, and errors name yours.
  const leads = (args, does) => {
    const spots = [];
    const given = args.map((value, i) => kinds[i]?.(value, spots) ?? value);
    const last = given.length - 1;
    const done = given[last];
    if (typeof done === 'function' && !kinds[last]) given[last] = function (error, ...found) { return done.call(this, named(error, spots), ...found); };
    const found = instead(does, given, spots);
    return types.isPromise(found) ? found.catch((error) => { throw named(error, spots); }) : found;
  };
  const stands = new Proxy(original, {
    apply: (target, self, args) => leads(args, (...given) => Reflect.apply(target, self, given)),
    construct: (target, args, made) => leads(args, (...given) => Reflect.construct(target, given, made === stands ? target : made)),
  });
  const { prototype } = original;
  if (prototype && Object.hasOwn(prototype, 'constructor')) {
    Object.defineProperty(prototype, 'constructor', { ...Object.getOwnPropertyDescriptor(prototype, 'constructor'), value: stands });
  }
  return stands;
}

function leadAll(library, functions) {
  // Each function of a library, and each method of its classes ('Database.exec'), that opens files itself.
  for (const [name, kinds] of Object.entries(functions)) {
    const [class_, method] = name.split('.');
    const holder = method ? library[class_]?.prototype : library;
    if (typeof holder?.[method ?? class_] === 'function') holder[method ?? class_] = leading(holder[method ?? class_], kinds);
  }
}

function standInForDatabases() {
  const { emitWarning } = process;
  process.emitWarning = () => {}; // older Nodes warn of this module as it loads, and your code may never ask for it
  const sqlite = process.getBuiltinModule('node:sqlite');
  process.emitWarning = emitWarning;
  if (!sqlite) return;
  leadAll(sqlite, { 'DatabaseSync.exec': [sql], 'DatabaseSync.prepare': [sql], DatabaseSync: [uri], backup: [undefined, uri] });
  const { location } = sqlite.DatabaseSync.prototype;
  if (location) sqlite.DatabaseSync.prototype.location = likeIt(function (...args) { return yourPath(location.apply(this, args)); }, location);
}

// ---- packages with native code, which opens files itself, or reaches past Node what runs on your machine

const NONE = undefined;
// By the file it is in, from its package's name: its functions that open files, or what it reaches, which none of them may
const NATIVE = [
  [/better[-_]sqlite3/, { 'Database.exec': [sql], 'Database.prepare': [sql], 'Database.backup': [NONE, NONE, file], Database: [file] }],
  [/(?:^|\/)node_sqlite3\.node$/, { 'Database.exec': [sql], Database: [uri], Statement: [NONE, sql], Backup: [NONE, file] }],
  [/^@?libsql\//, { databaseOpen: [file], databaseExecSync: [NONE, sql], databaseExecAsync: [NONE, sql], databasePrepareSync: [NONE, sql],
    databasePrepareAsync: [NONE, sql] }],
  [/^(?:classic-level|leveldown|rocksdb|@nxtedition\/rocksdb)\//, { db_open: [NONE, folder], destroy_db: [folder], repair_db: [folder] }],
  [/(?:^|\/)sharp[^/]*\.node$/, { pipeline: [picture], metadata: [picture], stats: [picture] }],
  [/query_engine[^/]*\.node$/, "the database that Prisma's engine opens"],
  [/^(?:zeromq|node-rdkafka|@confluentinc\/kafka-javascript|odbc|msnodesqlv8|ibm_db|oracledb|libpq)\//, 'the service that a package connects to by itself'],
  [/(?:^|\/)(?:pty|conpty|conpty_console_list)\.node$/, 'a terminal'],
  [/^(?:keytar|@github\/keytar|@napi-rs\/keyring)/, 'your password store'],
  [/^(?:@serialport\/|usb\/|node-hid\/|i2c-bus\/|spi-device\/)/, 'a device'],
  [/^(?:robotjs|@hurdlegames\/robotjs|@nut-tree|uiohook-napi|node-screenshots|@napi-rs\/clipboard)/, 'the screen, the keyboard or the clipboard'],
  [/^(?:koffi|@koromix\/koffi|ffi-napi|ffi-rs|@yuuang\/ffi-rs)/, 'a library of your system'],
];

function refuseAll(library, what) {
  const refuse = () => { throw refused(new Error(`llmproof doesn't let a check reach ${what}`), 'device', what); };
  for (const name of Object.keys(library)) {
    if (typeof library[name] === 'function') library[name] = new Proxy(library[name], { apply: refuse, construct: refuse });
  }
}

function standInForNativeCode() {
  const { dlopen } = process;
  process.dlopen = likeIt((module_, given, ...rest) => {
    const found = dlopen.call(process, module_, given, ...rest);
    const name = String(given).replaceAll('\\', '/').split('/node_modules/').at(-1);
    const [, does] = NATIVE.find(([pattern]) => pattern.test(name)) ?? [];
    if (typeof does === 'string') refuseAll(module_.exports, does);
    else if (does) leadAll(module_.exports, does);
    return found;
  }, dlopen);
}

// ---- the old version's files

function asItWas(base, touched) {
  // Put each file the change touched back as the old commit has it. base: a copy of that commit.
  const kept = [];
  for (const rel of [...touched].sort()) {
    const [full, then] = [path.join(FILES.root, rel), path.join(base, rel)];
    if (real.lstatSync(then, { throwIfNoEntry: false })) kept.push([full, then]);
    else FILES.old.set(key(full), [full, null]);
  }
  for (const [added] of [...FILES.old.values()]) { // a folder of nothing but what the change added wasn't there
    for (let folder = path.dirname(added); folder !== FILES.root && inside(folder, FILES.root); folder = path.dirname(folder)) {
      if (FILES.old.has(key(folder)) || kindOf(path.join(base, path.relative(FILES.root, folder))) === 'folder' || !allNew(folder)) break;
      FILES.old.set(key(folder), [folder, null]);
    }
  }
  for (let [full, then] of kept) {
    while (kindOf(path.dirname(full)) !== 'folder') [full, then] = [path.dirname(full), path.dirname(then)]; // its folder went with it
    FILES.old.set(key(full), [full, then]);
  }
}

function standInForModules(base) {
  // The old version's modules, each where it was: its imports lead where they led in the old commit, and what the change touched has
  // its old text. What git doesn't keep (what your build made, say) is found as it is now.
  const [roots, bases] = [FILES.root, base].map((folder) => [pathToFileURL(folder + path.sep).href, folder]);
  const then = (url) => (url?.startsWith(roots[0]) && !url.includes('/node_modules/') ? bases[0] + url.slice(roots[0].length) : url);
  const now = (text) => String(text).split(bases[0]).join(roots[0]).split(bases[1]).join(roots[1]);
  const fileOf = (url) => (url.startsWith(roots[0]) ? fileURLToPath(url.replace(/[?#].*$/, '')) : undefined);
  module.registerHooks({
    resolve(specifier, context, nextResolve) {
      const given = { ...context }; // Node's own changes with each step
      let asked = then(specifier);
      if (asked === specifier && context.parentURL === then(context.parentURL)) return nextResolve(specifier, context);
      if (context.conditions?.includes?.('require') && /^\.\.?(?:\/|$)/.test(specifier)) { // require looks from the module, wherever that is
        asked = fileURLToPath(new URL(specifier.replace(/%/g, '%25'), then(context.parentURL)));
      }
      let first;
      try {
        const found = nextResolve(asked, { ...given, parentURL: then(given.parentURL) });
        return { ...found, url: now(found.url) };
      } catch (error) {
        first = error;
      }
      try {
        const found = nextResolve(specifier, given);
        const file = fileOf(found.url);
        if (file === undefined || nearest(FILES.old, file)?.[1] !== null) return found;
      } catch {
        // nor is it there now
      }
      const named = (text) => now(asked === then(specifier) ? text : text.split(asked).join(specifier));
      for (const part of ['message', 'stack', 'url', 'path']) if (typeof first?.[part] === 'string') first[part] = named(first[part]);
      if (Array.isArray(first?.requireStack)) first.requireStack = first.requireStack.map(now);
      throw first;
    },
    load(url, context, nextLoad) {
      const file = fileOf(url);
      const held = file === undefined ? undefined : nearest(FILES.old, file);
      return held?.[1] ? nextLoad(pathToFileURL(path.join(held[1], path.relative(held[0], file))).href, context) : nextLoad(url, context);
    },
  });
}

function allNew(folder) {
  const entries = real.readdirSync(folder, { withFileTypes: true });
  return entries.length <= 1000 && entries.every((entry) => {
    const full = path.join(folder, entry.name);
    return FILES.old.get(key(full))?.[1] === null || (entry.isDirectory() && allNew(full));
  });
}

// ------------------------------------------------------------------ programs

function asCommand(program, args) {
  // A command as text, each word as a shell would read it.
  const word = (text) => (/^[\w@%+=:,./\\-]+$/.test(text) ? text : `'${text.replace(/'/g, `'"'"'`)}'`);
  const name = key(program) === key(process.execPath) ? 'node' : program;
  return [name, ...args].map((part) => word(inPlace(String(part)))).join(' ');
}

function inPlace(text) {
  // A word of a command, alike on every machine: a path into your project from there.
  for (const [folder, stands] of [[FILES.root, ''], [os.tmpdir(), '<temp>/'], [os.homedir(), '~/']]) {
    for (const form of new Set([folder, folder.split(path.sep).join('/')])) {
      if (form.length < 4) continue;
      const found = SAME_CASE ? text.toLowerCase().indexOf(form.toLowerCase()) : text.indexOf(form);
      if (found < 0 || /[\w.-]/.test(text[found + form.length] ?? '')) continue;
      const rest = text.slice(found + form.length).replace(/^[\\/]/, '').replace(/\\/g, '/');
      text = text.slice(0, found) + (stands + rest || '.');
    }
  }
  return text;
}

function tell(command, options) {
  if (CALL.exit !== undefined) return;
  const from = inPlace(folderOf(options));
  const given = options?.input === undefined || options.input === null ? '' : ` <<< ${inPlace(String(options.input)).slice(0, 1000)}`;
  if (CALL.told.length < 1000) CALL.told.push(`${from === '.' ? '' : `cd ${from} && `}${command}${given}`.slice(0, 2000));
}

const folderOf = (options) => (options?.cwd === undefined || options.cwd === null ? process.cwd() : fullPath(asText(options.cwd) ?? '.'));
const isOptions = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const isProgram = (value) => typeof value === 'string' && value !== '' && !value.includes('\0');
const isPiped = (options, number) => ['pipe', 'overlapped', undefined, null].includes(Array.isArray(options.stdio) ? options.stdio[number] : options.stdio);
const WRONG = 'error: made to fail by llmproof\n';

function askedFor(args) {
  // (args?, options?, callback?), as Node's functions take them after the program; or undefined for what Node refuses.
  const rest = [...args];
  const none = (value) => value === undefined || value === null;
  const list = Array.isArray(rest[0]) || none(rest[0]) ? rest.shift() ?? [] : [];
  const options = isOptions(rest[0]) || none(rest[0]) ? rest.shift() ?? {} : {};
  const done = typeof rest[0] === 'function' || none(rest[0]) ? rest.shift() ?? undefined : undefined;
  return rest.length ? undefined : { list: list.map(String), options, done };
}

function nameOf(program, shell) {
  // What a program is called: the first word of a command that a shell reads.
  const first = shell ? program.match(/^\s*(?:"([^"]+)"|'([^']+)'|(\S+))/) : null;
  return path.basename(first ? first[1] ?? first[2] ?? first[3] : program).replace(/\.(?:exe|cmd|bat)$/i, '');
}

function endOf(options) {
  // What a program that never started ends with, or undefined for one that isn't there.
  if (kindOf(at(follow(folderOf(options)))) !== 'folder') return undefined;
  if (CALL.ends === null) return options.shell ? (WINDOWS ? 1 : 127) : undefined;
  return CALL.ends;
}

function notFound(program, args, how = 'spawn') {
  return Object.assign(new Error(`${how} ${program} ENOENT`),
    { errno: WINDOWS ? -4058 : -2, code: 'ENOENT', syscall: `${how} ${program}`, path: program, spawnargs: args });
}

class NeverStarted extends EventEmitter {
  // What spawn, exec, execFile and fork give for a program that never started, which ends at once.
  constructor(program, args, options, { status, linked = false }) {
    super();
    const isThere = status !== undefined;
    Object.assign(this, { spawnfile: program, spawnargs: [program, ...args], pid: isThere ? PID : undefined, connected: linked,
      killed: false, exitCode: null, signalCode: null });
    const says = (text) => {
      const stream = Readable.from(text ? [Buffer.from(text)] : [], { objectMode: false });
      if (options.encoding && options.encoding !== 'buffer') stream.setEncoding(options.encoding);
      return stream;
    };
    this.stdin = isPiped(options, 0) ? new PassThrough() : null;
    this.stdout = isPiped(options, 1) ? says(status === 0 ? CALL.said : '') : null;
    this.stderr = isPiped(options, 2) ? says(status ? WRONG : '') : null;
    this.stdio = [this.stdin, this.stdout, this.stderr];
    const { told } = CALL;
    const mine = told.length - 1;
    let written = '';
    this.stdin?.on('data', (chunk) => { // what your code writes there is part of what it asks for
      if (isThere && !written) told[mine] += ' <<< ';
      if (isThere && written.length < 1000) told[mine] += inPlace(String(chunk)).slice(0, 1000);
      written += chunk;
    });
    process.nextTick(() => {
      if (isThere) this.emit('spawn');
      setImmediate(() => this.ends(isThere ? status : notFound(program, args).errno));
    });
  }

  ends(status) {
    this.exitCode = status;
    if (this.connected) {
      this.connected = false;
      this.emit('disconnect');
    }
    if (status < 0) this.emit('error', notFound(this.spawnfile, this.spawnargs.slice(1)));
    else this.emit('exit', status, null);
    const open = [this.stdout, this.stderr].filter((stream) => stream && !stream.closed);
    let left = open.length;
    const close = () => {
      left -= 1;
      if (left <= 0) this.emit('close', status, null);
    };
    for (const stream of open) stream.once('close', close).resume();
    if (!open.length) close();
  }

  kill() {
    return false; // it has ended
  }

  send(message, ...rest) {
    const done = rest.find((item) => typeof item === 'function');
    if (done) process.nextTick(done, null);
    return true;
  }

  disconnect() {
    this.connected = false;
  }

  ref() {}

  unref() {}
}

function standInForPrograms() {
  Object.setPrototypeOf(NeverStarted.prototype, childProcess.ChildProcess.prototype);
  const starts = (program, list, options) => {
    // What one that is asked for ends with (endOf), once it is noted. What it would have said, or done, is missing from here on.
    const status = endOf(options);
    if (status === undefined) return undefined;
    const command = options.shell ? inPlace([program, ...list].join(' ')) : asCommand(program, list);
    tell(command, options);
    lack('answer', nameOf(program, options.shell));
    return status;
  };
  const before = { ...childProcess };
  const refused = (name, program, args) => (isProgram(program) ? askedFor(args) : undefined) ?? { wrong: () => before[name](program, ...args) };

  const spawnSync = (program, ...args) => {
    const { wrong, list, options } = refused('spawnSync', program, args);
    if (wrong) return wrong(); // Node says what is
    const status = starts(program, list, options);
    if (status === undefined) {
      return { error: notFound(program, list, 'spawnSync'), status: null, signal: null, output: null, pid: 0, stdout: undefined, stderr: undefined };
    }
    const make = (text, number) => (!isPiped(options, number) ? null : options.encoding && options.encoding !== 'buffer' ? text : Buffer.from(text));
    const [stdout, stderr] = [make(status ? '' : CALL.said, 1), make(status ? WRONG : '', 2)];
    return { pid: PID, output: [null, stdout, stderr], stdout, stderr, status, signal: null };
  };
  const checked = (command, program, args) => {
    // execFileSync and execSync: what it said, or an error where it failed.
    const { error, ...found } = spawnSync(program, ...args);
    if (error) throw Object.assign(error, found);
    if (found.status) throw Object.assign(new Error(`Command failed: ${command}\n${found.stderr ?? ''}`), found);
    return found.stdout;
  };
  const spawn = (program, ...args) => {
    const { wrong, list, options } = refused('spawn', program, args);
    return wrong ? wrong() : new NeverStarted(program, list, options, { status: starts(program, list, options) });
  };
  const execFile = (program, ...args) => {
    const { wrong, list, options, done } = refused('execFile', program, args);
    if (wrong) return wrong();
    const encoding = options.encoding === undefined ? 'utf8' : options.encoding;
    const child = new NeverStarted(program, list, {}, { status: starts(program, list, options) });
    const said = [[], []];
    child.stdout.on('data', (chunk) => said[0].push(chunk));
    child.stderr.on('data', (chunk) => said[1].push(chunk));
    if (!done) return child;
    const cmd = [program, ...list].join(' ');
    const ends = (make) => {
      const [stdout, stderr] = said.map((chunks) => (encoding && encoding !== 'buffer' ? Buffer.concat(chunks).toString(encoding) : Buffer.concat(chunks)));
      done(make(stderr), stdout, stderr);
    };
    child.once('error', (error) => ends(() => Object.assign(error, { cmd })));
    child.once('close', (code) => {
      if (code >= 0) {
        ends((stderr) => (code ? Object.assign(new Error(`Command failed: ${cmd}\n${stderr}`), { code, killed: false, signal: null, cmd }) : null));
      }
    });
    return child;
  };
  const made = {
    spawnSync, spawn, execFile,
    exec: (...args) => {
      const [command, first, second] = args;
      const [options, done] = isOptions(first) || first === undefined || first === null ? [first ?? {}, second] : [{}, first];
      if (!isProgram(command) || (done !== undefined && typeof done !== 'function')) return Reflect.apply(before.exec, childProcess, args);
      return execFile(command, [], { ...options, shell: true }, done);
    },
    execFileSync: (program, ...args) => checked([program, ...askedFor(args)?.list ?? []].join(' '), program, args),
    execSync: (command, options) => (isProgram(command) ? checked(command, command, [[], { ...options, shell: true }]) : before.execSync(command, options)),
    fork: (program, ...args) => {
      const file = asText(program);
      const { wrong, list, options } = refused('fork', file, args);
      if (wrong) return before.fork(program, ...args);
      const status = starts(process.execPath, [fullPath(file), ...list], { ...options, shell: false });
      return new NeverStarted(process.execPath, [file, ...list], { ...options, stdio: options.silent ? 'pipe' : options.stdio ?? 'inherit' }, { status, linked: true });
    },
  };
  for (const [name, function_] of Object.entries(made)) {
    childProcess[name] = likeIt(function_, before[name]);
    if (!before[name][promisify.custom]) continue;
    const promised = (...args) => { // util.promisify(exec) gives { stdout, stderr }
      let child;
      const found = new Promise((resolve, reject) => {
        child = function_(...args, (error, stdout, stderr) => (error ? reject(Object.assign(error, { stdout, stderr })) : resolve({ stdout, stderr })));
      });
      return Object.assign(found, { child });
    };
    Object.defineProperty(function_, promisify.custom, { configurable: true, value: promised });
  }
}

// ------------------------------------------------------------------ what runs on your machine already, and other machines

const REACH = {
  servers: new Set(), // those your code started: { server: a weak reference to it, port: the one it asked for }
  messages: new Set(), // the ports your code's own sockets take messages at
  proxies: new Set(), // the ports of llmproof's own proxy: whatever goes there is for another machine
};

export function isLocal(host) {
  if (host === undefined || host === null) return true; // Node's default host is this machine
  const name = String(host).replace(/^\[|\]$/g, '').toLowerCase();
  if (name === '' || name === 'localhost') return true;
  if (net.isIPv4(name)) return name.startsWith('127.') || Number(name.split('.').join('')) === 0;
  if (net.isIPv6(name)) return name === '::1' || name === '::' || /^::ffff:127\./.test(name);
  return false; // a name only DNS can answer, even 127.example.com
}

function yours(port, file) {
  // The port, or the file, where a server your code started itself listens, by the one it asked for; undefined for none.
  const full = file === undefined ? undefined : socketSpot(file)?.full;
  for (const held of REACH.servers) {
    const server = held.server.deref();
    const address = server?.listening ? server.address() : null;
    if (!server) REACH.servers.delete(held);
    else if (address === null) continue;
    else if (file !== undefined && (full === undefined ? address === file : held.full !== undefined && key(held.full) === key(full))) return held.place ?? file;
    else if (file === undefined && typeof address === 'object' && (address.port === port || held.port === port)) return address.port;
  }
  return undefined;
}

function socketSpot(file) {
  // The path of a socket, where that is a file: Windows has pipes of a name instead, and Linux names of its own that begin with \0.
  const spot = WINDOWS ? undefined : spotOf(file);
  return spot?.text && !passes(spot.full) ? spot : undefined;
}

function socketFor(spot) {
  // A place for a socket your code makes at a path, with a short name: the system makes it itself, and takes about a hundred characters.
  const wrong = kindNow(spot) ? ['EADDRINUSE', 'address already in use', process.platform === 'darwin' ? -48 : -98]
    : kindOf(at(path.dirname(spot.full))) !== 'folder' ? ['EACCES', 'permission denied', -13] : undefined; // as Node says it
  if (wrong) {
    const [code, says, errno] = wrong;
    throw Object.assign(new Error(`listen ${code}: ${says} ${spot.text}`), { code, errno, syscall: 'listen', address: spot.text, port: -1 });
  }
  const place = path.join(FILES.copies, `s${FILES.sockets.size}`);
  FILES.sockets.add(place);
  has(spot.full, place);
  return place;
}

function refusal(host, port) {
  // What Node says where nothing listens at a port, or at a file of that name.
  const errno = port === undefined ? (WINDOWS ? -4058 : -2) : WINDOWS ? -4078 : process.platform === 'darwin' ? -61 : -111;
  const code = port === undefined ? 'ENOENT' : 'ECONNREFUSED';
  return Object.assign(new Error(`connect ${code} ${host}${port === undefined ? '' : `:${port}`}`),
    { errno, code, syscall: 'connect', address: host, ...(port === undefined ? {} : { port }) });
}

function blocked(what, host) {
  return refused(Object.assign(new Error(`llmproof blocked a network ${what} ${host}`), { code: 'ECONNREFUSED' }), 'machine', String(host ?? ''));
}

function standInForConnections(network) {
  const { connect } = net.Socket.prototype;
  const refuse = (socket, error, args) => {
    // As Node tells it: later, and with a socket of the system's, which never gets to connect.
    process.nextTick(() => {
      socket.connecting = false;
      socket.destroy(error);
    });
    const done = args.find((item) => typeof item === 'function');
    return connect.call(socket, { port: 1, host: '127.0.0.1' }, ...(done ? [done] : []));
  };
  net.Socket.prototype.connect = likeIt(function (...given) {
    const args = Array.isArray(given[0]) ? given[0] : given; // Node passes its own calls as [options, callback]
    const [first, second] = args;
    let host;
    let port;
    let file;
    if (first && typeof first === 'object') ({ host, port, path: file } = first);
    else if (typeof first === 'string' && !/^\d+$/.test(first)) file = first; // a local socket's file, or a pipe
    else [port, host] = [first, typeof second === 'string' ? second : undefined];
    file ??= undefined;
    port = Number(port);
    if (file === undefined && !isLocal(host)) return network ? refuse(this, blocked('connection to', host), args) : connect.apply(this, given);
    if (file === undefined && REACH.proxies.has(port)) {
      lack('machine', '');
      return connect.apply(this, given); // llmproof's own listener refuses it at once
    }
    const asked = yours(port, file);
    if (asked === undefined) {
      const error = file === undefined ? refusal(isLocal(host) && !net.isIP(host ?? '') ? '127.0.0.1' : host, port) : refusal(file);
      return refuse(this, refused(error, 'service', file === undefined ? `localhost:${port}` : inPlace(String(file))), args);
    }
    if (asked === (file ?? port)) return connect.apply(this, given);
    args[0] = first && typeof first === 'object' ? { ...first, [file === undefined ? 'port' : 'path']: asked } : asked;
    return connect.apply(this, given);
  }, connect);

  const { listen } = net.Server.prototype;
  net.Server.prototype.listen = likeIt(function (...args) {
    // No other machine reaches a server of your code's, and it takes no port that a program of yours has or may want.
    const [first] = args;
    const isPort = first === undefined || first === null || typeof first === 'function' || /^\d+$/.test(String(first));
    const isObject = first !== null && typeof first === 'object' && first.path === undefined && first.fd === undefined && !first._handle && !first.handle;
    const file = isPort || isObject ? undefined : typeof first === 'string' ? first : first.path;
    const spot = file === undefined ? undefined : socketSpot(file);
    if (spot) {
      let place;
      try {
        place = socketFor(spot);
      } catch (error) {
        process.nextTick(() => this.emit('error', error));
        return this;
      }
      args[0] = typeof first === 'string' ? place : { ...first, path: place };
      REACH.servers.add({ server: new WeakRef(this), full: spot.full, place });
      listen.apply(this, args);
      if (this._pipeName === place) this._pipeName = file; // what address() gives
      return this;
    }
    let port;
    if (isPort) {
      port = typeof first === 'function' ? 0 : Number(first ?? 0);
      const done = args.find((item) => typeof item === 'function');
      args = [0, '127.0.0.1', ...(done ? [done] : [])];
    } else if (isObject) {
      port = Number(first.port ?? 0);
      args[0] = { ...first, port: 0, host: '127.0.0.1' };
    }
    REACH.servers.add({ server: new WeakRef(this), port });
    return listen.apply(this, args);
  }, listen);
}

function standInForMessages(network) {
  // A message to a program on this machine, a counter for the agent that collects them, say: it goes nowhere, as it would unheard.
  const { bind, connect, send } = dgram.Socket.prototype;
  const connected = new WeakMap();
  dgram.Socket.prototype.bind = likeIt(function (...args) {
    this.once('listening', () => { REACH.messages.add(this.address().port); });
    return bind.apply(this, args);
  }, bind);
  dgram.Socket.prototype.connect = likeIt(function (port, ...rest) {
    connected.set(this, [Number(port), rest.find((item) => typeof item === 'string')]);
    return connect.call(this, port, ...rest);
  }, connect);
  dgram.Socket.prototype.send = likeIt(function (message, ...rest) {
    const done = rest.find((item) => typeof item === 'function');
    const text = rest.filter((item) => typeof item === 'string').pop();
    const numbers = rest.filter((item) => typeof item === 'number');
    const parted = numbers.length > 1; // (message, offset, length, port?, address?)
    const [port, address] = connected.get(this) ?? [numbers[parted ? 2 : 0], text];
    if (!isLocal(address)) {
      if (network) throw blocked('send to', address);
      return send.call(this, message, ...rest);
    }
    if (port === undefined || REACH.messages.has(port)) return send.call(this, message, ...rest);
    lack('message', `localhost:${port}`);
    const parts = Array.isArray(message) ? message : [message];
    const size = parted ? numbers[1] : parts.reduce((sum, part) => sum + Buffer.byteLength(part), 0);
    if (done) process.nextTick(done, null, size);
    return undefined;
  }, send);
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

function standInForRequests() {
  // Another machine is refused by its name, before anything looks it up.
  const { fetch } = globalThis;
  if (typeof fetch === 'function') {
    globalThis.fetch = likeIt((input, init) => {
      const host = hostOf(input);
      if (host === undefined || isLocal(host)) return fetch(input, init);
      return Promise.reject(Object.assign(new TypeError('fetch failed'), { cause: blocked('request to', host) }));
    }, fetch);
  }
  for (const library of [http, https]) {
    for (const method of ['request', 'get']) {
      const original = library[method];
      library[method] = likeIt((...args) => {
        const host = requestHost(args);
        if (!isLocal(host)) throw blocked('request to', host);
        return original(...args);
      }, original);
    }
  }
  const { lookup } = dns;
  dns.lookup = likeIt((host, ...rest) => {
    if (isLocal(host)) return lookup(host, ...rest);
    const done = rest.find((item) => typeof item === 'function');
    if (!done) throw blocked('lookup of', host);
    process.nextTick(done, blocked('lookup of', host));
    return {};
  }, lookup);
  const { lookup: promised } = dns.promises;
  dns.promises.lookup = likeIt(async (host, ...rest) => {
    if (!isLocal(host)) throw blocked('lookup of', host);
    return promised(host, ...rest);
  }, promised);
  // and nothing is asked of the server that knows the names: Node does that itself, past any socket
  const asks = (library) => Reflect.ownKeys(library).filter((name) => typeof name === 'string' && /^(?:resolve|reverse$|lookupService$)/.test(name));
  const isKnown = (name, host) => !name.startsWith('resolve') && isLocal(host);
  for (const library of [dns, dns.Resolver.prototype]) {
    for (const name of asks(library)) {
      const original = library[name];
      library[name] = likeIt(function (host, ...rest) {
        const done = rest[rest.length - 1];
        if (isKnown(name, host) || typeof host !== 'string' || typeof done !== 'function') return original.call(this, host, ...rest);
        process.nextTick(done, blocked('lookup of', host));
        return {};
      }, original);
    }
  }
  for (const library of [dns.promises, dns.promises.Resolver.prototype]) {
    for (const name of asks(library)) {
      const original = library[name];
      library[name] = likeIt(async function (host, ...rest) {
        if (isKnown(name, host) || typeof host !== 'string') return original.call(this, host, ...rest);
        throw blocked('lookup of', host);
      }, original);
    }
  }
}

export const SITE = 'http://localhost:3000/'; // where your code's page would have come from

function ofYourSite(input) {
  // An address without a machine, '/api/items', in full: a browser asks the site of the page for it, and to Node it is none.
  return typeof input === 'string' && !URL.canParse(input) && URL.canParse(input, SITE) ? new URL(input, SITE).href : undefined;
}

// What a browser's navigator has and Node's hasn't: code that reads one gets nothing there, as it would in Node, and a check says so
const BROWSERS = new Set(('activeVRDisplays appCodeName appName appVersion audioSession bluetooth buildID canShare clearAppBadge clipboard '
  + 'connection contacts cookieEnabled credentials deprecatedReplaceInURN deviceMemory devicePosture doNotTrack geolocation getBattery '
  + 'getGamepads getInstalledRelatedApps getUserMedia globalPrivacyControl gpu hid ink javaEnabled keyboard login managed maxTouchPoints '
  + 'mediaCapabilities mediaDevices mediaSession mimeTypes mozGetUserMedia msMaxTouchPoints msSaveBlob msSaveOrOpenBlob onLine oscpu '
  + 'pdfViewerEnabled permissions plugins presentation product productSub registerProtocolHandler requestMIDIAccess '
  + 'requestMediaKeySystemAccess scheduling sendBeacon serial serviceWorker setAppBadge share standalone storage '
  + 'unregisterProtocolHandler usb userActivation userAgentData vendor vendorSub vibrate virtualKeyboard wakeLock webdriver '
  + 'webkitGetUserMedia windowControlsOverlay xr').split(' '));

function standInForNavigator() {
  const { navigator } = globalThis;
  if (typeof navigator !== 'object' || navigator === null) return;
  const asked = (name) => {
    if (BROWSERS.has(name) && !Reflect.has(navigator, name)) lack('browser', `navigator.${name}`);
  };
  const stand = new Proxy(navigator, {
    get(own, name) {
      asked(name);
      const value = Reflect.get(own, name, own); // Node's own members are read from no other object
      return typeof value === 'function' ? value.bind(own) : value;
    },
    has(own, name) {
      asked(name);
      return Reflect.has(own, name);
    },
  });
  Object.defineProperty(globalThis, 'navigator', { ...Object.getOwnPropertyDescriptor(globalThis, 'navigator'), get: () => stand });
}

function standInForYourSite() {
  // Nothing answers there either, and a check says so: a call that ends at its first request shows nothing of what comes after it.
  const { fetch } = globalThis;
  if (typeof fetch !== 'function') return;
  globalThis.fetch = likeIt((input, init) => {
    if (ofYourSite(input) === undefined) return fetch(input, init);
    return Promise.reject(Object.assign(new TypeError('fetch failed'), { cause: refused(refusal('127.0.0.1', 3000), 'service', input.slice(0, 200) || '/') }));
  }, fetch);
  const node = Object.getOwnPropertyDescriptor(globalThis, 'Request'); // Node loads what this takes once your code asks for it
  const holds = (value) => Object.defineProperty(globalThis, 'Request', { value, writable: true, configurable: true, enumerable: false });
  Object.defineProperty(globalThis, 'Request', {
    configurable: true,
    get() {
      holds(new Proxy(node.get ? node.get.call(globalThis) : node.value, {
        construct: (class_, [input, ...rest], made) => Reflect.construct(class_, [ofYourSite(input) ?? input, ...rest], made),
      }));
      return globalThis.Request;
    },
    set: holds,
  });
}

function standInForSignals() {
  const { kill } = process;
  process.kill = likeIt((pid, signal) => {
    // A signal reaches your code's own process alone. 0 only asks whether one is there.
    const number = Number(pid);
    if (number === process.pid || signal === 0 || !Number.isInteger(number)) return kill.call(process, pid, signal);
    if (number !== PID) {
      tell(`kill -${String(signal ?? 'TERM').replace(/^SIG/, '')} ${pid}`, {});
      lack('answer', 'kill');
    }
    if (CALL.ends) throw Object.assign(new Error('kill ESRCH'), { errno: WINDOWS ? -4040 : -3, code: 'ESRCH', syscall: 'kill' });
    return true;
  }, kill);
}

// ------------------------------------------------------------------ the end of the process

export class Exit extends Error {
  // What your code's process.exit(1) raises while llmproof calls it: the process goes on, and the call ends there.
  constructor(code) {
    super(`process.exit(${code === undefined ? '' : code})`);
    this.name = 'Exit';
    this.code = code;
  }
}

function standInForExit() {
  const { abort, execve, exit, reallyExit } = process;
  const ends = (code, given = code) => {
    if (CALL.exit === undefined) CALL.exit = code; // the first one ends it: what your code does after that wouldn't happen
    CALL.ended();
    throw new Exit(given);
  };
  process.exit = likeIt((code) => {
    const found = Number(code ?? process.exitCode ?? 0);
    process.exitCode = undefined;
    return ends(found, code);
  }, exit);
  process.reallyExit = likeIt((code) => ends(Number(code ?? 0), code), reallyExit);
  process.abort = likeIt(() => ends('abort'), abort);
  if (execve) {
    process.execve = likeIt((file, args = []) => { // the process goes on as another program
      tell(asCommand(String(file), args.slice(1)), {});
      return ends(0);
    }, execve);
  }
  return (code) => {
    process.reallyExit = reallyExit;
    return exit.call(process, code);
  };
}

export async function exitCode(call) {
  // The code a call ends the process with, for the tests llmproof writes; undefined for one that doesn't end it.
  const ended = new Promise((resolve) => { CALL.ended = resolve; });
  try {
    await Promise.race([call(), ended]);
  } catch (error) {
    if (CALL.exit === undefined) throw error;
  }
  return CALL.exit;
}

// ------------------------------------------------------------------ in place

export const CALLS = { number: 0 };
const START = { folder: '', env: {} };

export function begin(ends = 0, said = '') {
  // A call starts: from your files as they are, or as loading your code left them.
  if (CALLS.number && FILES.number) {
    try {
      real.rmSync(path.join(FILES.copies, String(CALLS.number)), { recursive: true, force: true });
    } catch {
      // a file that is still open: it goes with llmproof's folder
    }
  }
  CALLS.number += 1;
  FILES.number = 0;
  FILES.moved = new Map(FILES.first);
  FILES.unlinked = new Set(FILES.firstUnlinked);
  Object.assign(CALL, { told: [], lacks: new Map(), ends, said, exit: undefined });
  if (process.cwd() !== START.folder) process.chdir(START.folder);
  if (process.exitCode !== undefined) process.exitCode = undefined;
  for (const name of Object.keys(process.env)) if (!(name in START.env)) delete process.env[name];
  for (const [name, value] of Object.entries(START.env)) if (process.env[name] !== value) process.env[name] = value;
}

export function loaded() {
  // Your code has loaded: each call starts from what that changed.
  FILES.first = FILES.moved;
  FILES.firstUnlinked = FILES.unlinked;
  START.env = { ...process.env };
}

export function guard({ root, copies, folder = '.', shared = [], old = null, network = true, proxies = [] }) {
  // Put the stand-ins in place. root: your project's folder. folder: the one in it that your code runs in. copies: a folder for
  // copies. shared: the files git keeps whose names say they hold secrets. old: for the old version, a copy of the old commit (base)
  // and the files the change touched. network: whether other machines are refused. proxies: the ports of llmproof's own proxy.
  // Gives the function that really ends the process.
  FILES.root = real.realpathSync(root);
  real.mkdirSync(copies, { recursive: true });
  FILES.copies = real.realpathSync(copies); // as follow() names what is in it: on macOS the temporary folder is reached through a link
  FILES.prefix = real.mkdirSync(path.join(FILES.copies, 'a', 'b'), { recursive: true }).startsWith('\\\\?\\') ? '\\\\?\\' : '';
  for (const rel of shared) FILES.shared.add(SAME_CASE ? rel.toLowerCase() : rel);
  if (old) {
    const base = real.realpathSync(old.base);
    for (const rel of old.withheld ?? []) FILES.withheld.add(key(path.join(FILES.root, rel)));
    asItWas(base, old.touched);
    standInForModules(base);
  }
  if (isMainThread) process.chdir(path.join(FILES.root, folder));
  START.folder = process.cwd();
  START.env = { ...process.env };
  standInForFolder();
  standInForFiles();
  standInForDatabases();
  standInForNativeCode();
  standInForPrograms();
  REACH.proxies = new Set(proxies.map(Number));
  standInForConnections(network);
  standInForMessages(network);
  if (network) standInForRequests();
  standInForYourSite();
  standInForNavigator();
  standInForSignals();
  const exit = standInForExit();
  module.syncBuiltinESMExports(); // so that `import { writeFileSync } from 'node:fs'` gets these too
  return exit;
}
