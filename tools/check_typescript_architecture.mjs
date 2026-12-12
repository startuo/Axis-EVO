import { builtinModules, createRequire } from 'node:module';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
const require = createRequire(join(root, 'web/package.json'));
const ts = require('typescript');

function sources(directory, configFile) {
  const configPath = join(root, configFile);
  const config = ts.readConfigFile(configPath, ts.sys.readFile);
  if (config.error) {
    throw new Error(ts.flattenDiagnosticMessageText(config.error.messageText, '\n'));
  }
  const { options } = ts.parseJsonConfigFileContent(config.config, ts.sys, dirname(configPath));
  const extensions = ['.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs'];
  return ts.sys.readDirectory(join(root, directory), extensions).map(file => ({
    file: resolve(file), options,
  }));
}

function importSpecifier(node) {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    return node.moduleSpecifier;
  }
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    return node.moduleReference.expression;
  }
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
    return node.argument.literal;
  }
  if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
      || ts.isIdentifier(node.expression) && node.expression.text === 'require')) {
    return node.arguments[0];
  }
}

function firstCycle(graph) {
  const pending = new Set();
  const complete = new Set();
  const path = [];
  function visit(file) {
    if (pending.has(file)) return [...path.slice(path.indexOf(file)), file];
    if (complete.has(file)) return;
    pending.add(file);
    path.push(file);
    for (const target of graph.get(file)) {
      const cycle = visit(target);
      if (cycle) return cycle;
    }
    path.pop();
    pending.delete(file);
    complete.add(file);
  }
  for (const file of graph.keys()) {
    const cycle = visit(file);
    if (cycle) return cycle;
  }
}

const files = [
  ...sources('web/src', 'web/tsconfig.json'),
  ...sources('apps/desktop/src', 'apps/desktop/tsconfig.json'),
];
const key = file => ts.sys.useCaseSensitiveFileNames ? file : file.toLowerCase();
const name = file => relative(root, file).replaceAll('\\', '/');
const local = new Map(files.map(({ file }) => [key(file), name(file)]));
const graph = new Map(files.map(({ file }) => [name(file), new Set()]));
const nodeBuiltins = new Set(builtinModules);
const hostContracts = new Set(['web/src/protocol/appearance.ts', 'web/src/protocol/desktop.ts']);
const violations = [];

for (const { file, options } of files) {
  const sourceName = name(file);
  const renderer = sourceName.startsWith('web/src/');
  const source = ts.createSourceFile(file, ts.sys.readFile(file), ts.ScriptTarget.Latest, true);
  function visit(node) {
    const specifier = importSpecifier(node);
    if (specifier && ts.isStringLiteralLike(specifier)) {
      const [namespace] = specifier.text.split('/');
      const resolved = ts.resolveModuleName(specifier.text, file, options, ts.sys).resolvedModule;
      const destination = resolved && resolve(resolved.resolvedFileName);
      const desktopPackage = specifier.text === '@axis/desktop' || specifier.text.startsWith('@axis/desktop/');
      const desktopSource = destination && key(name(destination)).startsWith('apps/desktop/');
      const target = destination && local.get(key(destination));
      const webSource = destination && key(name(destination)).startsWith('web/');
      if (renderer && (namespace === 'electron' || specifier.text.startsWith('node:')
          || nodeBuiltins.has(namespace) || desktopPackage || desktopSource)) {
        const { line } = source.getLineAndCharacterOfPosition(specifier.getStart(source));
        violations.push(`${sourceName}:${line + 1}: renderer import of ${specifier.text}`);
      }
      if (((!renderer && webSource) || hostContracts.has(sourceName)) && !hostContracts.has(target)) {
        const { line } = source.getLineAndCharacterOfPosition(specifier.getStart(source));
        violations.push(`${sourceName}:${line + 1}: outside desktop contracts: ${specifier.text}`);
      }
      if (target) graph.get(sourceName).add(target);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
}

const cycle = firstCycle(graph);
if (process.argv.includes('--dot')) {
  console.log('digraph imports {');
  for (const [file, targets] of graph) {
    console.log('  %s;', JSON.stringify(file));
    for (const target of targets) {
      console.log('  %s -> %s;', JSON.stringify(file), JSON.stringify(target));
    }
  }
  console.log('}');
} else if (!cycle && !violations.length) {
  const edges = [...graph.values()].reduce((count, targets) => count + targets.size, 0);
  console.log(`Web and desktop imports: ${graph.size} modules, ${edges} edges, no cycles.`);
}
for (const violation of violations) console.error(violation);
if (cycle) {
  console.error('TypeScript import cycle: ' + cycle.join(' -> '));
}
if (cycle || violations.length) {
  process.exitCode = 1;
}
