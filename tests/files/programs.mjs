// How a project's code starts programs, each way Node has. test_jsguard.py runs every function here twice, once for real, with a program
// that does nothing (quiet), one that fails (fails) and one that isn't there (missing), and once as llmproof runs code
// (_jsguard.mjs), where none of them starts, and compares what each gives back, or how it fails, word for word.
import childProcess, { exec as inShell, execFile, execFileSync, execSync, fork, spawn, spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { promisify } from 'node:util';

const node = process.execPath;
const require = createRequire(import.meta.url);

const events = (child, more = () => undefined) => new Promise((resolve) => {
  // What a child process tells, in turn, until it closes.
  const found = [];
  for (const name of ['spawn', 'error', 'exit', 'close', 'disconnect']) {
    child.on(name, (...args) => {
      found.push([name, ...args]);
      if (name === 'close') resolve({ found, ...more(child), exitCode: child.exitCode, signalCode: child.signalCode, killed: child.killed });
    });
  }
});

const told = (child) => {
  // The same, with what it writes.
  const written = { stdout: '', stderr: '' };
  for (const name of ['stdout', 'stderr']) child[name]?.on('data', (chunk) => { written[name] += chunk; });
  return events(child, () => written);
};

const called = (start) => new Promise((resolve) => { start((...args) => resolve(args)); });
const less = ({ pid, ...rest }) => rest; // no two processes have one number
const shape = (error) => ({ name: error.name, message: error.message.split('\n')[0], status: error.status, code: error.code, signal: error.signal });

export const STARTS = (name) => (name.startsWith('fails') ? [1, ''] : name.startsWith('missing') ? [null, ''] : [0, '']);

export const OPERATIONS = {
  quietSpawn: () => told(spawn(node, ['quiet.mjs'])),
  quietSpawnNoArguments: () => { const child = spawn(node, { stdio: ['ignore', 'pipe', 'pipe'] }); child.kill(); return [child.spawnfile === node, child.spawnargs.length]; },
  quietSpawnStreams: () => {
    const child = spawn(node, ['quiet.mjs'], { stdio: ['pipe', 'ignore', 'pipe'] });
    return events(child, () => ({ stdin: child.stdin?.constructor?.name === 'Object', stdout: child.stdout, stderr: child.stderr !== null, stdio: child.stdio.length }));
  },
  quietSpawnInherit: () => { const child = spawn(node, ['quiet.mjs'], { stdio: 'inherit' }); return events(child, () => ({ streams: [child.stdin, child.stdout, child.stderr] })); },
  quietSpawnIgnore: () => events(spawn(node, ['quiet.mjs'], { stdio: 'ignore', detached: true })),
  quietSpawnShell: () => told(spawn('node quiet.mjs', { shell: true })),
  quietSpawnGiven: () => { const child = spawn(node, ['quiet.mjs']); child.stdin.write('one'); child.stdin.end('two'); return told(child); },
  quietSpawnEncoding: () => { const child = spawn(node, ['quiet.mjs']); child.stdout.setEncoding('utf8'); return told(child); },
  quietSpawnUnref: () => { const child = spawn(node, ['quiet.mjs'], { detached: true, stdio: 'ignore' }); child.unref(); child.ref(); return events(child); },
  quietSpawnSync: () => less(spawnSync(node, ['quiet.mjs'])),
  quietSpawnSyncText: () => less(spawnSync(node, ['quiet.mjs'], { encoding: 'utf8' })),
  quietSpawnSyncShell: () => less(spawnSync('node', ['quiet.mjs'], { shell: true, encoding: 'utf8' })),
  quietSpawnSyncInherit: () => less(spawnSync(node, ['quiet.mjs'], { stdio: 'inherit' })),
  quietSpawnSyncSome: () => less(spawnSync(node, ['quiet.mjs'], { stdio: ['ignore', 'pipe', 'ignore'], encoding: 'utf8' })),
  quietExec: () => called((done) => inShell('node quiet.mjs', done)),
  quietExecOptions: () => called((done) => inShell('node quiet.mjs', { encoding: 'buffer', env: process.env }, done)),
  quietExecPromised: () => promisify(inShell)('node quiet.mjs'),
  quietExecEvents: () => events(inShell('node quiet.mjs')),
  quietExecRequired: () => promisify(require('child_process').exec)('node quiet.mjs'),
  quietExecFile: () => called((done) => execFile(node, ['quiet.mjs'], done)),
  quietExecFileOptions: () => called((done) => execFile(node, ['quiet.mjs'], { cwd: '.' }, done)),
  quietExecFilePromised: () => promisify(execFile)(node, ['quiet.mjs']),
  quietExecFilePromisedChild: async () => { const started = promisify(execFile)(node, ['quiet.mjs']); const file = started.child?.spawnfile === node; await started; return file; },
  quietExecSync: () => execSync('node quiet.mjs'),
  quietExecSyncText: () => execSync('node quiet.mjs', { encoding: 'utf8' }),
  quietExecSyncInherit: () => execSync('node quiet.mjs', { stdio: 'inherit' }),
  quietExecSyncTrimmed: () => execSync('node quiet.mjs').toString().trim(),
  quietExecFileSync: () => execFileSync(node, ['quiet.mjs']),
  quietExecFileSyncText: () => execFileSync(node, ['quiet.mjs'], { encoding: 'utf-8' }),
  quietExecFileSyncIgnore: () => execFileSync(node, ['quiet.mjs'], { stdio: 'ignore' }),
  quietExecFileSyncGiven: () => execFileSync(node, ['quiet.mjs'], { input: 'hello', encoding: 'utf8' }),
  quietFork: () => events(fork('quiet.mjs')),
  quietForkOptions: () => { const child = fork('./quiet.mjs', ['a'], { silent: true }); return events(child, () => ({ stdout: child.stdout !== null, connected: child.connected })); },
  quietForkSend: async () => {
    const child = fork('quiet.mjs');
    const was = child.connected;
    const sent = typeof child.send({ hello: 1 });
    await events(child);
    return [was, sent, child.connected];
  },
  quietKill: async () => { const child = spawn(node, ['quiet.mjs']); await events(child); return [child.kill(), child.killed]; },
  quietIsAChild: async () => { const child = spawn(node, ['quiet.mjs']); const is = [child instanceof childProcess.ChildProcess, typeof child.pid]; await events(child); return is; },
  quietAsyncDispose: async () => { const child = spawn(node, ['quiet.mjs']); await events(child); return typeof child[Symbol.dispose]; },

  failsSpawn: () => told(spawn(node, ['fails.mjs'])),
  failsSpawnSync: () => less(spawnSync(node, ['fails.mjs'], { encoding: 'utf8' })),
  failsExec: () => called((done) => inShell('node fails.mjs', done)),
  failsExecPromised: () => promisify(inShell)('node fails.mjs'),
  failsExecFile: () => called((done) => execFile(node, ['fails.mjs'], done)),
  failsExecFilePromised: () => promisify(execFile)(node, ['fails.mjs']),
  failsExecSync: () => execSync('node fails.mjs', { stdio: 'pipe' }),
  failsExecSyncText: () => execSync('node fails.mjs', { stdio: 'pipe', encoding: 'utf8' }),
  failsExecFileSync: () => execFileSync(node, ['fails.mjs'], { stdio: 'pipe' }),
  failsFork: () => events(fork('fails.mjs', [], { silent: true })),

  missingSpawn: () => events(spawn('llmproof-nope', ['a', 'b'])),
  missingSpawnUnheard: () => new Promise((resolve) => { spawn('llmproof-nope').on('error', (error) => resolve([error.code, error.message])); }),
  missingSpawnSync: () => less(spawnSync('llmproof-nope', ['a'])),
  missingExec: async () => { const [error, stdout] = await called((done) => inShell('llmproof-nope a', done)); return [shape(error), stdout]; },
  missingExecFile: () => called((done) => execFile('llmproof-nope', ['a'], done)),
  missingExecFilePromised: () => promisify(execFile)('llmproof-nope', ['a']),
  missingExecSync: () => { try { return execSync('llmproof-nope a', { stdio: 'pipe' }); } catch (error) { return shape(error); } },
  missingExecFileSync: () => execFileSync('llmproof-nope', ['a']),

  // ---------------------------------------------------------------- what Node says no to, before it starts anything
  quietWrong: () => spawn(),
  quietWrongName: () => spawnSync(''),
  quietWrongArguments: () => spawn(node, 'quiet.mjs'),
  quietWrongOptions: () => execFile(node, ['quiet.mjs'], 7),
  quietWrongFolder: () => less(spawnSync(node, ['quiet.mjs'], { cwd: 'nope' })),
};
