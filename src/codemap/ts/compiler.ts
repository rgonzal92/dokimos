import { posix } from "node:path";
import { ResolverFactory } from "oxc-resolver";
import ts from "typescript";

export type Files = ReadonlyMap<string, string>;
const folder = "/source";
const source = /\.[cm]?[jt]sx?$/i;
const options: ts.CompilerOptions = {
  allowJs: true,
  checkJs: true,
  noLib: true,
  noEmit: true,
  types: [],
  jsx: ts.JsxEmit.Preserve,
  module: ts.ModuleKind.ESNext,
  moduleDetection: ts.ModuleDetectionKind.Force,
  moduleResolution: ts.ModuleResolutionKind.Bundler,
  resolveJsonModule: true,
  target: ts.ScriptTarget.Latest,
};

export function relative(path: string) {
  return posix.relative(folder, posix.resolve(folder, path));
}

function match(path: string, pattern: string) {
  if (!/[?*]/.test(pattern) && !posix.extname(pattern)) pattern = posix.join(pattern, "**/*");
  return posix.matchesGlob(path, pattern);
}

type Project = { depth: number; key: string; options: ts.CompilerOptions; error: string };
function register(configs: Map<string, Project>, path: string, config: ts.ParsedCommandLine) {
  const depth = path.split("/").length;
  const errors = config.errors.some((e) => [1005, 1327, 18000, 5083].includes(e.code));
  const dirs = Object.entries(config.options.paths ?? {});
  const base = config.options.baseUrl ?? (dirs.length ? config.options.pathsBasePath : "");
  const signature = JSON.stringify([
    base,
    dirs.sort(([a], [b]) => (a.split("*")[0] === b.split("*")[0] ? 0 : a.localeCompare(b))),
  ]);
  const selected = { ...config.options, ...options };
  for (const file of config.fileNames) {
    const previous = configs.get(file);
    if (previous && previous.depth > depth) continue;
    const conflict =
      previous?.depth === depth && (previous.key !== signature || previous.error === "ambiguous project");
    const error = conflict ? "ambiguous project" : errors ? "unsupported project config" : "";
    configs.set(file, { depth, key: signature, options: selected, error });
  }
}
function configurations(files: Files, host: ts.ModuleResolutionHost) {
  const configs = new Map<string, Project>();
  const paths = [...files.keys()].filter((p) => source.test(p)).map((p) => posix.join(folder, p));
  const reader: ts.ParseConfigHost = {
    useCaseSensitiveFileNames: true,
    readFile: host.readFile,
    fileExists: host.fileExists,
    readDirectory(dir, _ext, excludes, includes) {
      return paths.filter(
        (path) =>
          includes?.some((p) => match(path, posix.resolve(dir, p))) &&
          !excludes?.some((p) => match(path, posix.resolve(dir, p))),
      );
    },
  };
  const queue = new Set(
    [...files.keys()].filter((p) => /(^|\/)[jt]sconfig\.json$/.test(p)).sort((a, b) => a.length - b.length),
  );
  for (const path of queue) {
    const text = files.get(path);
    if (!text) continue;
    const key = posix.join(folder, path);
    const config = ts.parseJsonSourceFileConfigFileContent(
      ts.parseJsonText(key, text),
      reader,
      posix.dirname(key),
      { allowJs: true },
      key,
    );
    register(configs, path, config);
    for (const ref of config.projectReferences ?? [])
      queue.add(relative(ts.resolveProjectReferencePath(ref)));
  }
  return configs;
}

function virtualHost(files: Files): ts.CompilerHost {
  const workspaces = new Map<string, string>();
  for (const [name, text] of files) {
    if (!name.endsWith("/package.json")) continue;
    const pkg = ts.parseConfigFileTextToJson(name, text).config?.name;
    if (typeof pkg === "string") workspaces.set(pkg, posix.dirname(name));
  }
  function realpath(path: string) {
    const ref = /^node_modules\/((?:@[^/]+\/)?[^/]+)(\/.*)?$/.exec(relative(path));
    const target = ref?.[1] && workspaces.get(ref[1]);
    return target ? posix.join(folder, target, ref[2] ?? "") : path;
  }
  const readFile = (path: string) => files.get(relative(realpath(path)));
  return {
    getCurrentDirectory: () => folder,
    realpath,
    useCaseSensitiveFileNames: () => true,
    getDefaultLibFileName: () => "",
    getCanonicalFileName: (p) => p,
    getNewLine: () => "\n",
    fileExists: (p) => readFile(p) !== undefined,
    readFile,
    writeFile: () => {},
    getSourceFile(path, lang) {
      const text = readFile(path);
      if (text !== undefined) return ts.createSourceFile(path, text, lang, true);
    },
  };
}

function nativeResolver(root: string, files: Files) {
  const extensions = [
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mts",
    ".cts",
    ".cjs",
    ".mjs",
    ".gql",
    ".graphql",
    ".json",
  ];
  function mode(condition: string) {
    return new ResolverFactory({
      conditionNames: [condition, "node"],
      extensions,
      symlinks: false,
      nodePath: false,
      modules: [posix.join(root, "node_modules")],
      restrictions: [root],
      extensionAlias: {
        ".js": [".ts", ".tsx", ".js", ".jsx"],
        ".mjs": [".mts", ".mjs"],
        ".cjs": [".cts", ".cjs"],
      },
    });
  }
  const esm = mode("import"),
    cjs = mode("require");
  return (path: string, request: string, common: boolean) => {
    if (!/^[\w@./-]+$/.test(request) || request.startsWith("/")) return;
    const dir = posix.dirname(path);
    if (relative(posix.resolve(dir, request)).startsWith("..")) return;
    const resolver = common ? cjs : esm;
    const result = resolver.sync(posix.join(root, relative(dir)), request);
    const target = result.path && posix.relative(root, result.path);
    if (target && files.has(target)) return posix.join(folder, target);
  };
}

function dependencyList(program: ts.Program, deps: Map<string, Set<string>>, targets: Map<string, string>) {
  const enumFiles = new Set<string>();
  const redirects = new Map<string, string[]>();
  for (const file of program.getSourceFiles()) {
    if (file.statements.some(ts.isEnumDeclaration)) enumFiles.add(relative(file.fileName));
    for (const statement of file.statements) {
      if (
        !ts.isExportDeclaration(statement) ||
        !statement.moduleSpecifier ||
        !ts.isStringLiteralLike(statement.moduleSpecifier)
      )
        continue;
      const path = relative(file.fileName);
      const source = targets.get(`${file.fileName}#${statement.moduleSpecifier.text}`);
      if (!source) continue;
      const entries = redirects.get(path) ?? [];
      entries.push(source);
      redirects.set(path, entries);
    }
  }
  return (path: string) => {
    const all = new Set(deps.get(path));
    for (const item of all) for (const forwarded of redirects.get(item) ?? []) all.add(forwarded);
    const constants = new Set([...all, path].filter((p) => enumFiles.has(p)));
    for (const source of constants)
      for (const dep of deps.get(source) ?? []) {
        constants.add(dep);
        all.add(dep);
      }
    all.delete(path);
    return [...all].sort();
  };
}
export function compiler(root: string, files: Files) {
  const host = virtualHost(files);
  const configs = configurations(files, host);
  const native = nativeResolver(root, files);
  const targets = new Map<string, string>();
  const deps = new Map<string, Set<string>>();
  function resolve(path: string, request: string, common = false) {
    const project = configs.get(path);
    if (project?.error && !request.startsWith(".")) return;
    const config = project?.options ?? options;
    const mode = common ? ts.ModuleKind.CommonJS : ts.ModuleKind.ESNext;
    const local = posix.resolve(posix.dirname(path), request);
    const target =
      native(path, request, common) ??
      ts.resolveModuleName(request, path, config, host, undefined, undefined, mode).resolvedModule
        ?.resolvedFileName ??
      (request.startsWith(".") && host.fileExists(local) ? local : undefined);
    if (!target || !files.has(relative(target))) return;
    targets.set(`${path}#${request}`, relative(target));
    const parent = relative(path);
    const current = deps.get(parent) ?? new Set();
    current.add(relative(target));
    deps.set(parent, current);
    if (source.test(target)) return { resolvedFileName: target, extension: posix.extname(target) };
  }
  host.resolveModuleNameLiterals = (names, path) =>
    names.map((n) => ({
      resolvedModule: resolve(
        path,
        n.text,
        ts.isCallExpression(n.parent) && n.parent.expression.getText() === "require",
      ),
    }));
  const rootNames = [...files.keys()].filter((p) => source.test(p)).map((p) => posix.join(folder, p));
  const program = ts.createProgram({ rootNames, options, host });
  return {
    program,
    missing: (file: ts.SourceFile) => missing(file, configs.get(file.fileName), targets),
    error: (file: ts.SourceFile) => configs.get(file.fileName)?.error,
    resolve: (node: ts.StringLiteralLike) => targets.get(`${node.getSourceFile().fileName}#${node.text}`),
    dependencies: dependencyList(program, deps, targets),
  };
}

function aliasMatches(pattern: string, request: string) {
  const star = pattern.indexOf("*");
  return star < 0
    ? request === pattern
    : star > 0 && request.startsWith(pattern.slice(0, star)) && request.endsWith(pattern.slice(star + 1));
}
function missing(source: ts.SourceFile, config: Project | undefined, targets: Map<string, string>) {
  const issues = new Map<string, string>();
  for (const stmt of source.statements) {
    if (
      !ts.isImportDeclaration(stmt) ||
      !ts.isStringLiteralLike(stmt.moduleSpecifier) ||
      stmt.importClause?.isTypeOnly
    )
      continue;
    const request = stmt.moduleSpecifier.text;
    if (targets.has(`${source.fileName}#${request}`)) continue;
    const alias = Object.keys(config?.options.paths ?? {}).some((pattern) => aliasMatches(pattern, request));
    if (!request.startsWith(".") && !alias) continue;
    const excluded =
      /\.(css|scss|less|png|svg|jpe?g|ico|webp|woff2?)$/i.test(request) ||
      /(?:^|\/)(?:dist|build|node_modules)\//.test(request);
    const reason = excluded
      ? "Note: excluded target"
      : alias
        ? "configured alias unresolved"
        : "unresolved import";
    markMissing(stmt.importClause, issues, reason);
  }
  return issues;
}
function markMissing(clause: ts.ImportClause | undefined, issues: Map<string, string>, reason: string) {
  if (!clause) issues.set("", reason);
  if (clause?.name) issues.set(clause.name.text, reason);
  const names = clause?.namedBindings;
  if (names && ts.isNamespaceImport(names)) issues.set(names.name.text, reason);
  if (names && ts.isNamedImports(names)) for (const n of names.elements) issues.set(n.name.text, reason);
}
