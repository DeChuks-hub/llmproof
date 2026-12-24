// What a project's code meets at the limits llmproof sets it (_jsguard.mjs). test_jsguard.py runs every function here as llmproof runs
// code, one after another, each from the project as it is.
import { execSync, spawnSync } from 'node:child_process';
import dns from 'node:dns';
import fs from 'node:fs';
import https from 'node:https';
import { createRequire } from 'node:module';
import { DatabaseSync } from 'node:sqlite';

const require = createRequire(import.meta.url);

const fails = async (does) => {
  try {
    return await does();
  } catch (error) {
    return [error.name, error.code, error.path ?? null];
  }
};

export const OPERATIONS = {
  secret: () => fails(() => fs.readFileSync('.env', 'utf8')),
  secretPromised: () => fails(() => fs.promises.readFile('config/credentials.json', 'utf8')),
  secretIsThere: () => [fs.existsSync('.env'), fs.readdirSync('.').includes('.env'), fs.readdirSync('config')],
  secretGitKeeps: () => fs.readFileSync('certs/test.pem', 'utf8'),
  secretOfTheCallItself: () => { fs.writeFileSync('.env', 'A=1'); return fs.readFileSync('.env', 'utf8'); },
  largeRead: () => fs.statSync('large.bin').size,
  largeAppended: () => fails(() => fs.appendFileSync('large.bin', 'x')),
  largeAnew: () => { fs.writeFileSync('large.bin', 'x'); return fs.readFileSync('large.bin', 'utf8'); },
  largeFolder: () => fails(() => fs.renameSync('.', '../moved')),
  largeDatabase: () => {
    const db = new DatabaseSync('large.db');
    const found = [db.prepare('select count(*) as n from t').get().n];
    try {
      db.exec('delete from t');
    } catch (error) {
      found.push(error.message);
    }
    db.close();
    return found;
  },
  largeDatabaseNative: () => { new (require('better-sqlite3/build/better_sqlite3.node').Database)('large.db', 'large.db'); },
  attachedByParameter: () => {
    const db = new DatabaseSync(':memory:');
    try {
      return db.prepare('attach ? as o').run('large.db');
    } finally {
      db.close();
    }
  },
  link: () => fails(() => fs.symlinkSync('config', 'linked')),

  exits: () => { execSync('git push'); process.exit(3); },
  exitsAndGoesOn: () => {
    try {
      process.exit(3);
    } catch {
      execSync('npm publish'); // for real it has ended by now
      fs.existsSync('.env');
    }
    process.exit(4);
  },
  exitsWithItsCode: () => { process.exitCode = 5; process.exit(); },
  exitsWithText: () => process.exit('6'),
  exitsAtOnce: () => process.reallyExit(7),
  exitsLater: () => new Promise((resolve) => { setImmediate(() => { try { process.exit(8); } finally { resolve('later'); } }); }).catch(() => {}),
  aborts: () => process.abort(),
  becomes: () => (process.execve ? process.execve('/bin/ls', ['ls', '-l', 'a b']) : process.exit(0)),

  changes: () => {
    process.env.LLMPROOF_SAYS = 'x';
    process.env.HOME_OF_TEST = 'changed';
    process.chdir('config');
    process.exitCode = 9;
    return process.cwd();
  },
  andTheNextCall: () => [process.env.LLMPROOF_SAYS ?? null, process.env.HOME_OF_TEST, process.cwd(), process.exitCode ?? null],

  signal: () => process.kill(Number(process.env.OTHER_PROCESS)),
  signalNamed: () => process.kill(Number(process.env.OTHER_PROCESS), 'SIGKILL'),
  signalAsks: () => process.kill(Number(process.env.OTHER_PROCESS), 0),
  asksInAFolder: () => spawnSync('npm', ['run', 'build it'], { cwd: 'config', input: 'yes' }).status,
  asksAProgramByItsPath: () => spawnSync(process.execPath, ['config/a.mjs', process.cwd()], { encoding: 'utf8' }).stdout,

  engine: () => new (require('@prisma/engines/query_engine-any.dll.node').QueryEngine)(),
  terminal: () => require('node-pty/build/Release/pty.node').fork('sh', []),
  password: () => require('keytar/build/Release/keytar.node').getPassword('service', 'me'),

  name: () => fails(() => dns.promises.resolve4('api.example.com')),
  nameCalled: () => new Promise((resolve) => { dns.resolveMx('example.com', (error) => resolve(error.code)); }),
  nameResolver: () => new Promise((resolve) => { new dns.Resolver().resolveTxt('example.org', (error) => resolve(error.code)); }),
  nameLookup: () => fails(() => dns.promises.lookup('db.example.com')),
  request: () => fails(() => https.get('https://api.example.com/users')),
  fetched: async () => { try { return await fetch('https://api.example.com/users'); } catch (error) { return [error.message, error.cause.code]; } },
  fetchedHere: async () => { try { return await fetch('/api/items?page=2', { method: 'POST' }); } catch (error) { return [error.message, error.cause.code]; } },
  fetchedHereAsRequest: async () => {
    const asks = new Request('/api/items', { method: 'POST', body: 'x' });
    const sent = await asks.clone().text();
    try { return await fetch(asks); } catch (error) { return [asks.url, asks.method, asks instanceof Request, sent, error.message, error.cause.code]; }
  },
  fetchedNowhere: async () => { try { return await fetch('http://'); } catch (error) { return [error.name, error.message]; } },
};
