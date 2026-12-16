// Lists the callables a JavaScript or TypeScript file exports, read with TypeScript's own parser, which runs
// nothing it reads: {"name": its code without comments, as TypeScript prints it}. Those are the functions
// llmproof checks: exported functions, functions an exported const holds, and the methods of exported classes,
// in ES modules and in CommonJS (module.exports = { ... }, exports.name = ...). pickrepos.py compares the lists
// of a file's two versions to find a commit that changes an existing one.
//
//     node jsfunctions.mjs FILE...   ->   {"FILE": {"functions": {"name": "code", ...}}, ...}, or {"error": ...}
//
// It needs npm's typescript package where Node can find it (pick-repos.yml installs it next to this file).
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const printer = ts.createPrinter({ removeComments: true });

function kindOf(file) {
  if (/\.[cm]?tsx$/.test(file)) return ts.ScriptKind.TSX;
  if (/\.[cm]?ts$/.test(file)) return ts.ScriptKind.TS;
  if (/\.jsx$/.test(file)) return ts.ScriptKind.JSX;
  return ts.ScriptKind.JS;
}

function isExportsObject(node) {
  // module.exports, or exports
  return (ts.isPropertyAccessExpression(node) && ts.isIdentifier(node.expression)
          && node.expression.text === 'module' && node.name.text === 'exports')
      || (ts.isIdentifier(node) && node.text === 'exports');
}

function isFunction(node) {
  return node !== undefined && (ts.isArrowFunction(node) || ts.isFunctionExpression(node));
}

function callables(file) {
  const source = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, kindOf(file));
  const print = (node) => printer.printNode(ts.EmitHint.Unspecified, node, source);
  const exportedLater = new Set();  // export { a, b }; export default a; module.exports = { a, b }
  const found = {};
  for (const stmt of source.statements) {
    if (ts.isExportDeclaration(stmt) && !stmt.moduleSpecifier && stmt.exportClause
        && ts.isNamedExports(stmt.exportClause)) {
      for (const el of stmt.exportClause.elements) exportedLater.add((el.propertyName ?? el.name).text);
    } else if (ts.isExportAssignment(stmt) && ts.isIdentifier(stmt.expression)) {
      exportedLater.add(stmt.expression.text);
    } else if (ts.isExpressionStatement(stmt) && ts.isBinaryExpression(stmt.expression)
               && stmt.expression.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
      const { left, right } = stmt.expression;
      if (isExportsObject(left) && ts.isObjectLiteralExpression(right)) {
        for (const prop of right.properties) {
          if (ts.isShorthandPropertyAssignment(prop)) exportedLater.add(prop.name.text);
          else if (ts.isPropertyAssignment(prop) && ts.isIdentifier(prop.initializer)) {
            exportedLater.add(prop.initializer.text);
          } else if (ts.isPropertyAssignment(prop) && isFunction(prop.initializer)) {
            found[prop.name.getText(source)] = print(prop);
          } else if (ts.isMethodDeclaration(prop) && prop.body) {
            found[prop.name.getText(source)] = print(prop);
          }
        }
      } else if (isExportsObject(left) && ts.isIdentifier(right)) {
        exportedLater.add(right.text);
      } else if (ts.isPropertyAccessExpression(left) && isExportsObject(left.expression) && isFunction(right)) {
        found[left.name.text] = print(stmt);
      }
    }
  }
  const exported = (node, name) =>
    (ts.getCombinedModifierFlags(node) & ts.ModifierFlags.Export) !== 0 || exportedLater.has(name);
  for (const stmt of source.statements) {
    if (ts.isFunctionDeclaration(stmt) && stmt.name && stmt.body && exported(stmt, stmt.name.text)) {
      found[stmt.name.text] = print(stmt);
    } else if (ts.isClassDeclaration(stmt) && stmt.name && exported(stmt, stmt.name.text)) {
      for (const member of stmt.members) {
        if (ts.isConstructorDeclaration(member) && member.body) {
          found[`${stmt.name.text}.constructor`] = print(member);
        } else if ((ts.isMethodDeclaration(member) || ts.isGetAccessorDeclaration(member)
                    || ts.isSetAccessorDeclaration(member)) && member.body) {
          found[`${stmt.name.text}.${member.name.getText(source)}`] = print(member);
        } else if (ts.isPropertyDeclaration(member) && isFunction(member.initializer)) {
          found[`${stmt.name.text}.${member.name.getText(source)}`] = print(member);
        }
      }
    } else if (ts.isVariableStatement(stmt)) {
      for (const decl of stmt.declarationList.declarations) {
        if (ts.isIdentifier(decl.name) && isFunction(decl.initializer) && exported(stmt, decl.name.text)) {
          found[decl.name.text] = print(decl);
        }
      }
    }
  }
  return found;
}

const out = {};
for (const file of process.argv.slice(2)) {
  try {
    out[file] = { functions: callables(file) };
  } catch (error) {
    out[file] = { error: String(error) };
  }
}
process.stdout.write(JSON.stringify(out));
