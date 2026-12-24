// Runs a project's operations one by one, for real in a copy of it or as llmproof runs your code, and writes how each ended:
// node run.mjs real|guarded JOB_FILE. test_jsguard.py starts it.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const real = { ...fs };
const [, , how, jobFile] = process.argv;
const job = JSON.parse(real.readFileSync(jobFile, 'utf8'));
Object.assign(process.env, job.ports, job.env);
if (job.fakes) await import('./fakes.mjs'); // before anything stands in for Node's own functions

function plain(value, root) {
  // A value as JSON holds it, with the folder the code ran in and the names Node makes up left out.
  const inner = (item) => plain(item, root);
  if (value === undefined) return { is: 'undefined' };
  if (typeof value === 'string') {
    for (const form of [pathToFileURL(root).href, root, root.split(path.sep).join('/'), JSON.stringify(root).slice(1, -1), root.toLowerCase()]) {
      value = value.split(form).join('<root>');
    }
    for (const port of Object.values(job.ports ?? {})) value = value.split(port).join('<port>');
    return value.replace(/tmp-\w{6}/g, '<tmp>');
  }
  if (typeof value === 'number' && Object.values(job.ports ?? {}).includes(String(value))) return '<port>';
  if (typeof value === 'bigint' || typeof value === 'symbol') return String(value);
  if (typeof value === 'function') return { is: 'function', name: value.name, length: value.length };
  if (value === null || typeof value !== 'object') return value;
  if (Buffer.isBuffer(value) || value instanceof Uint8Array) return { bytes: plain(Buffer.from(value).toString('latin1'), root) };
  if (value instanceof Error) return failed(value, root);
  if (value instanceof fs.Dirent) return { entry: value.name.toString(), in: inner(value.parentPath), is: kind(value) };
  if (value instanceof fs.Stats) return { is: kind(value), size: value.isDirectory() ? 0 : value.size };
  if (Array.isArray(value)) return value.map(inner);
  return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, inner(item)]));
}

function linked(root) {
  // The links the project has: a folder's name -> the folder it leads to.
  for (const [name, target] of Object.entries(job.links ?? {})) real.symlinkSync(path.join(root, target), path.join(root, name), 'junction');
}

const kind = (entry) => (entry.isFile() ? 'file' : entry.isDirectory() ? 'folder' : entry.isSymbolicLink() ? 'link' : 'other');

function failed(error, root) {
  if (!(error instanceof Error)) return { threw: String(error) };
  const found = { threw: error.name, says: plain(error.message, root) };
  for (const name of [...(job.without ? [] : ['errno']), 'code', 'syscall', 'path', 'dest', 'address', 'port', 'status', 'signal', 'killed', 'cmd', 'stdout', 'stderr', 'spawnargs']) {
    if (name in error) found[name] = plain(error[name], root);
  }
  if (error.cause) found.cause = failed(error.cause, root);
  return found;
}

async function ended(operation, root) {
  let timer;
  try {
    const value = await Promise.race([operation(), new Promise((resolve) => { timer = setTimeout(() => resolve(ended), 5000); })]);
    return value === ended ? { never: 'it did not end' } : { value: plain(value, root) };
  } catch (error) {
    return failed(error, root);
  } finally {
    clearTimeout(timer);
  }
}

let leave = (code) => process.exit(code);

async function forReal() {
  const root = path.join(job.work, 'copy');
  const filter = (from) => !(path.relative(job.checkout, from) in (job.links ?? {}));
  real.cpSync(job.checkout, root, { recursive: true, filter });
  process.chdir(root);
  const operations = await import(pathToFileURL(path.join(root, job.operations)).href);
  const found = {};
  for (const [name, operation] of Object.entries(operations.OPERATIONS)) {
    process.chdir(job.work);
    for (const entry of real.readdirSync(root)) real.rmSync(path.join(root, entry), { recursive: true, force: true });
    real.cpSync(job.checkout, root, { recursive: true, preserveTimestamps: true, filter });
    linked(root);
    process.chdir(root);
    found[name] = await ended(operation, root);
  }
  return found;
}

async function guarded() {
  const { CALL, begin, guard, loaded } = await import('./llmproof-guard.mjs');
  leave = guard({ root: job.project, copies: path.join(job.work, 'copies'), ...job.guard });
  process.on('uncaughtException', (error) => { if (CALL.exit === undefined) throw error; }); // an end of the process that comes later
  const operations = await import(pathToFileURL(path.join(job.project, job.operations)).href);
  loaded();
  const found = {};
  for (const [name, operation] of Object.entries(operations.OPERATIONS)) {
    begin(...(operations.STARTS?.(name) ?? []));
    found[name] = { ...await ended(operation, job.project), told: [...CALL.told], lacks: [...CALL.lacks.values()], exit: CALL.exit };
  }
  return found;
}

const found = how === 'real' ? await forReal() : await guarded();
real.writeFileSync(path.join(job.work, 'ended.json'), JSON.stringify(found));
leave(0);
