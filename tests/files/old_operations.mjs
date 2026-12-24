// What code of the old commit finds in its project, by every way in. test_jsguard.py runs every function here twice, in a real checkout
// of that commit and as llmproof runs the old version (_jsguard.mjs), and compares what each gives back, or how it fails.
import fs, { existsSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import * as promises from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';

const HERE = import.meta.dirname;
const require = createRequire(import.meta.url);
const slashes = (text) => text.split(path.sep).join('/');
const text = (file) => readFileSync(file, 'utf8');
const ordered = (list) => [...list].sort((a, b) => (String(a.name ?? a) < String(b.name ?? b) ? -1 : 1));

function tree(top = '.') {
  // Every folder with what it holds, less the modules.
  const found = [];
  for (const entry of ordered(readdirSync(top, { withFileTypes: true }))) {
    const full = path.join(top, entry.name);
    if (entry.isDirectory()) found.push(`${slashes(full)}/`, ...tree(full));
    else if (!/\.[cm]?js$/.test(entry.name)) found.push([slashes(full), text(full)]);
  }
  return found;
}

const failed = async (does) => {
  try {
    return ['there', await does()];
  } catch (error) {
    return [error.name, error.code, error.message];
  }
};

export const OPERATIONS = {
  // ---------------------------------------------------------------- the modules it imports
  aChangedModule: async () => { const a = await import('./pkg/a.mjs'); return [a.VERSION, a.where(), Object.keys(a)]; },
  aChangedModuleInFull: async () => (await import(new URL('./pkg/a.mjs', import.meta.url).href)).VERSION,
  anUnchangedModule: async () => { const same = await import('./pkg/same.mjs'); return [same.VERSION, same.fromChanged]; },
  aRemovedModule: async () => { const gone = await import('./pkg/gone.mjs'); return [gone.WHAT, gone.where]; },
  aRemovedModuleOfARemovedFolder: async () => (await import('./old_folder/deep/m.mjs')).WHAT,
  anAddedModule: () => failed(() => import('./pkg/fresh.mjs')),
  anAddedModuleOfAnAddedFolder: () => failed(() => import('./new_folder/in/n.mjs')),
  aModuleThatIsAFolderNow: async () => (await import('./util.mjs')).WHAT,
  aFolderThatIsAModuleNow: async () => (await import('./conf/index.mjs')).WHAT,
  whereItsModulesAre: async () => ['./pkg/a.mjs', './pkg/gone.mjs', './pkg/nope.mjs'].map((name) => import.meta.resolve(name)),
  aModuleOfTheBuild: async () => (await import('./dist/built.mjs')).BUILT, // which git doesn't keep
  byItsPackagesOwnNames: async () => [(await import('#version')).VERSION, (await import('app/gone')).WHAT],
  aPackage: async () => [(await import('dep')).default, require('dep')],
  itsError: async () => {
    const { breaks } = await import('./pkg/a.mjs');
    try {
      return breaks();
    } catch (error) {
      return error.stack.split('\n').slice(0, 2);
    }
  },

  // ---------------------------------------------------------------- the modules it requires
  aChangedRequire: () => { const a = require('./cjs/a'); return [a.VERSION, a.b, a.file, a.folder]; },
  aRemovedRequire: () => require('./cjs/gone').WHAT,
  aRemovedFolderRequired: () => require('./cjs/lib').WHAT,
  anAddedRequire: () => failed(() => require('./cjs/fresh')),
  aRequiredJson: () => [require('./data/changed.json'), require('./data/gone.json')],
  whereItRequiresFrom: () => [require.resolve('./cjs/gone'), require.resolve('./cjs/lib'), require.resolve('./cjs/same.cjs')],
  whatRequireCannotFind: () => failed(() => require.resolve('./cjs/fresh')),

  // ---------------------------------------------------------------- the files it reads
  aChangedFile: () => [text('data/changed.json'), text(path.join(HERE, 'data', 'changed.json')), statSync('data/changed.json')],
  aRemovedFile: () => [text('data/gone.json'), existsSync('data/gone.json')],
  aRemovedFolder: () => [text('old_folder/deep/z.txt'), existsSync('old_folder'), readdirSync('old_folder'), statSync('old_folder/deep').isDirectory()],
  anAddedFile: () => failed(() => text('data/added.json')),
  anAddedFolder: () => [existsSync('new_folder'), existsSync('new_folder/in'), existsSync('templates/new')],
  whatItListsOfAFolder: () => ordered(readdirSync('data')),
  everythingListed: () => ordered(readdirSync('.', { recursive: true }).map(slashes).filter((name) => !/node_modules/.test(name))),
  everythingHeld: () => tree('data').concat(tree('templates'), tree('old_folder'), tree('notes')),
  byPattern: () => ordered(fs.globSync('{data,templates,old_folder,new_folder}/**/*').map(slashes)),
  besideAModule: async () => (await import('./pkg/a.mjs')).beside(),
  later: () => Promise.all(['data/changed.json', 'data/gone.json', 'data/same.json', 'local.txt', 'notes/today.txt'].map((name) => promises.readFile(name, 'utf8'))),
  itsRealPath: () => [fs.realpathSync('data/gone.json'), fs.realpathSync('old_folder/deep')],

  // ---------------------------------------------------------------- and those it changes
  changesOne: () => { fs.appendFileSync('data/changed.json', '!'); return text('data/changed.json'); },
  changesARemovedOne: () => { writeFileSync('data/gone.json', '{}'); return [text('data/gone.json'), ordered(readdirSync('data'))]; },
  makesTheAddedOne: () => { writeFileSync('data/added.json', 'mine'); return [text('data/added.json'), ordered(readdirSync('data'))]; },
  makesTheAddedFolder: () => { fs.mkdirSync('new_folder'); writeFileSync('new_folder/x', 'x'); return [readdirSync('new_folder'), existsSync('new_folder/in')]; },
  writesInARemovedFolder: () => { writeFileSync('old_folder/deep/y.txt', 'y'); return tree('old_folder'); },
  movesARemovedFolder: () => { fs.renameSync('old_folder', 'moved'); return [tree('moved'), existsSync('old_folder')]; },
  copiesAFolder: () => { fs.cpSync('data', 'copy', { recursive: true }); return tree('copy'); },
  removesAFolder: () => { fs.rmSync('data', { recursive: true }); return [existsSync('data'), existsSync('data/changed.json')]; },
};
