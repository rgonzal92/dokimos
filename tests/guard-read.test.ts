import { execFileSync } from "node:child_process";
import {
  chmodSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  renameSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { decide } from "../src/hooks/decide.ts";

const sandbox = mkdtempSync(join(tmpdir(), "guard-files-"));
const plugin = resolve(".");
const home = join(sandbox, "home");
const project = join(sandbox, "project");
beforeAll(() => {
  mkdirSync(home);
  vi.stubEnv("HOME", home);
});
afterAll(() => {
  vi.unstubAllEnvs();
  rmSync(sandbox, { recursive: true, force: true });
});

function put(path: string, data: string | Buffer = "x") {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, data);
  return path;
}
function configure(cwd: string, ...roots: string[]) {
  return put(join(cwd, ".dokimos/config.toml"), roots.map((raw) => `[[repos]]\nroot = '${raw}'\n`).join(""));
}

async function inspect(tool: string, args: object, cwd = project, root = plugin) {
  return (await decide({ tool_name: tool, tool_input: args }, root, cwd))?.[0] ?? "";
}
function read(file_path: unknown, cwd = project) {
  return inspect("Read", { file_path }, cwd);
}

it.each([
  ["{plugin}/skills/run/SKILL.md", "allow"],
  ["{plugin}/skills/run/recording.md", "allow"],
  ["{plugin}/docs/adr/0008-guard-hook-enforces-read-only-jira.md", "allow"],
  ["{plugin}/docs/knowledge.md", "allow"],
  ["{plugin}/README.md", ""],
  ["{plugin}/src/hooks/guard.ts", "allow"],
  ["{plugin}/src/version.ts", "allow"],
  ["{plugin}/GLOSSARY.md", "allow"],
  ["{plugin}/.claude-plugin/plugin.json", "allow"],
  ["{plugin}/.claude-plugin", ""],
  ["{plugin}/.git", ""],
  ["{plugin}/skills/run", ""],
  ["{plugin}/skills/run/gone.md", ""],
  ["{plugin}/skills/../README.md", ""],
  ["{plugin}/skills/run/../run/SKILL.md", ""],
  ["{plugin}/skills//run/SKILL.md", ""],
  ["{plugin}/skills/run/SKILL.md ", ""],
  ["{plugin}/skills/run/SKILL.md\n", ""],
  ["skills/run/SKILL.md", ""],
  ["/skills/run/SKILL.md", ""],
  ["~/skills/run/SKILL.md", ""],
])("matches installed plugin paths exactly, %s", async (path, expected) => {
  expect(await read(path.replace("{plugin}", plugin))).toBe(expected);
});
it.each([
  ["Panel.tsx", "allow"],
  ["index.html", "allow"],
  ["main.css", "allow"],
  ["theme.scss", "allow"],
  ["frame.json", "allow"],
  ["spec.md", "allow"],
  ["main.ts", "allow"],
  ["main.js", "allow"],
  ["App.jsx", "allow"],
  ["Orders.cs", "allow"],
  ["api.py", "allow"],
  ["server.go", "allow"],
  ["Example.java", "allow"],
  ["service.rb", "allow"],
  ["Panel.vue", "allow"],
  ["Panel.svelte", "allow"],
  ["query-keys.ts", "allow"],
  ["password-form.tsx", "allow"],
  ["environment.ts", "allow"],
  ["schema.graphql", "allow"],
  ["query.gql", "allow"],
  [".env", ""],
  [".env.ts", ""],
  [".git/hook.js", ""],
  ["prod.env.ts", ""],
  ["environment.prod.ts", ""],
  ["Secrets.ts", ""],
  ["my-secret/a.ts", ""],
  ["CREDENTIALS.cs", ""],
  ["tokens.ts", ""],
  ["authToken.ts", ""],
  ["dbPassword.js", ""],
  ["passwd.js", ""],
  ["apiKey.ts", ""],
  ["KEYS.js", ""],
  ["keystore.js", ""],
  ["apiKeyConfig.ts", ""],
  ["apikeyconfig.ts", ""],
  ["APIKey.cs", ""],
  ["keyVault.ts", ""],
  ["signingKeyDev.cs", ""],
  ["EncryptionKeyProvider.cs", ""],
  ["keyPair.ts", ""],
  ["keypair.ts", ""],
  ["keyring.ts", ""],
  ["appEnv.ts", ""],
  ["envProd.ts", ""],
  ["dotenv.ts", ""],
  ["passphrase.ts", ""],
  ["id_rsa.ts", ""],
  ["passWord.cs", ""],
  ["passWd.ts", ""],
  ["passPhrase.ts", ""],
  ["passCode.ts", ""],
  ["SECRETs.ts", ""],
  ["TOKENs.ts", ""],
  ["APIKEYs.ts", ""],
  ["privkey.ts", ""],
  ["jwtkey.ts", ""],
  ["licensekey.ts", ""],
  ["clientkey.ts", ""],
  ["hostkey.ts", ""],
  ["prodkeys.ts", ""],
  ["privateData.ts", ""],
  ["id_rsa", ""],
  ["server.pem", ""],
  ["effects.allow", ""],
  ["effects.allow.ts", ""],
  ["appsettings.json", ""],
  ["AppSettings.Development.json", ""],
  ["local.settings.json", ""],
  ["launchSettings.json", ""],
  ["mySecrets.json", ""],
  ["credentials.json", ""],
  ["accessToken.json", ""],
  ["notes", ""],
  ["Panel.tsx.bak", ""],
  ["Keyboard.tsx", "allow"],
  ["AuthorList.tsx", "allow"],
  ["keyCode.ts", "allow"],
  ["onKeyDown.ts", "allow"],
  ["monkey.ts", "allow"],
  ["hotkeys.ts", "allow"],
  ["Envelope.tsx", "allow"],
])("checks source names in configured folders, %s", async (name, expected) => {
  configure(project, ".");
  expect(await read(put(join(project, "src", name)))).toBe(expected);
});
it.each([
  [["../api"], "api/Orders.cs", "allow"],
  [["{tmp}/api"], "api/deep/er/schema.graphql", "allow"],
  [["../api"], "project/src/Panel.tsx", ""],
  [["../api"], "api-other/Orders.cs", ""],
  [[], "project/src/Panel.tsx", ""],
  [["."], "project/.dokimos/config.toml", ""],
  [["."], "project/.dokimos/plans/a.ts", ""],
  [["."], "project/.DOKIMOS/a.ts", ""],
  [[".dokimos"], "project/.dokimos/plans/a.ts", ""],
  [["{home}/.local/share/dokimos"], "{home}/.local/share/dokimos/a.ts", ""],
  [["/"], "api/Orders.cs", ""],
  [["{home}"], "{home}/work/a.ts", ""],
  [["{home}/.."], "{home}/work/a.ts", ""],
  [["{home}/work"], "{home}/work/a.ts", "allow"],
  [["~/work"], "{home}/work/a.ts", "allow"],
  [["~"], "{home}/work/a.ts", ""],
  [["~/.config"], "{home}/.config/a.ts", ""],
])("respects the repository boundary for %j and %s", async (roots, path, expected) => {
  function expand(name: string) {
    return name.replace("{home}", home).replace("{tmp}", sandbox);
  }
  configure(project, ...roots.map(expand));
  expect(await read(put(resolve(sandbox, expand(path))))).toBe(expected);
});

function search(tool: string, workspace: string, root = plugin) {
  return (path: string, args: object = {}) =>
    inspect(tool, { path, pattern: tool === "Glob" ? "**/*.tsx" : "Panel", ...args }, workspace, root);
}

it.each(["Grep", "Glob"])("limits %s to a verified directory tree", async (tool) => {
  const workspace = join(sandbox, tool, "project");
  const config = configure(workspace, "../web");
  const web = join(sandbox, tool, "web");
  const source = put(join(web, "src/Panel.tsx"));
  put(join(web, "docs/guide.md"));
  put(join(web, "routes.json"));
  put(join(web, "src/api.py"));
  put(join(web, "src/query-keys.ts"));
  put(join(web, "theme.scss"));
  const lookup = search(tool, workspace);
  expect(await lookup(web)).toBe("allow");
  symlinkSync(dirname(source), join(workspace, "alias"));
  configure(workspace, "alias/../../web");
  expect(await lookup(web)).toBe("");
  configure(workspace, "../web");
  for (const path of [web, config]) {
    chmodSync(path, 0);
    expect(await lookup(web)).toBe("");
    chmodSync(path, 0o700);
  }
  expect(await lookup(source)).toBe(tool === "Grep" ? "allow" : "");
  expect(await lookup(dirname(source))).toBe("allow");
  mkdirSync(`${web}/src*`);
  for (const path of [sandbox, `${web}/../web`, `${web}//src`, `${web}/src*`]) {
    expect(await lookup(path)).toBe("");
  }
  expect(await lookup(web, { cwd: sandbox })).toBe("");
  expect(await lookup(web, { pattern: "console-raw" })).toBe("deny");
  for (const pattern of ["../*.tsx", `${sandbox}/*`, "*.allow", ".env*", "**/appsettings*.json", "--files"]) {
    expect(await lookup(web, { [tool === "Glob" ? "pattern" : "glob"]: pattern })).toBe("");
  }
});

it.each(["Grep", "Glob"])("refuses %s when even one entry is unsafe", async (tool) => {
  const workspace = join(sandbox, tool, "project");
  configure(workspace, "../web");
  const web = join(sandbox, tool, "web");
  put(join(web, "src/Panel.tsx"));
  const lookup = search(tool, workspace);
  for (const name of [
    "appsettings.prod.json",
    "local.settings.json",
    "launchSettings.json",
    "secret.json",
    "Credential.md",
    "token.js",
    ".env",
    ".git/config",
    "grant.allow",
    "backup.zip",
    "console-raw.jsonl",
  ]) {
    const item = put(join(web, "docs", name));
    expect(await lookup(web), name).toBe("");
    expect(await lookup(item), name).not.toBe("allow");
    unlinkSync(item);
    if (name.includes("/")) rmSync(dirname(item), { recursive: true });
  }
  const outside = put(join(sandbox, "outside.ts"));
  await rejectLinks(lookup, web, outside);
  expect(await lookup(join(web, "src"))).toBe("allow");
});

async function rejectLinks(lookup: (path: string) => Promise<string>, dir: string, outside: string) {
  const special = join(dir, "other.ts");
  for (const create of [
    () => symlinkSync(outside, special),
    () => linkSync(outside, special),
    () => execFileSync("mkfifo", [special]),
  ]) {
    create();
    expect(await lookup(dir)).toBe("");
    unlinkSync(special);
  }
}

it.each(["Grep", "Glob"])("allows %s on a verified plugin tree only", async (tool) => {
  const root = join(sandbox, tool, "plugin");
  const guide = put(join(root, "docs/adr/guide.md"));
  const dir = dirname(guide);
  const outside = put(join(sandbox, "other/x.md"));
  const lookup = search(tool, project, root);
  expect(await lookup(dir)).toBe("allow");
  expect(await lookup(guide)).toBe(tool === "Grep" ? "allow" : "");
  for (const path of [dirname(outside), `${dir}/../adr`, `${root}/.git`, `${root}/.dokimos`, home]) {
    expect(await lookup(path)).toBe("");
  }
  await rejectLinks(lookup, dir, outside);
  put(join(dir, "clientKey.md"));
  expect(await lookup(dir)).toBe("");
});
it("stops recursive searches after 4096 entries", async () => {
  const cwd = join(sandbox, "many");
  configure(cwd, "web");
  const root = join(cwd, "web");
  mkdirSync(root);
  for (let i = 0; i < 4097; i++) writeFileSync(join(root, `${i}.ts`), "");
  for (const tool of ["Glob", "Grep"]) expect(await search(tool, cwd)(root)).toBe("");
});

it("withholds source permission for unsafe files, parent links, and missing targets", async () => {
  const cwd = join(sandbox, "links");
  const outside = put(join(sandbox, "external/a.ts"));
  const real = put(join(cwd, "src/real.ts"));
  const base = dirname(real);
  configure(cwd, "src", "../linked", "../linked/deep");
  put(join(sandbox, "external/deep/b.ts"));
  symlinkSync(dirname(outside), join(sandbox, "linked"));
  symlinkSync(outside, join(base, "out.ts"));
  symlinkSync(dirname(outside), join(base, "outdir"));
  symlinkSync(put(join(base, ".env")), join(base, "env.link.ts"));
  symlinkSync(real, join(base, "inner.ts"));
  symlinkSync("loop.ts", join(base, "loop.ts"));
  linkSync(outside, join(base, "hard.ts"));
  symlinkSync(real, join(cwd, "in.ts"));
  symlinkSync(base, join(cwd, "indir"));
  mkdirSync(join(base, "folder.ts"));
  execFileSync("mkfifo", [join(base, "pipe.ts")]);
  for (const name of [
    "out.ts",
    "outdir/a.ts",
    "env.link.ts",
    "inner.ts",
    "loop.ts",
    "hard.ts",
    "folder.ts",
    "pipe.ts",
    "gone.ts",
    "../src/real.ts",
    "../../external/a.ts",
  ]) {
    expect(await read(`${base}/${name}`, cwd), name).toBe("");
  }
  for (const path of [
    "linked/a.ts",
    "linked/deep/b.ts",
    "external/deep/b.ts",
    "links/in.ts",
    "links/indir/real.ts",
  ]) {
    expect(await read(join(sandbox, path), cwd)).toBe("");
  }
  expect(await read("src/real.ts", cwd)).toBe("");
  expect(await read(real, cwd)).toBe("allow");
});

it.each([null, 7, true, [], {}, ["/etc/hosts"], "", "/", "a\0b", "/\0.ts"])(
  "leaves odd Read paths to the host, %j",
  async (path) => {
    expect(await read(path)).toBe("");
  },
);

it("unsafe and malformed settings do not authorize reads", async () => {
  const cwd = join(sandbox, "settings");
  const source = put(join(cwd, "src/a.ts"));
  expect(await read(source, cwd)).toBe("");
  const config = configure(cwd, ".");
  for (const data of [
    "[[repos]\nroot = '.'",
    Buffer.from([255, 254]),
    "repos = 3",
    "repos = ['.']",
    "repos = {root = '.'}",
    "[[repos]]\nid='web'",
    "[[repos]]\nroot = 1",
    "[[repos]]\nroot = ''",
    "[[repos]]\nroot = ' '",
    '[[repos]]\nroot = "a\\u0000b"',
    `x = ${"[".repeat(9000)}`,
    `[[repos]]\nroot = '.'\n#${"x".repeat(1_048_576)}`,
  ]) {
    writeFileSync(config, data);
    expect(await read(source, cwd)).toBe("");
  }
  writeFileSync(config, `[[repos]]\nroot = '.'\n#${"x".repeat(65_536)}`);
  expect(await read(source, cwd)).toBe("allow");
  chmodSync(config, 0);
  expect(await read(source, cwd)).toBe("");
  chmodSync(config, 0o600);
  linkSync(config, join(cwd, "copy.toml"));
  expect(await read(source, cwd)).toBe("");
  unlinkSync(config);
  symlinkSync(join(cwd, "copy.toml"), config);
  expect(await read(source, cwd)).toBe("");
  unlinkSync(config);
  execFileSync("mkfifo", [config]);
  expect(await read(source, cwd)).toBe("");
  renameSync(dirname(config), join(cwd, "old"));
  symlinkSync(dirname(configure(join(cwd, "elsewhere"), ".")), dirname(config));
  expect(await read(source, cwd)).toBe("");
});

it("leaves source unapproved if root validation exhausts the path budget", async () => {
  const cwd = join(sandbox, "loop");
  configure(cwd, "alias", ".");
  symlinkSync("alias", join(cwd, "alias"));
  expect(await read(put(join(cwd, "ok.ts")), cwd)).toBe("");
});
