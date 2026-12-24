// What a project's code does with files, and with what this machine has, through packages whose native code reaches them itself: as
// fakes.mjs has it. test_jsguard.py runs every function here twice, once for real and once as llmproof runs code (_jsguard.mjs).
import { existsSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const HERE = import.meta.dirname;
const require = createRequire(import.meta.url);
const better = require('better-sqlite3/build/Release/better_sqlite3.node');
const { Database, Statement, Backup } = require('sqlite3/build/Release/node_sqlite3.node');
const libsql = require('@libsql/any/libsql.node');
const level = require('classic-level/prebuilds/any/classic-level.node');
const sharp = require('@img/sharp-any/lib/sharp-any.node');
const ADD = "insert into todos (text) values ('three')";
const ALL = 'select id, text from todos order by id';
const later = (does) => new Promise((resolve, reject) => { does((error, ...found) => (error ? reject(error) : resolve(found))); });

const open = (file, { readonly = false, mustExist = false } = {}) => new better.Database(file, file, file === ':memory:', readonly, mustExist, 5000, null, null);

function rows(file) {
  const db = open(file, { readonly: true });
  try {
    return db.prepare(ALL, db).all();
  } finally {
    db.close();
  }
}

function look() {
  // Every file there is, and what each database holds.
  const found = {};
  for (const name of readdirSync('.', { recursive: true })) {
    if (name.startsWith('node_modules') || name === 'native.mjs') continue;
    found[name.split(path.sep).join('/')] = /\.db$/.test(name) ? rows(name) : /\.(?:txt|png|ldb)$/.test(name) ? readFileSync(name, 'latin1') : null;
  }
  return found;
}

const after = (does) => async () => [await does(), look()];

async function asynchronous(file, does, mode) {
  let db;
  await later((done) => { db = new Database(file, mode, done); });
  return does(db);
}

const picture = (options) => ({ input: { buffer: Buffer.from('x') }, composite: [], fileOut: '', debug: () => 'yours', ...options });

export const OPERATIONS = {
  // better-sqlite3
  read: () => rows('app.db'),
  readByFullPath: () => rows(path.join(HERE, 'app.db')),
  add: after(() => {
    const db = open('app.db');
    const made = db.prepare(ADD, db).run();
    db.exec("insert into todos (text) values ('four')").close();
    return [made, db.name, existsSync('app.db')];
  }),
  make: after(() => {
    const db = open('new.db');
    db.exec('create table todos (id integer primary key, text text)').exec(ADD).close();
    return existsSync('new.db');
  }),
  inMemory: () => {
    const db = open(':memory:');
    db.exec('create table todos (id integer primary key, text text)').exec(ADD);
    return [db.prepare(ALL, db).all(), db.name];
  },
  attach: after(() => {
    const db = open(path.join(HERE, 'app.db'));
    db.exec("attach 'sub/other.db' as o").exec("insert into o.todos (text) values ('there')").close();
  }),
  attachByStatement: after(() => {
    const db = open('app.db');
    db.prepare("attach 'sub/other.db' as o", db).run();
    db.exec('delete from o.todos').close();
  }),
  copyByStatement: after(() => open('app.db').exec("vacuum into 'copy.db'").close()),
  backup: after(() => {
    const db = open('app.db');
    db.backup(db, 'main', 'copy.db', true).transfer(100);
    db.close();
  }),
  missing: () => open('nothing.db', { mustExist: true }),
  nowhere: () => open('nowhere/x.db'),
  subclass: after(() => {
    class Store extends better.Database {
      constructor(file) {
        super(file, file, false, false, false, 5000, null, null);
        this.kind = 'store';
      }

      add() {
        return this.exec(ADD);
      }
    }
    const store = new Store('app.db');
    store.add().close();
    return [store.kind, store instanceof Store, store instanceof better.Database, store.constructor === Store];
  }),

  // node-sqlite3
  asynchronousRead: () => asynchronous('app.db', (db) => {
    const found = new Statement(db, ALL).all();
    db.db.close();
    return found;
  }),
  asynchronousAdd: after(() => asynchronous(path.join(HERE, 'app.db'), async (db) => {
    await later((done) => { db.exec(ADD, done); });
    await later((done) => { db.exec("attach 'sub/other.db' as o; delete from o.todos", done); });
    new Backup(db, 'copy.db');
    db.db.close();
  }, 6)),
  asynchronousNowhere: () => asynchronous('nowhere/x.db', () => 0),

  // libsql
  libsqlAdd: after(() => {
    const db = libsql.databaseOpen('app.db');
    libsql.databaseExecSync(db, ADD);
    libsql.databaseExecSync(db, "attach 'sub/other.db' as o; delete from o.todos");
    const found = libsql.databasePrepareSync(db, ALL).all();
    libsql.databaseClose(db);
    return found;
  }),

  // a folder that native code keeps
  levelPut: after(async () => {
    const db = level.db_init();
    await later((done) => { level.db_open(db, 'store', {}, done); });
    level.db_put(db, 'a', 'new');
    level.db_put(db, 'c', 'c');
    return [level.db_get(db, 'a'), level.db_get(db, 'b')];
  }),
  levelMade: after(async () => {
    const db = level.db_init();
    await later((done) => { level.db_open(db, path.join(HERE, 'made'), {}, done); });
    level.db_put(db, 'a', 'a');
  }),
  levelNowhere: () => later((done) => { level.db_open(level.db_init(), 'nowhere/store', {}, done); }),

  // pictures
  pictureMade: after(() => later((done) => { sharp.pipeline(picture({ fileOut: 'made.png' }), done); })),
  pictureOver: after(() => later((done) => { sharp.pipeline(picture({ input: { file: 'one.png' }, fileOut: path.join(HERE, 'sub', 'two.png') }), done); })),
  pictureOfTheCall: after(async () => {
    writeFileSync('one.png', 'changed');
    rmSync('sub/two.png');
    return later((done) => { sharp.pipeline(picture({ input: { file: 'one.png' }, composite: [{ input: { file: 'one.png' }, blend: 'over' }] }), done); });
  }),
  pictureInMemory: () => later((done) => { sharp.pipeline(picture({ input: { file: 'one.png' } }), done); }),
  pictureMissing: () => later((done) => { sharp.pipeline(picture({ input: { file: 'nothing.png' } }), done); }),
  pictureKept: async () => {
    const options = picture({ input: { file: 'one.png' }, fileOut: 'made.png' });
    await later((done) => { sharp.pipeline(options, done); });
    return [options.fileOut, options.input];
  },

  // what reaches nothing
  hashed: () => require('bcrypt/lib/bcrypt.node').hash('a'),
};
