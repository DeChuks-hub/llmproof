// llmproof's module resolution for JavaScript and TypeScript. Its harness runs with it, and so do the tests it
// writes for findings, which find it in their folder as llmproof-resolve.mjs. Run them with:
//   node --import ./.llmproof/findings/llmproof-resolve.mjs --test .llmproof/findings/<file>
//
// It does what Node doesn't, and your build does:
// - './price' and './price.js' reach price.ts, and './services' reaches services/index.ts, the way TypeScript
//   projects write their imports; '@/lib/price' reaches the file your tsconfig.json says it stands for ("paths");
// - a stylesheet, a picture, a font or a text that your code imports is what a build makes of it: a class's own name,
//   the file's address, its text;
// - your TypeScript and JSX is compiled by your project's own compiler (typescript, or the one that jiti holds),
//   where Node can't run it as it is written: JSX, decorators, a type imported from a package like a value. Each file
//   becomes a CommonJS module, as tests of such code run it, with a source map, so that an error names your own line;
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

import { createHash } from 'node:crypto';
import fs, { existsSync, readFileSync, realpathSync, statSync } from 'node:fs';
import module from 'node:module';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const COMPILE = process.env.LLMPROOF_COMPILE !== undefined; // whether your project's own compiler reads your files
const KEPT = process.env.LLMPROOF_COMPILE; // the folder that keeps what it made of each, for the other runs of one check
delete process.env.LLMPROOF_COMPILE; // it says nothing to your code
const { readFileSync: readKept, renameSync, writeFileSync } = fs; // Node's own, whatever llmproof's guard puts in their place
const ENDINGS = ['.ts', '.tsx', '.mts', '.js', '.jsx', '.mjs', '.cjs', '.cts', '.json',
  '/index.ts', '/index.tsx', '/index.js', '/index.jsx', '/index.mjs'];
const TWINS = [[/\.js$/, '.ts'], [/\.jsx?$/, '.tsx'], [/\.mjs$/, '.mts'], [/\.cjs$/, '.cts']];
const STAND_IN = 'llmproof-host:';
const MADE = 'llmproof-made:';
const SQLITE = 'llmproof-sqlite:now';
const PACKAGE = /^(@[\w.-]+\/)?[\w.-]+$/;
const NAME = /^[A-Za-z_$][\w$]*$/;
const RESERVED = new Set(('await break case catch class const continue debugger default delete do else enum export '
  + 'extends false finally for function if implements import in instanceof interface let new null package private '
  + 'protected public return static super switch this throw true try typeof var void while with yield').split(' '));

// Shared with llmproof's harness, which reads it to tell the inputs that used a stand-in from the rest.
const host = globalThis[Symbol.for('llmproof.host')] ??= {
  touches: 0, last: null, stubs: new WeakSet(), thrown: new WeakMap(), compiled: new Map(),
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

// ---- the names your project gives its own files

const CONFIGS = new Map(); // by folder, what the tsconfig.json or jsconfig.json that holds there says

function loose(text) {
  // JSON as tsconfig.json has it: with comments, and a comma after the last item
  const kept = (part) => (part[0] === '"' ? part : '');
  return JSON.parse(text.replace(/"(?:[^"\\]|\\.)*"|\/\/[^\n]*|\/\*[^]*?\*\/|^\uFEFF/g, kept).replace(/"(?:[^"\\]|\\.)*"|,(?=\s*[}\]])/g, kept));
}

function configAt(file, seen = new Set()) {
  // The compilerOptions of a tsconfig.json, with those it takes from others, and the folder its "paths" start in (from).
  let own;
  try {
    own = seen.has(file) ? {} : loose(readFileSync(file, 'utf8'));
  } catch {
    return {}; // none there, or none that can be read
  }
  seen.add(file);
  const here = path.dirname(file);
  const other = (name) => {
    if (/^\.|^[A-Za-z]:|^\//.test(name)) {
      const full = path.resolve(here, name);
      return [full, `${full}.json`, path.join(full, 'tsconfig.json')].find(isFile);
    }
    for (const asked of [name, `${name}.json`, `${name}/tsconfig.json`]) {
      try {
        return module.createRequire(file).resolve(asked);
      } catch {
        // not by this name
      }
    }
    return undefined;
  };
  const options = own.compilerOptions ?? {};
  let found = {};
  for (const name of [own.extends ?? []].flat()) found = { ...found, ...configAt(other(name) ?? '', seen) };
  found = { ...found, ...options };
  if (options.baseUrl) found.baseUrl = path.resolve(here, options.baseUrl);
  if (options.paths) found.from = here;
  for (const { path: name } of own.references ?? []) found = { ...configAt(other(name) ?? '', seen), ...found }; // Vite's own template
  return found;
}

function configFor(folder) {
  if (!CONFIGS.has(folder)) {
    const file = ['tsconfig.json', 'jsconfig.json'].map((name) => path.join(folder, name)).find(isFile);
    const above = path.dirname(folder);
    CONFIGS.set(folder, file ? configAt(file) : above === folder ? {} : configFor(above));
  }
  return CONFIGS.get(folder);
}

function isFile(name) {
  return statSync(name, { throwIfNoEntry: false })?.isFile() === true;
}

const existing = (full) => [full, ...candidates(full)].find(isFile);

function declaring(full) {
  // As `existing`, for one who reads types: TypeScript's own file, else the declarations beside the code (price.d.ts, for price.js)
  const found = existing(full);
  if (/\.[cm]?tsx?$/.test(found ?? '')) return found;
  const plain = full.replace(/\.[cm]?jsx?$/, '');
  return [`${plain}.d.ts`, `${plain}.d.mts`, `${plain}.d.cts`, path.join(full, 'index.d.ts')].find(isFile) ?? found;
}

function aliased(specifier, parent, find = existing) {
  // The file that a name of your project's own stands for, by the "paths" of its tsconfig.json: the closest pattern first.
  const { paths = {}, baseUrl, from } = configFor(path.dirname(parent));
  const matches = [];
  for (const [pattern, targets] of Object.entries(paths)) {
    const [before, after] = pattern.split('*');
    if (after === undefined ? specifier === pattern
      : specifier.length >= before.length + after.length && specifier.startsWith(before) && specifier.endsWith(after)) {
      const star = after === undefined ? '' : specifier.slice(before.length, specifier.length - after.length);
      matches.push({ close: after === undefined ? Infinity : before.length, targets, star });
    }
  }
  for (const { targets, star } of matches.sort((a, b) => b.close - a.close)) {
    for (const target of targets) {
      const found = find(path.resolve(baseUrl ?? from, target.replace('*', () => star)));
      if (found) return found;
    }
  }
  return undefined;
}

function customary(specifier, parent, find = existing) {
  // A name no "paths" explain, as projects use such names: from "baseUrl", or '@/' and '~/' for the package's src folder or its own.
  const { baseUrl } = configFor(path.dirname(parent));
  let folder = path.dirname(parent);
  while (!isFile(path.join(folder, 'package.json')) && path.dirname(folder) !== folder) folder = path.dirname(folder);
  const rest = specifier.replace(/^[@~]\//, '');
  const places = rest === specifier ? [baseUrl, folder].map((base) => base && path.join(base, specifier))
    : ['src', '.', 'app'].map((name) => path.join(folder, name, rest));
  return places.filter(Boolean).map((place) => find(place)).find(Boolean);
}

function typesAt(folder, rest) {
  // Where a package says its types are, for its own name (rest: undefined) or a part of it: by "exports", else by "types"
  let says = {};
  try {
    says = JSON.parse(readFileSync(path.join(folder, 'package.json'), 'utf8')) ?? {};
  } catch {} // it says nothing
  const { types, typings, source, main, exports } = says;
  const from = (entry) => { // one of its conditions: the types it names, else the declarations beside the code it names
    if (typeof entry === 'string') return declaring(path.join(folder, entry));
    const order = entry && !Array.isArray(entry) ? ['types', 'import', 'node', 'default', 'require'] : [];
    return order.filter((name) => entry[name]).map((name) => from(entry[name])).find(Boolean);
  };
  const byName = (name) => (typeof exports === 'object' && exports !== null && Object.keys(exports).some((key) => key.startsWith('.'))
    ? exports[name] : name === '.' ? exports : undefined);
  const said = from(byName(rest ? `./${rest}` : '.'));
  const places = rest ? [rest, `src/${rest}`] : [types, typings, source, main, 'src/index', 'index'];
  const found = [said, ...places.filter((place) => typeof place === 'string').map((place) => declaring(path.join(folder, place)))];
  return found.find((file) => /\.[cm]?tsx?$/.test(file ?? ''));
}

host.find ??= (specifier, parent) => {
  // The file that an import reaches, for one who reads its types: TypeScript or a declaration file, else the code itself, for your
  // project's own; undefined for Node's own modules, and for a package that says no types.
  if (module.isBuiltin(specifier)) return undefined;
  if (/^\.\.?(?:\/|$)/.test(specifier)) return declaring(path.resolve(path.dirname(parent), specifier));
  const own = aliased(specifier, parent, declaring);
  if (own) return own;
  const [, name, rest] = specifier.match(/^((?:@[\w.-]+\/)?[\w.-]+)(?:\/(.+))?$/) ?? [];
  if (!name) return customary(specifier, parent, declaring);
  for (const asked of [name, `@types/${name.replace(/^@/, '').replace('/', '__')}`]) {
    const place = installed(asked, path.dirname(parent));
    const found = place && typesAt(realpathSync(place), rest); // by its real place, where pnpm keeps what it needs beside it
    if (found) return found;
  }
  return installed(name, path.dirname(parent)) ? undefined : customary(specifier, parent, declaring);
};

// ---- what a build makes of files that aren't code

const STYLE = /\.(?:css|scss|sass|less|styl|stylus|pcss|postcss|sss)$/i;
const MEDIA = /\.(?:svg|png|jpe?g|gif|webp|avif|ico|bmp|mp4|webm|mov|mp3|wav|ogg|m4a|woff2?|ttf|otf|eot|pdf|glb|gltf|riv)$/i;
const TEXT = /\.(?:txt|mdx?|html?|glsl|vert|frag|wgsl|graphql|gql|sql|csv|xml|ya?ml)$/i;
const FONT = "const font = () => ({ className: 'font', variable: 'font-variable', style: { fontFamily: 'font' } });\n"
  + "module.exports = new Proxy(font, { get: (own, name) => (name === '__esModule' ? undefined : font) });\n";
const PACKAGES = { 'server-only': '', 'client-only': '', 'next/font/google': FONT, 'next/font/local': FONT }; // by name, what a build puts there

function installed(name, folder) {
  // Where a package is that your project has, from this folder or one above it; pnpm keeps the ones others need in a folder of its own.
  for (let dir = folder; ; dir = path.dirname(dir)) {
    for (const place of [folderOf(dir, name), folderOf(path.join(dir, 'node_modules', '.pnpm'), name)]) {
      if (isFile(path.join(place, 'package.json'))) return place;
    }
    if (path.dirname(dir) === dir) return undefined;
  }
}

function built(file, query) {
  // The module a build makes of a file that holds no code, as text; undefined for one that does.
  const quoted = (value) => JSON.stringify(value);
  const name = path.basename(file);
  if (query.has('raw') || (TEXT.test(file) && !query.has('url'))) return `module.exports = ${quoted(readFileSync(file, 'utf8'))};\n`;
  if (STYLE.test(file)) return "module.exports = new Proxy({}, { get: (own, name) => (name === '__esModule' ? undefined : name) });\n";
  if (!MEDIA.test(file) && !query.has('url')) return undefined;
  return installed('next', path.dirname(file)) && !query.has('url')
    ? `module.exports = { src: ${quoted(`/_next/static/media/${name}`)}, height: 100, width: 100 };\n` : `module.exports = ${quoted(`/assets/${name}`)};\n`;
}

// ---- your project's own compiler

const WITH = {
  // How each of these packages, by where it is, compiles a file to a CommonJS module: { code, map }; undefined where it can't
  typescript(folder) {
    const ts = require(folder);
    if (typeof ts.transpileModule !== 'function') return undefined; // TypeScript 7 has no such function
    return (file, source, how) => {
      const target = ts.ScriptTarget[Object.keys(ts.ScriptTarget).find((name) => name.toLowerCase() === String(how.target).toLowerCase())];
      const made = ts.transpileModule(source, {
        fileName: file,
        compilerOptions: {
          module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true, allowJs: true, isolatedModules: true, sourceMap: true,
          useDefineForClassFields: how.useDefineForClassFields ?? (target === undefined || target >= ts.ScriptTarget.ES2022),
          experimentalDecorators: how.experimentalDecorators, emitDecoratorMetadata: how.emitDecoratorMetadata,
          jsx: how.classic ? ts.JsxEmit.React : ts.JsxEmit.ReactJSX, jsxImportSource: how.from,
          jsxFactory: how.jsxFactory, jsxFragmentFactory: how.jsxFragmentFactory,
        },
      });
      return { code: made.outputText.replace(/\n?\/\/# sourceMappingURL=[^\n]*\s*$/, '\n'), map: JSON.parse(made.sourceMapText) };
    };
  },
  jiti(folder) {
    const babel = path.join(folder, 'dist', 'babel.cjs');
    if (!isFile(babel)) return undefined; // jiti 1, which reads no JSX
    const made = require(babel);
    const compile = made.default ?? made;
    return (file, source, how) => {
      const jsx = how.classic ? { runtime: 'classic' } : { runtime: 'automatic', importSource: how.from ?? 'react' };
      const { code, error } = compile({
        source, filename: file, ts: /\.[cm]?tsx?$/.test(file), jsx, async: false, retainLines: true, babel: { sourceMaps: 'inline' },
      });
      if (error) throw error;
      // Its decorators for a method's types, where reflect-metadata isn't loaded, give back the class in place of the method
      const kept = code.replace(/(\bReflect\.metadata\?\.\("design:[^;\n]*?\) \|\| )\(\(t\) => t\)/g, '$1(() => {})');
      return { ...unmapped(kept), interop: true };
    };
  },
};
export const COMPILERS = Object.keys(WITH);
const require = module.createRequire(import.meta.url);

function howToCompile(folder) {
  // What a file's compiled form depends on beside its text: its tsconfig.json, and the package whose functions JSX calls
  const { target, useDefineForClassFields, experimentalDecorators, emitDecoratorMetadata, jsx, jsxFactory, jsxFragmentFactory, jsxImportSource } = configFor(folder);
  const react = installed('react', folder);
  return {
    target, useDefineForClassFields, experimentalDecorators, emitDecoratorMetadata, jsxFactory, jsxFragmentFactory,
    from: jsxImportSource ?? (!react && installed('preact', folder) ? 'preact' : undefined),
    classic: jsx === 'react' || (react !== undefined && !isFile(path.join(react, 'jsx-runtime.js'))), // JSX calls the React your file imports, as before React 17
  };
}

function unmapped(code) {
  // A compiled module without the source map at its end, and that map; none where it says nothing, as each line stayed where it was
  const marker = '\n//# sourceMappingURL=data:application/json;';
  const cut = code.lastIndexOf(marker);
  if (cut < 0) return { code, map: null };
  const map = Buffer.from(code.slice(code.indexOf('base64,', cut) + 7).trim(), 'base64').toString('utf8');
  const { mappings, ...rest } = JSON.parse(map);
  return { code: `${code.slice(0, cut)}\n`, map: mappings ? { ...rest, mappings } : null };
}

const known = new Map(); // by folder: { there, how }, the compilers it finds, each with its place and version, and how they are to compile
const loaded = new Map(); // by a compiler's place, the function that compiles a file; undefined for one that can't be loaded so

function compilersFor(folder) {
  if (!known.has(folder)) {
    const there = COMPILERS.map((name) => ({ name, place: installed(name, folder) })).filter(({ place }) => place)
      .map((one) => ({ ...one, version: JSON.parse(readFileSync(path.join(one.place, 'package.json'), 'utf8')).version }));
    known.set(folder, { there, how: howToCompile(folder) });
  }
  return known.get(folder);
}

function compilerAt({ name, place }) {
  if (!loaded.has(place)) {
    let found;
    try {
      found = WITH[name](place);
    } catch {
      // one that can't be loaded so: TypeScript 7, whose package holds no compiler that a program could call
    }
    loaded.set(place, found);
  }
  return loaded.get(place);
}

// `import.meta` in a CommonJS module, by a name as long, so that nothing in a line moves
const META = '$ll$import$';

host.meta ??= (file) => {
  const url = pathToFileURL(file).href;
  const env = { MODE: 'development', DEV: true, PROD: false, SSR: true, BASE_URL: '/' }; // Vite's own
  for (const [name, value] of Object.entries(process.env)) if (name.startsWith('VITE_')) env[name] = value;
  return {
    url, filename: file, dirname: path.dirname(file), env, main: false, glob: () => ({}),
    resolve: (name) => pathToFileURL(module.createRequire(file).resolve(name)).href,
  };
};

host.interop ??= (needs) => Object.assign((name) => {
  // What a CommonJS module gives has a default, itself, as in every build
  const found = needs(name);
  if (found === null || !['object', 'function'].includes(typeof found) || found.__esModule || 'default' in found) return found;
  return new Proxy(found, { get: (own, key) => (key === 'default' ? own : Reflect.get(own, key)), has: (own, key) => key === 'default' || key in own });
}, needs);

function made(file, source) {
  // What a compiler makes of a file: { code, map, interop }. It is kept by the text and all that it depends on, so that one check
  // compiles a file once, whichever version it is of.
  const { there, how } = compilersFor(path.dirname(file));
  const kinds = there.map(({ name, version }) => `${name} ${version}`);
  const key = createHash('sha256').update(JSON.stringify([kinds, how, path.extname(file), source])).digest('hex');
  const kept = KEPT && path.join(KEPT, `${key}.json`);
  try {
    if (kept) return JSON.parse(readKept(kept, 'utf8'));
  } catch {
    // not compiled yet
  }
  let compile;
  for (const one of there) compile ??= compilerAt(one);
  if (!compile) {
    throw Object.assign(new Error(`none of the packages that compile TypeScript and JSX can be used in your project: ${COMPILERS.join(', ')}`),
      { code: 'LLMPROOF_NO_COMPILER' });
  }
  const found = compile(file, source.replace(/\bimport\.meta\b/g, META), how);
  if (kept) {
    writeFileSync(`${kept}.${process.pid}`, JSON.stringify(found));
    renameSync(`${kept}.${process.pid}`, kept); // whole, or not there
  }
  return found;
}

function compiled(file, source) {
  const { code, map, interop } = made(file, source);
  const shared = "globalThis[Symbol.for('llmproof.host')]";
  const first = `${interop ? `require = ${shared}.interop(require); ` : ''}${code.includes(META) ? `const ${META} = ${shared}.meta(__filename); ` : ''}`;
  const whole = first + code; // on the first line, which no line of yours is moved by
  host.compiled.set(source, { code: whole, map, moved: first.length });
  if (!map) return whole;
  const named = { ...map, sources: [path.basename(file)], sourcesContent: undefined, sourceRoot: '' };
  return `${whole}//# sourceMappingURL=data:application/json;base64,${Buffer.from(JSON.stringify(named)).toString('base64')}\n`;
}

function wrapped(code) {
  // A compiled file as an ES module that `import` can have: a package whose package.json says "type": "module" would have Node read
  // the CommonJS as one itself. Its names are the ones the code gives (export * from another file aside), and default is all of them.
  const names = new Set();
  for (const match of code.matchAll(/\bexports\.([A-Za-z_$][\w$]*) *=|\bObject\.defineProperty\(exports, ["']([\w$]+)["']/g)) names.add(match[1] ?? match[2]);
  const kept = [...names].filter((name) => NAME.test(name) && !RESERVED.has(name) && name !== '__esModule' && name !== '$llmproof');
  return "import { createRequire } from 'node:module';\nimport { fileURLToPath } from 'node:url';\n"
    + 'const $llmproof = createRequire(import.meta.url)(fileURLToPath(import.meta.url));\n'
    + `export default $llmproof;\nexport const { ${kept.join(', ')} } = $llmproof;\n`;
}

function yours(url) {
  // The file of your project's that a URL is of, and what follows its name: { file, query }; undefined for a package's, or Node's own.
  if (!url?.startsWith('file:') || url.includes('/node_modules/')) return undefined;
  const found = new URL(url);
  return { file: fileURLToPath(url.replace(/[?#].*$/, '')), query: found.searchParams };
}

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

if (COMPILE) {
  if (module.setSourceMapsSupport) module.setSourceMapsSupport(true, { nodeModules: false });
  else process.setSourceMapsEnabled(true);
}

const isMissing = (error) => ['ERR_MODULE_NOT_FOUND', 'MODULE_NOT_FOUND'].includes(error?.code); // what import gives, and require

module.registerHooks?.({
  resolve(specifier, context, nextResolve) {
    if (specifier === 'node:sqlite' && context.conditions?.includes?.('import')) return { url: SQLITE, format: 'module', shortCircuit: true };
    const given = { ...context }; // Node's own changes with each step
    const byRequire = context.conditions?.includes?.('require');
    const next = (name, conditions = given.conditions) => nextResolve(name, { ...given, conditions });
    const parent = yours(context.parentURL)?.file;
    const [, plain, query] = specifier.match(/^([^?]*)(\?.*)?$/s) ?? [undefined, specifier];
    const at = (file) => { // the file a name stands for, with what followed the name
      const found = next(byRequire ? file : pathToFileURL(file).href);
      return query ? { ...found, url: found.url + query } : found;
    };
    const isName = parent !== undefined && !/^(?:[./]|[A-Za-z][\w+.-]*:)/.test(specifier);
    if (isName) {
      if (Object.hasOwn(PACKAGES, specifier)) return { url: MADE + specifier, format: 'commonjs', shortCircuit: true };
      const file = aliased(plain, parent);
      if (file) return at(file);
    }
    try {
      return next(specifier);
    } catch (error) {
      if (byRequire && error?.code === 'ERR_PACKAGE_PATH_NOT_EXPORTED' && parent) { // a package for `import` alone
        return next(specifier, context.conditions.filter((name) => name !== 'require').concat('import'));
      }
      // a missing file, or a folder, which Node's ES modules refuse and TypeScript reads as its index file
      if ((isMissing(error) || error?.code === 'ERR_UNSUPPORTED_DIR_IMPORT') && /^\.\.?(\/|$)/.test(specifier)) {
        for (const candidate of query && byRequire ? [plain, ...candidates(plain)] : candidates(plain)) {
          try {
            const found = next(candidate);
            return query ? { ...found, url: found.url + query } : found;
          } catch {
            // try the next name
          }
        }
        throw error;
      }
      const file = isMissing(error) && isName ? customary(plain, parent) : undefined;
      if (file) return at(file);
      const found = isMissing(error) ? typesFor(specifier, context.parentURL) : null;
      if (!found) throw error;
      const url = new URL(STAND_IN + encodeURIComponent(specifier));
      url.searchParams.set('types', found.types);
      url.searchParams.set('file', found.file);
      return { url: url.href, format: 'module', shortCircuit: true };
    }
  },
  load(url, context, nextLoad) {
    if (url === SQLITE) return { format: 'module', source: sqliteNow(), shortCircuit: true };
    if (url.startsWith(MADE)) return { format: 'commonjs', source: PACKAGES[url.slice(MADE.length)], shortCircuit: true };
    if (!url.startsWith(STAND_IN)) {
      const [name, query = ''] = url.startsWith('file:') ? url.split('?') : [];
      const module_ = name && (query || !/\.(?:[cm]?[jt]sx?|json|node|wasm)$/.test(name)) ? built(fileURLToPath(name), new URLSearchParams(query)) : undefined;
      if (module_ !== undefined) return { format: 'commonjs', source: module_, shortCircuit: true };
      const own = COMPILE ? yours(url)?.file : undefined;
      if (own && /\.(?:[cm]?tsx?|jsx?)$/.test(own)) {
        const source = readFileSync(own, 'utf8');
        if (!/\.js$/.test(own) || MODULE_SYNTAX.test(source)) {
          const code = compiled(own, source);
          return context.conditions?.includes?.('import') ? { format: 'module', source: wrapped(code), shortCircuit: true }
            : { format: 'commonjs', source: code, shortCircuit: true };
        }
      }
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
