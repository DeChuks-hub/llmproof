// What stands in for packages' native code in test_jsguard.py: it opens the files it is given itself, as the real code does, past
// anything that stands in for node:fs later. run.mjs loads it first.
import fs from 'node:fs';
import path from 'node:path';

const { closeSync, existsSync, mkdirSync, openSync, readFileSync, writeSync } = fs;
const { DatabaseSync } = process.getBuiltinModule('node:sqlite'); // an import would settle what later ones find
const { close, exec, prepare } = DatabaseSync.prototype;

function write(file, text) {
  const number = openSync(file, 'w');
  writeSync(number, text);
  closeSync(number);
}

class Database { // better-sqlite3's, with its arguments
  constructor(filename, given, anonymous, readonly, mustExist) {
    if (mustExist && !existsSync(filename)) throw new Error('unable to open database file');
    this.db = new DatabaseSync(filename, { readOnly: readonly });
    Object.defineProperty(this, 'name', { value: given, enumerable: true });
  }

  exec(sql) {
    exec.call(this.db, sql);
    return this;
  }

  prepare(sql, database) {
    return Object.assign(prepare.call(this.db, sql), { database });
  }

  backup(database, name, file) {
    exec.call(this.db, `vacuum ${name} into '${file.replaceAll("'", "''")}'`);
    return { transfer: () => ({ remainingPages: 0 }) };
  }

  close() {
    close.call(this.db);
  }
}

class Asynchronous { // node-sqlite3's, which calls back
  constructor(filename, mode, done) {
    process.nextTick(() => {
      try {
        this.db = new DatabaseSync(filename, { readOnly: mode === 1 });
        this.filename = filename;
        done?.call(this, null);
      } catch (error) {
        done?.call(this, Object.assign(new Error(`SQLITE_CANTOPEN: ${error.message} ${filename}`), { errno: 14, code: 'SQLITE_CANTOPEN' }));
      }
    });
  }

  exec(sql, done) {
    process.nextTick(() => {
      exec.call(this.db, sql);
      done.call(this, null);
    });
    return this;
  }
}

class Statement {
  constructor(database, sql) {
    this.statement = prepare.call(database.db, sql);
  }

  all(...args) {
    return this.statement.all(...args);
  }
}

class Backup {
  constructor(database, file) {
    exec.call(database.db, `vacuum into '${file.replaceAll("'", "''")}'`);
  }
}

const reaches = (name) => () => { write(path.join(process.env.FAKES_REACH, 'reached'), name); };

const FAKES = {
  'better_sqlite3.node': () => ({ Database, isInitialized: false }),
  'node_sqlite3.node': () => ({ Database: Asynchronous, Statement, Backup, OPEN_READONLY: 1, VERSION: '3.44.2' }),
  'libsql.node': () => ({
    databaseOpen: (file) => new DatabaseSync(file),
    databaseExecSync: (db, sql) => exec.call(db, sql),
    databasePrepareSync: (db, sql) => prepare.call(db, sql),
    databaseClose: (db) => close.call(db),
  }),
  'classic-level.node': () => ({
    db_init: () => ({}),
    db_open(context, folder, options, done) {
      if (!existsSync(path.dirname(folder))) return process.nextTick(done, new Error(`IO error: ${folder}/LOCK: The system cannot find the path specified.`));
      if (!existsSync(folder)) mkdirSync(folder);
      Object.assign(context, { folder });
      write(path.join(folder, 'LOCK'), '');
      return process.nextTick(done, null);
    },
    db_put: ({ folder }, key, value) => write(path.join(folder, `${key}.ldb`), value),
    db_get: ({ folder }, key) => readFileSync(path.join(folder, `${key}.ldb`), 'utf8'),
  }),
  'sharp-any.node': () => ({
    pipeline(options, done) {
      const files = [options.input, ...options.composite.map((one) => one.input)];
      const missing = files.find((one) => one.file && !existsSync(one.file));
      if (missing) return process.nextTick(done, new Error(`Input file is missing: ${missing.file}`));
      const made = files.map((one) => (one.file ? readFileSync(one.file, 'latin1') : one.buffer.toString('latin1'))).join('+');
      if (options.fileOut) write(options.fileOut, made);
      return process.nextTick(done, null, Buffer.from(options.fileOut ? '' : made), { size: made.length, given: options.debug() });
    },
  }),
  'query_engine-any.dll.node': () => ({ QueryEngine: class { constructor() { reaches('prisma')(); } }, version: () => '1' }),
  'pty.node': () => ({ fork: reaches('pty'), open: reaches('pty') }),
  'keytar.node': () => ({ setPassword: reaches('keytar'), getPassword: reaches('keytar') }),
  'bcrypt.node': () => ({ hash: (text) => `hash of ${text}` }), // reaches nothing: it is let
};

process.dlopen = (module, file) => { module.exports = FAKES[path.basename(file)](); };
