// llmproof's module resolution for JavaScript and TypeScript. Its harness runs with it, and so do the tests it
// writes for findings, which find it in their folder as llmproof-resolve.mjs. Run them with:
//   node --import ./.llmproof/findings/llmproof-resolve.mjs --test .llmproof/findings/<file>
//
// It does five things Node doesn't:
// - './price' and './price.js' reach price.ts, and './services' reaches services/index.ts, the way TypeScript
//   projects write their imports;
// - a package only the program that runs the code provides gets a stand-in. That is a package the project has
//   types for (@types/vscode, say) and no code. The stand-in has each name its types export, and any use of one
//   throws, and is counted, so llmproof leaves out each input that used one. The stand-in's source holds only
//   those names, each a plain identifier, and quoted strings: nothing in the types file ever runs;
// - a name a TypeScript module exports only as a type gets a value there, undefined, after the module's own text. tsc
//   drops an import of such a name, and Node keeps it, then finds no such export; with the value, it links. Nothing
//   in the module moves, and what is added holds only those names and bindings of llmproof's own;
// - a .ts file written as an ES module runs as one in a package whose package.json says "type": "commonjs", where
//   tsc builds it to CommonJS and Node, reading it as CommonJS, stops at its first import;
// - an import of node:sqlite finds what stands in for it (_jsguard.mjs), so that a finding's test changes a copy of a
//   database: Node settles what such an import has before the guard is there, and never looks again.
//
// It uses only Node's own modules.

import { existsSync, readFileSync } from 'node:fs';
import module from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ENDINGS = ['.ts', '.mts', '.js', '.mjs', '.cjs', '.cts', '/index.ts', '/index.js', '/index.mjs'];
const TWINS = [[/\.js$/, '.ts'], [/\.mjs$/, '.mts'], [/\.cjs$/, '.cts']];
const STAND_IN = 'llmproof-host:';
const SQLITE = 'llmproof-sqlite:now';
const PACKAGE = /^(@[\w.-]+\/)?[\w.-]+$/;
const NAME = /^[A-Za-z_$][\w$]*$/;
const RESERVED = new Set(('await break case catch class const continue debugger default delete do else enum export '
  + 'extends false finally for function if implements import in instanceof interface let new null package private '
  + 'protected public return static super switch this throw true try typeof var void while with yield').split(' '));

// Shared with llmproof's harness, which reads it to tell the inputs that used a stand-in from the rest.
const host = globalThis[Symbol.for('llmproof.host')] ??= {
  touches: 0, last: null, stubs: new WeakSet(), thrown: new WeakMap(),
};

host.stub ??= (name, types, member) => {
  const use = () => {
    const record = { module: name, types, member };
    const error = new Error(`${member === 'default' ? name : `${name}.${member}`} is provided by the program that `
      + 'runs this code, and only its types are here');
    host.touches += 1;
    host.last = record;
    host.thrown.set(error, record);
    throw error;
  };
  const stub = new Proxy(function () {}, {
    apply: use, construct: use, get: use, set: use, has: use, deleteProperty: use, defineProperty: use,
    ownKeys: use, getOwnPropertyDescriptor: use, getPrototypeOf: use, setPrototypeOf: use,
    isExtensible: use, preventExtensions: use,
  });
  host.stubs.add(stub);
  return stub;
};

function candidates(specifier) {
  // './price' for price.ts, and './price.js' for price.ts: TypeScript's own name for the file it compiles
  const twins = TWINS.filter(([ending]) => ending.test(specifier)).map(([ending, ts]) => specifier.replace(ending, ts));
  return [...twins, ...ENDINGS.map((ending) => specifier + ending)];
}

export function exportNames(types) {
  // The names a declaration file exports. Only plain identifiers are kept, and none of JavaScript's reserved words.
  const found = new Set();
  const declared = /\bexport\s+(?:declare\s+)?(?:abstract\s+)?(?:const\s+enum|class|function\*?|const|let|var|enum|namespace|module|interface|type)\s+([A-Za-z_$][\w$]*)/g;
  for (const match of types.matchAll(declared)) found.add(match[1]);
  for (const match of types.matchAll(/\bexport\s+(?:type\s+)?\{([^}]*)\}/g)) {
    for (const item of match[1].split(',')) {
      const words = item.trim().replace(/^type\s+/, '').split(/\s+as\s+/);
      found.add(words[words.length - 1].trim());
    }
  }
  for (const match of types.matchAll(/\bexport\s+\*\s+as\s+([A-Za-z_$][\w$]*)/g)) found.add(match[1]);
  return [...found].filter((name) => NAME.test(name) && !RESERVED.has(name));
}

export function standIn(name, types, names) {
  // The stand-in's source. Its own bindings are s0, s1, ...; each name is only ever an export's name.
  const quoted = (text) => JSON.stringify(String(text));
  const made = (member) => `stub(${quoted(name)}, ${quoted(types)}, ${quoted(member)})`;
  const kept = names.filter((member) => NAME.test(member) && !RESERVED.has(member));
  return [
    "const stub = globalThis[Symbol.for('llmproof.host')].stub;",
    ...kept.map((member, i) => `const s${i} = ${made(member)};`),
    `export { ${kept.map((member, i) => `s${i} as ${member}`).join(', ')} };`,
    `export default ${made('default')};`,
    '',
  ].join('\n');
}

const TYPE_ONLY = /^export\s+(?:declare\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)/gm;
const VALUE = /^export\s+(?:declare\s+)?(?:default\s+)?(?:abstract\s+)?(?:async\s+)?(?:const\s+enum|class|function\*?|const|let|var|enum|namespace|module)\s+([A-Za-z_$][\w$]*)/gm;
const LISTED = /^export\s+(type\s+)?\{([^}]*)\}/gm;
// Written as an ES module: import or export where a line starts, and none of what only a CommonJS file holds
// (`module.exports`, `exports.x`, and TypeScript's `import fs = require('fs')` and `export = value`): in one of
// those, such a line is in a comment or a template.
const MODULE_SYNTAX = /^(?:import\s*(?:[\w$*{]|['"])|export\s*[\w$*{])/m;
const COMMONJS_SYNTAX = /^(?:import\s+[\w$]+\s*=\s*require\b|export\s*=|(?:module\s*\.\s*)?exports\b)/m;

export function typeOnlyNames(source) {
  // The names a TypeScript module exports only as types, at its top level (where a line starts): `export interface X`,
  // `export type X =`, and `export type { X }` or `export { type X }`; never one it also exports as a value.
  const types = new Set();
  const values = new Set();
  for (const match of source.matchAll(TYPE_ONLY)) types.add(match[1]);
  for (const match of source.matchAll(VALUE)) values.add(match[1]);
  for (const match of source.matchAll(LISTED)) {
    for (const item of match[2].split(',')) {
      const words = item.trim().replace(/^type\s+/, '').split(/\s+as\s+/);
      (match[1] || /^\s*type\s/.test(item) ? types : values).add(words[words.length - 1].trim());
    }
  }
  return [...types].filter((name) => NAME.test(name) && !RESERVED.has(name) && !values.has(name));
}

export function withTypeValues(source, names) {
  // The module's own text, then an export of the value undefined for each name, from bindings of llmproof's own.
  if (!names.length) return source;
  const bindings = names.map((name, i) => `const $llmproof$type${i} = undefined;`).join(' ');
  return `${source}\n${bindings} export { ${names.map((name, i) => `$llmproof$type${i} as ${name}`).join(', ')} };\n`;
}

function folderOf(dir, name) {
  return path.join(dir, 'node_modules', ...name.split('/'));
}

function declarations(folder) {
  // Where a types package's declarations start: its "types" (or "typings") entry, or index.d.ts.
  let entry = 'index.d.ts';
  try {
    const meta = JSON.parse(readFileSync(path.join(folder, 'package.json'), 'utf8'));
    const named = meta.types ?? meta.typings;
    if (typeof named === 'string' && named) entry = named;
  } catch {
    // no JSON there: index.d.ts, as TypeScript reads it
  }
  const file = path.resolve(folder, entry);
  return file.startsWith(folder + path.sep) && /\.d\.[cm]?ts$/.test(file) && existsSync(file) ? file : null;
}

function typesFor(specifier, parentURL) {
  // For a package that isn't installed, the declarations of @types/<package> when that is: the project has the
  // package's types and no code for it. An installed package that won't load is the project's to fix: no stand-in.
  if (!PACKAGE.test(specifier) || specifier.startsWith('@types/') || !parentURL?.startsWith('file:')) return null;
  const types = `@types/${specifier.startsWith('@') ? specifier.slice(1).replace('/', '__') : specifier}`;
  for (let dir = path.dirname(fileURLToPath(parentURL)); ; dir = path.dirname(dir)) {
    if (existsSync(path.join(folderOf(dir, specifier), 'package.json'))) return null;
    const folder = folderOf(dir, types);
    if (existsSync(path.join(folder, 'package.json'))) {
      const file = declarations(folder);
      return file ? { types, file } : null;
    }
    if (path.dirname(dir) === dir) return null;
  }
}

function sqliteNow() {
  // What node:sqlite has when your code comes to use it.
  const names = Object.keys(process.getBuiltinModule('node:sqlite')).filter((name) => NAME.test(name) && !RESERVED.has(name));
  return `const sqlite = process.getBuiltinModule('node:sqlite');\nexport default sqlite;\nexport const { ${names.join(', ')} } = sqlite;\n`;
}

module.registerHooks?.({
  resolve(specifier, context, nextResolve) {
    if (specifier === 'node:sqlite' && context.conditions?.includes?.('import')) return { url: SQLITE, format: 'module', shortCircuit: true };
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      const code = error?.code;
      // a missing file, or a folder, which Node's ES modules refuse and TypeScript reads as its index file
      if ((code === 'ERR_MODULE_NOT_FOUND' || code === 'ERR_UNSUPPORTED_DIR_IMPORT') && /^\.\.?(\/|$)/.test(specifier)) {
        for (const candidate of candidates(specifier)) {
          try {
            return nextResolve(candidate, context);
          } catch {
            // try the next name
          }
        }
        throw error;
      }
      // import gives ERR_MODULE_NOT_FOUND, require MODULE_NOT_FOUND
      const found = code === 'ERR_MODULE_NOT_FOUND' || code === 'MODULE_NOT_FOUND' ? typesFor(specifier, context.parentURL) : null;
      if (!found) throw error;
      const url = new URL(STAND_IN + encodeURIComponent(specifier));
      url.searchParams.set('types', found.types);
      url.searchParams.set('file', found.file);
      return { url: url.href, format: 'module', shortCircuit: true };
    }
  },
  load(url, context, nextLoad) {
    if (url === SQLITE) return { format: 'module', source: sqliteNow(), shortCircuit: true };
    if (!url.startsWith(STAND_IN)) {
      const loaded = nextLoad(url, context);
      const typescript = loaded.format === 'module-typescript' || loaded.format === 'commonjs-typescript';
      if (!typescript || loaded.source === undefined || loaded.source === null) return loaded;
      const source = typeof loaded.source === 'string' ? loaded.source : Buffer.from(loaded.source).toString('utf8');
      const written = loaded.format === 'commonjs-typescript' && MODULE_SYNTAX.test(source)
        && !COMMONJS_SYNTAX.test(source) ? 'module-typescript' : loaded.format;
      if (written !== 'module-typescript') return loaded;
      const names = typeOnlyNames(source);
      return { ...loaded, format: written, source: names.length ? withTypeValues(source, names) : source };
    }
    const found = new URL(url);
    const name = decodeURIComponent(found.pathname);
    const declared = exportNames(readFileSync(found.searchParams.get('file'), 'utf8'));
    return { format: 'module', source: standIn(name, found.searchParams.get('types'), declared), shortCircuit: true };
  },
});
