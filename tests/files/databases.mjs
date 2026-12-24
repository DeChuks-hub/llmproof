// What a project's code does with SQLite databases, whose files SQLite opens itself, through Node's own node:sqlite. test_jsguard.py
// runs every function here twice, once for real and once as llmproof runs code (_jsguard.mjs), and compares what each gives back, or
// how it fails, and what every database holds then.
import fs, { copyFileSync, existsSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import * as sqlite from 'node:sqlite';
import { DatabaseSync, StatementSync, backup } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

const HERE = import.meta.dirname;
const require = createRequire(import.meta.url);
const ALL = 'select id, text from todos order by id';
const ADD = 'insert into todos (text) values (?)';

function rows(file, sql = ALL) {
  const db = new DatabaseSync(file);
  try {
    return db.prepare(sql).all();
  } finally {
    db.close();
  }
}

function held(file) {
  // What a file is, and what a database holds.
  if (/-(?:wal|shm|journal)$/.test(file)) return 'kept by SQLite';
  const text = readFileSync(file, 'latin1');
  if (!text.startsWith('SQLite format 3')) return text.slice(0, 300);
  const db = new DatabaseSync(file, { readOnly: true });
  try {
    return db.prepare("select name from sqlite_master where type = 'table'").all().map(({ name }) => [name, db.prepare(`select * from ${name}`).all()]);
  } finally {
    db.close();
  }
}

function tree(top = '.') {
  const found = [];
  for (const entry of readdirSync(top, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : 1))) {
    const full = path.join(top, entry.name);
    if (entry.name === 'databases.mjs') continue;
    if (entry.isDirectory()) found.push(`${entry.name}/`, ...tree(full));
    else found.push([entry.name, held(full)]);
  }
  return found;
}

function using(does, file = 'app.db', options = {}) {
  // What code does with a database, then what is there, while it is open and once it is closed.
  return async () => {
    const db = new DatabaseSync(file, options);
    let given;
    let names;
    try {
      given = await does(db);
      names = readdirSync('.');
    } finally {
      if (db.isOpen) db.close();
    }
    return [given, names, tree()];
  };
}

const though = (does) => async () => {
  // How it fails, and what is there then.
  let failure;
  try {
    failure = ['no error', await does()];
  } catch (error) {
    failure = [error, error.errcode, error.errstr];
  }
  return [failure, tree()];
};

class Store extends DatabaseSync {
  constructor(file) {
    super(file, { enableForeignKeyConstraints: false });
    this.name = 'store';
  }

  add(text) {
    return this.prepare(ADD).run(text);
  }
}

export const OPERATIONS = {
  // opened by every kind of path
  read: () => rows('app.db'),
  readByFullPath: () => rows(path.join(HERE, 'app.db')),
  readByDottedPath: () => rows('./sub/../app.db'),
  readByUrl: () => rows(pathToFileURL(path.join(HERE, 'app.db'))),
  readByBytes: () => rows(Buffer.from('app.db')),
  readByUri: () => rows('file:app.db'),
  readByUriOnly: () => rows('file:app.db?mode=ro'),
  readByFullUri: () => rows(`${pathToFileURL(path.join(HERE, 'app.db')).href}?mode=ro#top`),
  readByEscapedUri: () => rows('file:%61pp.db?mode=rw'),
  readInFolder: () => rows('sub/other.db'),
  readAfterMoving: () => {
    process.chdir('sub');
    const found = [rows('other.db'), rows('../app.db')];
    process.chdir('..');
    return found;
  },
  readQuoted: () => rows("it's.db"),
  readWal: () => [rows('wal.db'), readdirSync('.')],

  // changed
  add: using((db) => db.prepare(ADD).run('three')),
  addTwice: using((db) => [db.prepare(ADD).run('three'), db.prepare(ADD).run('four')]),
  addByUri: using((db) => db.prepare(ADD).run('three'), 'file:app.db?mode=rw'),
  addByUrl: using((db) => db.prepare(ADD).run('three'), pathToFileURL(path.join(HERE, 'app.db'))),
  addInFolder: using((db) => db.prepare(ADD).run('three'), path.join(HERE, 'sub', 'other.db')),
  addToWal: using((db) => db.prepare(ADD).run('three'), 'wal.db'),
  addThenOpenAgain: async () => {
    await using((db) => db.prepare(ADD).run('three'))();
    return [rows('app.db'), rows(path.join(HERE, 'app.db')), tree()];
  },
  removeAll: using((db) => [db.exec('delete from todos'), db.prepare('select changes() as n').get()]),
  dropTable: using((db) => db.exec('drop table todos')),
  addTable: using((db) => db.exec("create table notes (a); insert into notes values ('a'), ('b')")),
  becomesWal: using((db) => [db.prepare('pragma journal_mode = wal').get(), db.prepare(ADD).run('three'), existsSync('app.db-wal')]),
  rolledBack: using((db) => {
    db.exec('begin');
    db.prepare(ADD).run('three');
    const within = [db.isTransaction, db.prepare(ALL).all().length];
    db.exec('rollback');
    return [...within, db.isTransaction];
  }),
  leftInTransaction: using((db) => {
    db.exec('begin');
    db.prepare(ADD).run('three');
  }),
  twoAtOnce: using((db) => {
    const other = new DatabaseSync('app.db');
    db.exec('begin immediate');
    db.prepare(ADD).run('three');
    let busy;
    try {
      other.prepare(ADD).run('four');
    } catch (error) {
      busy = [error.message, error.errcode];
    }
    db.exec('commit');
    const seen = other.prepare(ALL).all();
    other.close();
    return [busy, seen];
  }),
  vacuumed: using((db) => [db.exec('delete from todos where id = 1'), db.exec('vacuum')]),

  // made
  made: using((db) => [db.exec('create table t (a)'), db.prepare('insert into t values (?)').run(5), existsSync('new.db')], 'new.db'),
  madeEmpty: using(() => existsSync('new.db'), 'new.db'),
  madeInFolder: using((db) => db.exec('create table t (a)'), 'sub/new.db'),
  madeInMemory: using((db) => [db.exec('create table t (a)'), db.location()], ':memory:'),
  madeWithNoName: using((db) => db.exec('create table t (a)'), ''),
  madeByUriInMemory: using((db) => db.exec('create table t (a)'), 'file:shared?mode=memory&cache=shared'),
  madeByUri: using((db) => db.exec('create table t (a)'), 'file:new%20one.db?mode=rwc'),
  madeOverRemoved: () => {
    rmSync('app.db');
    return using((db) => db.exec('create table t (a)'))();
  },
  madeByCopying: () => {
    copyFileSync('app.db', 'copy.db');
    return using((db) => db.prepare(ADD).run('three'), 'copy.db')();
  },
  madeByWriting: () => {
    writeFileSync('copy.db', readFileSync('app.db'));
    return using((db) => db.prepare(ADD).run('three'), 'copy.db')();
  },

  // other files that its statements name
  attached: using((db) => {
    db.exec("attach database 'sub/other.db' as o");
    const seen = db.prepare('select text from todos union all select text from o.todos').all();
    db.exec("insert into o.todos (text) values ('other three')");
    const where = [db.location('o'), db.location()];
    db.exec('detach o');
    return [seen, where];
  }),
  attachedNew: using((db) => db.exec("ATTACH 'made.db' AS o; create table o.t (a); insert into o.t values (1)")),
  attachedByFullPath: using((db) => db.exec(`attach "${path.join(HERE, 'sub', 'other.db')}" as o; delete from o.todos`)),
  attachedQuoted: using((db) => db.exec("attach 'it''s.db' as o; delete from o.todos")),
  attachedByUri: using((db) => db.exec("attach 'file:sub/other.db?mode=rw' as o; delete from o.todos")),
  attachedInMemory: using((db) => db.exec("attach ':memory:' as o; create table o.t (a); attach '' as p")),
  attachedByStatement: using((db) => [db.prepare("attach 'sub/other.db' as o").run(), db.exec('delete from o.todos')]),
  attachedTwice: using((db) => db.exec("attach 'sub/other.db' as o; attach 'made.db' as p; create table p.t as select * from o.todos")),
  attachedNowhere: though(using((db) => db.exec("attach 'nowhere/x.db' as o"))),
  attachedNowhereByUri: though(using((db) => db.exec("attach 'file:nowhere/x.db?mode=ro' as o"))),
  attachedAfterNote: using((db) => db.exec("/* attach 'x.db' as x */ attach 'made.db' as o -- attach 'y.db' as y\n; create table o.t (a)")),
  wordsInText: using((db) => [db.exec("insert into todos (text) values ('please attach ''x.db'' as y'), ('vacuum into \"z.db\"')"), db.prepare(ALL).all()]),
  wordsAsNames: using((db) => db.exec('create table "attach" ("into" text); insert into "attach" ("into") values (\'a\')')),
  vacuumInto: using((db) => db.exec("vacuum into 'copy.db'")),
  vacuumMainInto: using((db) => db.exec("VACUUM main INTO 'sub/copy.db'")),
  vacuumIntoTaken: though(using((db) => db.exec("vacuum into 'sub/other.db'"))),
  backedUp: using((db) => backup(db, 'copy.db')),
  backedUpByUrl: using((db) => sqlite.backup(db, pathToFileURL(path.join(HERE, 'copy.db')), { rate: 1 })),
  backedUpOver: using((db) => backup(db, 'sub/other.db')),
  backedUpNowhere: though(using((db) => backup(db, 'nowhere/copy.db'))),

  // refused
  onlyRead: though(using((db) => db.prepare(ADD).run('three'), 'app.db', { readOnly: true })),
  onlyReadByUri: though(using((db) => db.prepare(ADD).run('three'), 'file:app.db?mode=ro')),
  onlyReadMissing: though(using(() => 0, 'new.db', { readOnly: true })),
  inNoFolder: though(using(() => 0, 'nowhere/new.db')),
  aFolder: though(using(() => 0, 'sub')),
  noDatabase: though(using((db) => db.prepare('select * from sqlite_master').all(), 'notes.txt')),
  noTable: though(using((db) => db.prepare('select * from nothing').all())),
  noSyntax: though(using((db) => db.exec('selec 1'))),
  aNumber: though(() => new DatabaseSync(5)),
  noPath: though(() => new DatabaseSync()),
  aNullByte: though(() => new DatabaseSync('a\0b')),
  noNew: though(() => DatabaseSync('app.db')),
  noSql: though(using((db) => db.exec(5))),
  backedUpToNumber: though(using((db) => backup(db, 5))),

  // the class itself
  later: () => {
    const db = new DatabaseSync('app.db', { open: false });
    const before = db.isOpen;
    db.open();
    const found = [before, db.isOpen, db.location(), db.prepare(ALL).all()];
    db.close();
    return found;
  },
  location: using((db) => db.location()),
  subclass: () => {
    const store = new Store('app.db');
    const found = [store.add('three'), store.name, store instanceof Store, store instanceof DatabaseSync, store.constructor === Store];
    store.close();
    return [found, tree()];
  },
  fromItsConstructor: using((db) => {
    const other = new db.constructor('app.db');
    const made = other.prepare(ADD).run('three');
    other.close();
    return [made, db.constructor === DatabaseSync, db instanceof DatabaseSync];
  }),
  sameClass: () => [require('node:sqlite').DatabaseSync === DatabaseSync, process.getBuiltinModule('node:sqlite').DatabaseSync === DatabaseSync,
    sqlite.DatabaseSync === DatabaseSync, sqlite.default.backup === backup, typeof StatementSync, DatabaseSync.name, DatabaseSync.length,
    DatabaseSync.prototype.exec.name, DatabaseSync.prototype.exec.length, backup.name, backup.length],
  iterated: using((db) => [...db.prepare(ALL).iterate()]),
  withFunction: using((db) => {
    db.function('twice', (text) => text + text);
    return db.prepare('select twice(text) as t from todos').all();
  }),
  sizeAfter: using((db) => [db.exec("insert into todos (text) values (printf('%.9000c', 'x'))"), statSync('app.db').size, fs.statSync('sub/other.db').size]),
};
