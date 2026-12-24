// What a project's code does with its files, each way Node has. test_jsguard.py runs every function here twice, once for real and
// once as llmproof runs code (_jsguard.mjs), and compares what each gives back, or how it fails, word for word.
import * as all from 'node:fs';
import fs, { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import * as promises from 'node:fs/promises';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { pipeline } from 'node:stream/promises';
import { promisify } from 'node:util';
import zlib from 'node:zlib';

const HERE = import.meta.dirname;
const require = createRequire(import.meta.url);
const { constants } = fs;
const slashes = (text) => text.split(path.sep).join('/');
const text = (file) => readFileSync(file, 'utf8');

function tree(top = '.') {
  // Everything in a folder: each folder, then each file and what it holds.
  const found = [];
  for (const entry of readdirSync(top, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : 1))) {
    const full = path.join(top, entry.name);
    if (entry.name === 'operations.mjs') continue;
    if (entry.isSymbolicLink()) found.push([slashes(full), 'a link']);
    else if (entry.isDirectory()) found.push(`${slashes(full)}/`, ...tree(full));
    else found.push([slashes(full), readFileSync(full, 'latin1').slice(0, 300)]);
  }
  return found;
}

const then = (function_) => (...args) => new Promise((resolve, reject) => {
  // A function that calls back, as a promise of what it gives.
  function_(...args, (error, value) => (error ? reject(error) : resolve(value)));
});

async function gathered(stream) {
  const parts = [];
  for await (const part of stream) parts.push(Buffer.from(part));
  return Buffer.concat(parts).toString();
}

const after = (does, look = tree) => async () => {
  // What it gives, and what is there afterwards.
  const given = await does();
  return [given, look()];
};

const though = (does) => async () => {
  // How it fails, and that nothing changed by it.
  let failure;
  try {
    failure = ['no error', await does()];
  } catch (error) {
    failure = error;
  }
  return [failure, tree()];
};

export const OPERATIONS = {
  // ---------------------------------------------------------------- reading
  read: () => text('data.json'),
  readBytes: () => readFileSync('data.json'),
  readInFull: () => text(path.join(HERE, 'data.json')),
  readByUrl: () => text(new URL('data.json', import.meta.url)),
  readByUrlOutside: () => text(new URL('https://example.com/data.json')),
  readByBuffer: () => text(Buffer.from('sub/a.txt')),
  readWithOptions: () => readFileSync('data.json', { encoding: 'utf8', flag: 'r' }),
  readUp: () => text('sub/../data.json'),
  readMissing: () => text('nope.json'),
  readMissingInFull: () => text(path.join(HERE, 'nope.json')),
  readMissingFolder: () => text('nope/a.json'),
  readAFolder: () => text('sub'),
  readThroughAFile: () => text('data.json/x'),
  readNoPath: () => text(''),
  readNul: () => text('a\0b'),
  readUndefined: () => text(undefined),
  readAnObject: () => text({}),
  readWrongEncoding: () => readFileSync('data.json', 'latin9'),
  readCalledBack: () => then(fs.readFile)('data.json', 'utf8'),
  readCalledBackMissing: () => then(fs.readFile)('nope.json', 'utf8'),
  readCalledBackLater: async () => {
    const order = [];
    await new Promise((resolve) => {
      fs.readFile('data.json', () => { order.push('called'); resolve(); });
      order.push('after');
    });
    return order;
  },
  readWithoutCallback: () => fs.readFile('data.json'),
  readPromised: () => promises.readFile('data.json', 'utf8'),
  readPromisedFs: () => fs.promises.readFile('data.json', { encoding: 'utf8' }),
  readPromisedMissing: () => promises.readFile('nope/x.json'),
  readPromisified: () => promisify(fs.readFile)('data.json', 'utf8'),
  readRequired: () => require('fs').readFileSync('data.json', 'utf8'),
  readRequiredPromises: () => require('node:fs/promises').readFile('data.json', 'utf8'),
  readNamespace: () => all.readFileSync('data.json', 'utf8'),
  readJson: () => require('./data.json'),
  readImportedJson: async () => (await import('./data.json', { with: { type: 'json' } })).default,
  readStream: () => gathered(fs.createReadStream('sub/a.txt')),
  readStreamPart: () => gathered(fs.createReadStream('sub/a.txt', { start: 2, end: 4 })),
  readStreamMissing: () => gathered(fs.createReadStream('nope.txt')),
  readLines: async () => {
    const found = [];
    for await (const line of readline.createInterface({ input: fs.createReadStream('sub/a.txt') })) found.push(line);
    return found;
  },
  readHandle: async () => {
    const handle = await promises.open('sub/a.txt');
    try {
      return [await handle.readFile('utf8'), (await handle.stat()).size];
    } finally {
      await handle.close();
    }
  },
  readHandleLines: async () => {
    const handle = await promises.open('sub/a.txt');
    const found = [];
    for await (const line of handle.readLines()) found.push(line);
    return found;
  },
  readLow: () => {
    const fd = fs.openSync('data.json', 'r');
    try {
      const into = Buffer.alloc(4);
      return [fs.readSync(fd, into, 0, 4, 0), into, fs.fstatSync(fd), readFileSync(fd, 'utf8')];
    } finally {
      fs.closeSync(fd);
    }
  },
  readBlob: async () => (await fs.openAsBlob('data.json')).text(),
  readGzip: () => {
    writeFileSync('x.gz', zlib.gzipSync('hello'));
    return zlib.gunzipSync(readFileSync('x.gz')).toString();
  },
  stat: () => [statSync('data.json'), statSync('sub'), fs.lstatSync('data.json')],
  statMissing: () => statSync('nope'),
  statMissingQuietly: () => [statSync('nope', { throwIfNoEntry: false }), fs.lstatSync('nope/x', { throwIfNoEntry: false })],
  statCalledBack: () => then(fs.stat)('sub'),
  statPromisedMissing: () => promises.stat('nope'),
  statBig: () => typeof statSync('data.json', { bigint: true }).size,
  statUnchanged: () => Math.round(statSync('data.json').mtimeMs / 1000),
  exists: () => ['data.json', 'sub', 'sub/deep/b.txt', 'nope', 'nope/x', 'data.json/x', '', undefined, 7].map((given) => existsSync(given)),
  existsCalledBack: () => new Promise((resolve) => { fs.exists('data.json', resolve); }),
  existsPromisified: () => promisify(fs.exists)('nope'),
  access: () => [fs.accessSync('data.json'), fs.accessSync('data.json', constants.R_OK | constants.W_OK)],
  accessMissing: () => fs.accessSync('nope', constants.W_OK),
  accessPromised: () => promises.access('nope'),
  accessCalledBack: () => then(fs.access)('data.json', constants.F_OK),
  list: () => readdirSync('.').sort(),
  listSub: () => readdirSync('sub').sort(),
  listTyped: () => readdirSync('sub', { withFileTypes: true }),
  listAll: () => readdirSync('.', { recursive: true }).map(slashes).sort(),
  listAllTyped: () => readdirSync('.', { recursive: true, withFileTypes: true }).sort((a, b) => (path.join(a.parentPath, a.name) < path.join(b.parentPath, b.name) ? -1 : 1)),
  listBytes: () => readdirSync('sub', 'buffer'),
  listMissing: () => readdirSync('nope'),
  listAFile: () => readdirSync('data.json'),
  listCalledBack: () => then(fs.readdir)('sub'),
  listPromised: () => promises.readdir('sub', { withFileTypes: true }),
  listOpened: () => {
    const folder = fs.opendirSync('sub');
    const found = [];
    for (let entry = folder.readSync(); entry; entry = folder.readSync()) found.push(entry);
    folder.closeSync();
    return [folder.path, ...found.sort((a, b) => (a.name < b.name ? -1 : 1))]; // their order is the system's, and opendir's isn't sorted
  },
  listOpenedPromised: async () => {
    const found = [];
    for await (const entry of await promises.opendir('sub')) found.push(entry.name);
    return found.sort();
  },
  listByPattern: () => fs.globSync('**/*.txt').map(slashes).sort(),
  listByPatternPromised: async () => {
    const found = [];
    for await (const one of promises.glob('sub/*')) found.push(slashes(one));
    return found.sort();
  },
  listOnce: () => fs.opendirSync('nope'),
  realpath: () => [fs.realpathSync('sub/../data.json'), fs.realpathSync.native('sub')],
  realpathMissing: () => fs.realpathSync('nope'),
  realpathMissingIn: () => fs.realpathSync('nope/x'),
  realpathMissingNative: () => fs.realpathSync.native('nope'),
  realpathMissingCalledBack: () => then(fs.realpath)('nope'),
  realpathMissingCalledBackNative: () => then(fs.realpath.native)('nope'),
  realpathMissingPromised: () => promises.realpath('nope'),
  realpathGone: () => { rmSync('sub', { recursive: true }); return fs.realpathSync('sub/deep/b.txt'); },
  realpathGoneNative: () => { unlinkSync('data.json'); return fs.realpathSync.native('data.json'); },
  realpathMade: () => { mkdirSync('made'); writeFileSync('made/x', ''); return [fs.realpathSync('made/x'), fs.realpathSync('made/../made/x', 'buffer'), fs.realpathSync.native('made')]; },
  realpathCalledBack: () => then(fs.realpath)('sub'),
  realpathPromised: () => promises.realpath('data.json'),
  readlink: () => fs.readlinkSync('data.json'),
  statfs: () => Object.keys(fs.statfsSync('.')).length > 3,

  // ---------------------------------------------------------------- writing
  write: after(() => writeFileSync('new.txt', 'hello')),
  writeOver: after(() => writeFileSync('data.json', 'x')),
  writeInFull: after(() => writeFileSync(path.join(HERE, 'sub', 'new.txt'), 'hello')),
  writeByUrl: after(() => writeFileSync(new URL('./by-url.txt', import.meta.url), 'hello')),
  writeBytes: after(() => writeFileSync('new.bin', new Uint8Array([0, 200, 255]))),
  writeAppending: after(() => writeFileSync('sub/a.txt', 'third\n', { flag: 'a' })),
  writeOnlyNew: though(() => writeFileSync('data.json', 'x', { flag: 'wx' })),
  writeMissingFolder: though(() => writeFileSync('nope/new.txt', 'x')),
  writeOnAFolder: though(() => writeFileSync('sub', 'x')),
  writeNothing: though(() => writeFileSync('new.txt')),
  writeWrong: though(() => writeFileSync('new.txt', { a: 1 })),
  writeNoPath: though(() => writeFileSync('', 'x')),
  writeCalledBack: after(() => then(fs.writeFile)('new.txt', 'hello')),
  writeCalledBackMissing: though(() => then(fs.writeFile)('nope/new.txt', 'hello')),
  writeWithoutCallback: though(() => fs.writeFile('new.txt', 'hello')),
  writePromised: after(() => promises.writeFile('new.txt', 'hello')),
  writePromisedMissing: though(() => promises.writeFile('nope/new.txt', 'hello')),
  writeTogether: after(() => Promise.all(['1', '2', '3'].map((one) => promises.writeFile(`new${one}.txt`, one)))),
  append: after(() => appendFileSync('sub/a.txt', 'third\n')),
  appendNew: after(() => appendFileSync('log.txt', 'first\n')),
  appendPromised: after(() => promises.appendFile('sub/a.txt', 'third\n')),
  appendTwice: after(() => { appendFileSync('log.txt', '1\n'); fs.appendFileSync('log.txt', '2\n'); }),
  writeStream: after(() => new Promise((resolve, reject) => {
    const stream = fs.createWriteStream('new.txt');
    stream.on('error', reject).on('finish', () => resolve([stream.path, stream.bytesWritten]));
    stream.write('one ');
    stream.end('two');
  })),
  writeStreamAppending: after(() => new Promise((resolve) => { fs.createWriteStream('sub/a.txt', { flags: 'a' }).on('finish', resolve).end('third\n'); })),
  writeStreamMissing: though(() => new Promise((resolve, reject) => { fs.createWriteStream('nope/new.txt').on('error', reject).on('finish', resolve).end('x'); })),
  writePiped: after(() => pipeline(fs.createReadStream('sub/a.txt'), zlib.createGzip(), zlib.createGunzip(), fs.createWriteStream('copy.txt'))),
  writeHandle: after(async () => {
    const handle = await promises.open('data.json', 'r+');
    await handle.write('AB', 0);
    const held = await handle.readFile('utf8');
    await handle.truncate(3);
    await handle.close();
    return held;
  }),
  writeLow: after(() => {
    const fd = fs.openSync('low.txt', constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL);
    fs.writeSync(fd, 'hello');
    fs.fsyncSync(fd);
    fs.closeSync(fd);
  }),
  writeLowMissing: though(() => fs.openSync('nope.txt', constants.O_RDWR)),
  writeLowChanging: after(() => {
    const fd = fs.openSync('data.json', 'r+');
    fs.writeSync(fd, '[', 0);
    fs.ftruncateSync(fd, 4);
    fs.closeSync(fd);
  }),
  openWrongFlag: though(() => fs.openSync('data.json', 'q')),
  openCalledBack: after(async () => { fs.closeSync(await then(fs.open)('opened.txt', 'w')); }),
  truncate: after(() => fs.truncateSync('sub/a.txt', 3)),
  truncatePromised: after(() => promises.truncate('sub/a.txt')),
  truncateMissing: though(() => fs.truncateSync('nope.txt', 3)),

  // ---------------------------------------------------------------- copying and moving
  copy: after(() => fs.copyFileSync('data.json', 'copy.json')),
  copyOver: after(() => fs.copyFileSync('data.json', 'sub/a.txt')),
  copyOnlyNew: though(() => fs.copyFileSync('data.json', 'sub/a.txt', constants.COPYFILE_EXCL)),
  copyMissing: though(() => fs.copyFileSync('nope', 'copy.json')),
  copyIntoNoFolder: though(() => fs.copyFileSync('data.json', 'nope/copy.json')),
  copyPromised: after(() => promises.copyFile('data.json', 'copy.json')),
  copyCalledBack: after(() => then(fs.copyFile)('data.json', 'copy.json')),
  copyFolder: after(() => fs.cpSync('sub', 'sub2', { recursive: true })),
  copyFolderInto: after(() => fs.cpSync('sub', 'other', { recursive: true })),
  copyFolderPlainly: though(() => fs.cpSync('sub', 'sub2')),
  copyFolderSome: after(async () => {
    const seen = [];
    fs.cpSync('sub', 'sub2', { recursive: true, filter: (from, to) => { seen.push([slashes(from), slashes(to)]); return !from.endsWith('b.txt'); } });
    return seen;
  }),
  copyFolderPromised: after(() => promises.cp('sub', 'x/y/sub2', { recursive: true })),
  copyOneByCp: after(() => fs.cpSync('data.json', 'made/copy.json')),
  copyKeeping: after(() => fs.cpSync('data.json', 'sub/a.txt', { force: false })),
  copyKeepingLoud: though(() => fs.cpSync('data.json', 'sub/a.txt', { force: false, errorOnExist: true })),
  copyMissingByCp: though(() => fs.cpSync('nope', 'x', { recursive: true })),
  rename: after(() => fs.renameSync('data.json', 'sub/moved.json')),
  renameOver: after(() => fs.renameSync('data.json', 'sub/a.txt')),
  renameItself: after(() => fs.renameSync('data.json', 'data.json')),
  renameMissing: though(() => fs.renameSync('nope', 'x')),
  renameIntoNoFolder: though(() => fs.renameSync('data.json', 'nope/x')),
  renameFolder: after(() => fs.renameSync('sub', 'moved')),
  renameFolderAndRead: after(() => { fs.renameSync('sub', 'moved'); return [text('moved/a.txt'), existsSync('sub/a.txt'), existsSync('sub')]; }),
  renamePromised: after(() => promises.rename('data.json', 'x.json')),
  renameCalledBackMissing: though(() => then(fs.rename)('nope', 'x')),
  replaceSafely: after(async () => {
    const held = JSON.parse(await promises.readFile('data.json', 'utf8'));
    await promises.writeFile('data.json.tmp', JSON.stringify({ ...held, n: held.n + 1 }));
    await promises.rename('data.json.tmp', 'data.json');
    return text('data.json');
  }),
  link: after(() => { fs.linkSync('data.json', 'linked.json'); appendFileSync('linked.json', '!'); return text('data.json'); }),
  linkMissing: though(() => fs.linkSync('nope', 'x')),

  // ---------------------------------------------------------------- removing
  unlink: after(() => unlinkSync('data.json')),
  unlinkMissing: though(() => unlinkSync('nope')),
  unlinkTwice: though(() => { unlinkSync('data.json'); unlinkSync('data.json'); }),
  unlinkAFolder: though(() => unlinkSync('sub')),
  unlinkPromised: after(() => promises.unlink('sub/a.txt')),
  unlinkCalledBack: after(() => then(fs.unlink)('sub/a.txt')),
  unlinkNoPath: though(() => unlinkSync(undefined)),
  remove: after(() => rmSync('data.json')),
  removeMissing: though(() => rmSync('nope')),
  removeMissingByForce: after(() => rmSync('nope', { force: true })),
  removeAFolderPlainly: though(() => rmSync('sub')),
  removeAFolder: after(() => rmSync('sub', { recursive: true })),
  removeAFolderByForce: after(() => promises.rm('sub', { recursive: true, force: true })),
  removeAndRead: though(() => { rmSync('sub', { recursive: true }); return text('sub/a.txt'); }),
  removeAndMakeAgain: after(() => { rmSync('sub', { recursive: true }); mkdirSync('sub'); writeFileSync('sub/z.txt', 'z'); }),
  removeCalledBack: after(() => then(fs.rm)('sub', { recursive: true })),
  rmdir: after(() => fs.rmdirSync('empty')),
  rmdirFull: though(() => fs.rmdirSync('sub')),
  rmdirAFile: though(() => fs.rmdirSync('data.json')),
  rmdirMissing: though(() => fs.rmdirSync('nope')),
  rmdirEmptied: after(() => { unlinkSync('sub/deep/b.txt'); fs.rmdirSync('sub/deep'); }),
  rmdirPromised: after(() => promises.rmdir('empty')),

  // ---------------------------------------------------------------- folders
  mkdir: after(() => mkdirSync('made')),
  mkdirThere: though(() => mkdirSync('sub')),
  mkdirOnAFile: though(() => mkdirSync('data.json')),
  mkdirInNoFolder: though(() => mkdirSync('a/b')),
  mkdirAll: after(() => [mkdirSync('a/b/c', { recursive: true }), mkdirSync('sub/deep', { recursive: true })]),
  mkdirAllInFull: after(() => mkdirSync(path.join(HERE, 'a/b/c'), { recursive: true })),
  mkdirAllAsGiven: after(() => ['./a/b', 'x/y/', 'x/y/z/', 'sub/../q/r', `${HERE}/new/one`].map((name) => mkdirSync(name, { recursive: true }))),
  mkdirAllOnAFile: though(() => mkdirSync('data.json/x', { recursive: true })),
  mkdirAllAsAFile: though(() => mkdirSync('data.json', { recursive: true })),
  mkdirPromised: after(() => promises.mkdir('a/b', { recursive: true })),
  mkdirCalledBack: after(() => then(fs.mkdir)('a')),
  mkdirCalledBackThere: though(() => then(fs.mkdir)('sub')),
  mkdirAndWrite: after(async () => { await promises.mkdir('out/x', { recursive: true }); await promises.writeFile('out/x/y.txt', 'y'); }),
  mkdtemp: () => { const made = fs.mkdtempSync('tmp-'); writeFileSync(path.join(made, 'x'), 'x'); return [made, tree(made), readdirSync('.').length]; },
  mkdtempInFull: () => { const made = fs.mkdtempSync(path.join(HERE, 'tmp-')); return [made, existsSync(made), statSync(made)]; },
  mkdtempMissing: () => fs.mkdtempSync('nope/tmp-'),
  mkdtempInTemp: async () => { const made = await promises.mkdtemp(path.join(os.tmpdir(), 'tmp-')); writeFileSync(path.join(made, 'x'), 'x'); return tree(made).length; },
  mkdtempCalledBack: () => then(fs.mkdtemp)('tmp-'),
  listMade: after(() => { mkdirSync('sub/new'); writeFileSync('sub/new/n.txt', 'n'); unlinkSync('sub/a.txt'); return [readdirSync('sub').sort(), fs.globSync('sub/**/*.txt').map(slashes)]; }),
  listInOrder: () => { for (const name of ['b.txt', 'B.md', 'a_b', 'A1', 'ab', '10', '9', 'é']) writeFileSync(path.join('empty', name), ''); return readdirSync('empty'); },
  listInOrderChanged: () => { for (const name of ['b.txt', 'E', '10', '9', 'x']) writeFileSync(name, ''); unlinkSync('data.json'); return readdirSync('.'); },
  listMadeAll: () => { mkdirSync('a/b', { recursive: true }); writeFileSync('a/b/c.txt', 'c'); return readdirSync('.', { recursive: true }).map(slashes).sort(); },

  // ---------------------------------------------------------------- a path through a file, as if that were a folder
  throughWrite: though(() => writeFileSync('data.json/x', 'x')),
  throughAppend: though(() => then(fs.appendFile)('data.json/x', 'x')),
  throughOpen: though(() => promises.open('data.json/x', 'w')),
  throughUnlink: though(() => unlinkSync('data.json/x')),
  throughRemove: though(() => rmSync('data.json/x')),
  throughRemoveByForce: though(() => rmSync('data.json/x', { force: true })),
  throughRmdir: though(() => fs.rmdirSync('data.json/x')),
  throughMkdir: though(() => mkdirSync('data.json/x')),
  throughMkdirDeep: though(() => mkdirSync('data.json/x/y')),
  throughRename: though(() => fs.renameSync('sub/a.txt', 'data.json/x')),
  throughRenameFrom: though(() => fs.renameSync('data.json/x', 'x')),
  throughCopy: though(() => fs.copyFileSync('sub/a.txt', 'data.json/x')),
  throughCopyFrom: though(() => fs.copyFileSync('data.json/x', 'x')),
  throughLink: though(() => fs.linkSync('data.json/x', 'x')),
  throughMkdtemp: though(() => fs.mkdtempSync('data.json/tmp-')),
  throughList: () => readdirSync('data.json/x'),
  throughLstat: () => fs.lstatSync('data.json/x'),
  throughChmod: () => fs.chmodSync('data.json/x', 0o644),
  throughChdir: () => process.chdir('data.json/x'),
  throughRealpath: () => fs.realpathSync('data.json/x'),
  throughGone: though(() => { unlinkSync('data.json'); writeFileSync('data.json/x', 'x'); }),
  throughMade: though(() => { writeFileSync('new.txt', 'n'); writeFileSync('new.txt/x', 'x'); }),

  // ---------------------------------------------------------------- what is told of a file
  utimes: () => { fs.utimesSync('data.json', 1000, 2000); return statSync('data.json').mtimeMs; },
  utimesPromised: async () => { await promises.utimes('sub/a.txt', new Date(1000), new Date(5000)); return (await promises.stat('sub/a.txt')).mtimeMs; },
  utimesMissing: () => fs.utimesSync('nope', 1000, 2000),
  chmod: () => { fs.chmodSync('data.json', 0o444); return [(statSync('data.json').mode & 0o222) === 0, text('data.json')]; },
  chmodThenWrite: though(() => { fs.chmodSync('data.json', 0o444); writeFileSync('data.json', 'x'); }),
  chmodMissing: () => fs.chmodSync('nope', 0o444),
  readOnly: though(() => writeFileSync('locked.txt', 'x')),
  readOnlyAppended: though(() => appendFileSync('locked.txt', 'x')),
  readOnlyReplaced: after(() => { writeFileSync('new.txt', 'x'); fs.chmodSync('locked.txt', 0o644); fs.renameSync('new.txt', 'locked.txt'); }),
  changedLater: () => { const before = statSync('data.json').mtimeMs; writeFileSync('data.json', 'y'); return statSync('data.json').mtimeMs > before; },
  untouchedLater: () => { const before = statSync('data.json').mtimeMs; writeFileSync('other.json', 'y'); return statSync('data.json').mtimeMs === before; },

  // ---------------------------------------------------------------- by number, and by handle
  flushed: after(async () => {
    writeFileSync('1.txt', '1', { flush: true });
    await then(fs.writeFile)('2.txt', '2', { flush: true });
    await promises.writeFile('3.txt', '3', { flush: true });
    appendFileSync('1.txt', '1', { flush: true });
  }),
  flushedStream: after(() => new Promise((resolve, reject) => { fs.createWriteStream('1.txt', { flush: true }).on('error', reject).on('close', resolve).end('1'); })),
  synced: after(async () => {
    const fd = fs.openSync('1.txt', 'w');
    const given = [fs.writeSync(fd, 'one'), fs.fsyncSync(fd), fs.fdatasyncSync(fd), await then(fs.fsync)(fd)];
    fs.closeSync(fd);
    return given;
  }),
  syncedClosed: () => fs.fsyncSync(9999),
  syncedNone: () => fs.fsyncSync('data.json'),
  changedByNumber: after(() => {
    const fd = fs.openSync('data.json', 'r+');
    fs.futimesSync(fd, 1000, 2000);
    const told = fs.fstatSync(fd).mtimeMs;
    fs.fchmodSync(fd, 0o644);
    fs.closeSync(fd);
    return [told, statSync('data.json').mtimeMs];
  }),
  changedByNumberLater: async () => {
    const fd = await then(fs.open)('data.json', 'r+');
    await then(fs.futimes)(fd, 1000, 3000);
    await then(fs.close)(fd);
    return statSync('data.json').mtimeMs;
  },
  changedByHandle: async () => {
    const handle = await promises.open('data.json', 'r+');
    await handle.utimes(1000, 4000);
    await handle.chmod(0o644);
    await handle.sync();
    await handle.appendFile('!');
    await handle.close();
    return text('data.json');
  },
  syncedHandle: after(async () => {
    const handle = await promises.open('h.txt', 'w');
    const given = [(await handle.write('one')).bytesWritten, await handle.sync(), await handle.datasync()];
    await handle.close();
    return given;
  }),
  syncedHandleClosed: async () => { const handle = await promises.open('data.json'); await handle.close(); await handle.sync(); },
  flushedHandleStream: after(async () => { const handle = await promises.open('1.txt', 'w'); await pipeline(fs.createReadStream('sub/a.txt'), handle.createWriteStream({ flush: true })); }),
  handleStreams: after(async () => {
    const handle = await promises.open('new.txt', 'w');
    await pipeline(fs.createReadStream('sub/a.txt'), handle.createWriteStream());
    return text('new.txt');
  }),
  writeByNumber: after(() => { const fd = fs.openSync('n.txt', 'w'); writeFileSync(fd, 'by number'); appendFileSync(fd, '!'); fs.closeSync(fd); }),
  writeOnceGone: after(() => { const fd = fs.openSync('n.txt', 'a'); fs.closeSync(fd); unlinkSync('n.txt'); appendFileSync('n.txt', 'again'); }),
  readPart: async () => {
    const fd = fs.openSync('sub/a.txt');
    const { bytesRead, buffer } = await promisify(fs.read)(fd, Buffer.alloc(5), 0, 5, 0);
    fs.closeSync(fd);
    return [bytesRead, buffer];
  },
  openAFolder: though(() => fs.openSync('sub', 'w')),
  writeOnAFolderLater: though(() => then(fs.appendFile)('sub', 'x')),

  // ---------------------------------------------------------------- folders, onto themselves and each other
  copyFolderIntoItself: though(() => fs.cpSync('sub', 'sub/inner', { recursive: true })),
  copyFolderOntoItself: though(() => fs.cpSync('sub', 'sub', { recursive: true })),
  copyFileOntoItself: though(() => fs.copyFileSync('data.json', 'data.json')),
  copyFolderToMade: after(() => { mkdirSync('x'); writeFileSync('x/1', '1'); fs.cpSync('x', 'y/z', { recursive: true }); writeFileSync('y/z/2', '2'); }),
  copyChangedFolder: after(() => { unlinkSync('sub/a.txt'); writeFileSync('sub/c.txt', 'c'); fs.cpSync('sub', 'copy', { recursive: true }); }),
  copyFileOntoAFolder: though(() => fs.cpSync('data.json', 'sub', { recursive: true })),
  copyFolderOntoAFile: though(() => fs.cpSync('sub', 'data.json', { recursive: true })),
  copyFolderFiltered: after(() => promises.cp('sub', 'sub2', { recursive: true, filter: async (from) => !from.endsWith('a.txt') })),
  copyCalledBackAll: after(() => then(fs.cp)('sub', 'sub2', { recursive: true })),
  renameFolderIntoItself: though(() => { try { fs.renameSync('sub', 'sub/inner'); } catch (error) { return error.syscall; } return 'done'; }),
  renameFolderOntoAFull: though(() => { try { fs.renameSync('empty', 'sub'); } catch (error) { return error.syscall; } return 'done'; }),
  renameAndMakeAgain: after(() => { fs.renameSync('sub', 'old'); mkdirSync('sub'); writeFileSync('sub/new.txt', 'n'); return [text('old/a.txt'), readdirSync('sub')]; }),
  renameThereAndBack: after(() => { fs.renameSync('sub', 'old'); writeFileSync('old/new.txt', 'n'); fs.renameSync('old', 'sub'); }),
  renameMade: after(() => { mkdirSync('x/y', { recursive: true }); writeFileSync('x/y/1', '1'); fs.renameSync('x/y', 'z'); fs.renameSync('z/1', 'x/2'); }),
  emptyAndFill: after(() => { for (const name of readdirSync('sub')) rmSync(path.join('sub', name), { recursive: true }); writeFileSync('sub/only.txt', 'o'); return readdirSync('sub'); }),
  removeAllThenLook: () => { rmSync('sub', { recursive: true }); return [existsSync('sub'), existsSync('sub/deep'), existsSync('sub/deep/b.txt'), readdirSync('.').includes('sub')]; },
  removeThenWriteIn: though(() => { rmSync('sub', { recursive: true }); writeFileSync('sub/x.txt', 'x'); }),
  makeAllWithMode: after(() => mkdirSync('a/b', { recursive: true, mode: 0o755 })),

  // ---------------------------------------------------------------- reading a folder that changed
  openedChanged: async () => {
    unlinkSync('sub/a.txt');
    writeFileSync('sub/z.txt', 'z');
    const folder = await promises.opendir('sub');
    const first = await folder.read(); // which comes first is the system's to say
    const found = [[first.name, first.isFile()]];
    for await (const entry of folder) found.push([entry.name, entry.isFile()]);
    return [folder.path, first.parentPath, found.sort()];
  },
  openedChangedAtOnce: () => {
    writeFileSync('sub/z.txt', 'z');
    const folder = fs.opendirSync('sub');
    const found = [];
    for (let entry = folder.readSync(); entry; entry = folder.readSync()) found.push([entry.name, entry.isDirectory()]);
    folder.closeSync();
    return found.sort();
  },
  openedChangedCalledBack: () => {
    writeFileSync('sub/z.txt', 'z');
    return new Promise((resolve, reject) => {
      fs.opendir('sub', (error, folder) => {
        if (error) return reject(error);
        return folder.read((wrong, entry) => folder.close(() => (wrong ? reject(wrong) : resolve(['a.txt', 'deep', 'z.txt'].includes(entry.name)))));
      });
    });
  },
  typedChanged: () => { mkdirSync('sub/new'); writeFileSync('sub/z.txt', ''); return readdirSync('sub', { withFileTypes: true }); },
  bytesChanged: () => { writeFileSync('sub/z.txt', ''); return readdirSync('sub', { encoding: 'buffer' }); },
  allChanged: () => { mkdirSync('sub/new'); writeFileSync('sub/new/z.txt', ''); unlinkSync('sub/deep/b.txt'); return readdirSync('sub', { recursive: true }).map(slashes); },
  allChangedLater: async () => { writeFileSync('sub/deep/z.txt', ''); return (await promises.readdir(path.join(HERE, 'sub'), { recursive: true, withFileTypes: true })); },
  allMissing: () => readdirSync('nope', { recursive: true }),
  listInFullChanged: () => { writeFileSync('new.txt', ''); return readdirSync(HERE, { withFileTypes: true }).find((entry) => entry.name === 'new.txt'); },
  disposable: () => { const made = fs.mkdtempDisposableSync?.('tmp-') ?? { path: 'tmp-123456', remove() {} }; const { path: name } = made; const was = existsSync(name); made.remove(); return [name, was, existsSync(name)]; },
  mkdtempNoStem: () => { const made = fs.mkdtempSync(`sub${path.sep}`); return [path.dirname(made), path.basename(made).length, statSync(made).isDirectory()]; },

  // ---------------------------------------------------------------- a folder that is a link to another
  linkedRead: () => [text('linked/a.txt'), readdirSync('linked'), statSync('linked').isDirectory(), fs.lstatSync('linked').isSymbolicLink()],
  linkedReal: () => [fs.realpathSync('linked/a.txt'), fs.realpathSync('linked')],
  linkedWrite: after(() => { writeFileSync('linked/new.txt', 'n'); return [text('sub/new.txt'), readdirSync('sub'), readdirSync('linked')]; }),
  linkedWriteOther: after(() => { appendFileSync('sub/a.txt', 'more'); return text('linked/a.txt'); }),
  linkedUnlink: after(() => { unlinkSync('linked'); return [existsSync('linked'), text('sub/a.txt')]; }),
  linkedRemove: after(() => { rmSync('linked', { recursive: true }); return [existsSync('linked'), text('sub/a.txt')]; }),
  linkedRemoveIn: after(() => { unlinkSync('linked/a.txt'); return existsSync('sub/a.txt'); }),
  linkedMissing: () => text('linked/nope.txt'),

  // ---------------------------------------------------------------- the folder the code runs in
  chdir: () => { process.chdir('sub'); return [process.cwd(), text('a.txt'), path.resolve('x')]; },
  chdirWriting: () => { process.chdir('sub'); writeFileSync('new.txt', 'n'); process.chdir('..'); return tree(); },
  chdirMade: () => { mkdirSync('made'); process.chdir('made'); writeFileSync('m.txt', 'm'); return [process.cwd(), readdirSync('.')]; },
  chdirMadeAndBack: () => { mkdirSync('made/in', { recursive: true }); process.chdir('made/in'); writeFileSync('../m.txt', 'm'); process.chdir('..'); return [process.cwd(), readdirSync('.'), text('m.txt'), text('../data.json'), existsSync('data.json')]; },
  chdirMissingInMade: () => { mkdirSync('made'); process.chdir('made'); process.chdir('nope'); },
  chdirReadMissing: () => { process.chdir('sub'); return text('data.json'); },
  chdirMissing: () => process.chdir('nope'),
  chdirAFile: () => process.chdir('data.json'),
  chdirNoPath: () => process.chdir(undefined),

  // ---------------------------------------------------------------- the functions themselves
  names: () => [fs.readFileSync, fs.writeFile, fs.promises.writeFile, fs.existsSync, fs.rmSync, fs.realpath].map((function_) => function_.name),
  sameObject: () => [all.default === fs, require('fs') === fs, promises.readFile === fs.promises.readFile, readFileSync === fs.readFileSync],
};
