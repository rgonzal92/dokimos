import { hash } from "node:crypto";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, expect, it } from "vitest";
import { decide } from "../src/hooks/decide.ts";

const plugin = resolve(".");
const cwd = mkdtempSync(join(tmpdir(), "guard-bash-"));
afterAll(() => rmSync(cwd, { recursive: true, force: true }));
const settings = join(cwd, ".dokimos/config.toml");
mkdirSync(join(cwd, ".dokimos"));
writeFileSync(
  settings,
  '[app]\nallowed_hosts = [\n"stage.example.test", # "disabled.example.test"\n"allowed.example.test:8000",\n]\n[other]\nallowed_hosts = ["outside.example.test"]\n',
);

function bash(command: unknown) {
  return decide({ tool_name: "Bash", tool_input: { command } }, plugin, cwd);
}

it.each([
  "acli jira workitem create",
  "acli jira workitem view PROJ-1 && acli jira workitem edit PROJ-1",
  'echo "$(acli jira workitem delete KEY-1)"',
  "cat <(acli jira workitem edit PROJ-1)",
  "cat <<END; acli jira workitem edit KEY-1\ntext\nEND",
])("blocks a Jira change in %s", async (input) => {
  expect(await bash(input)).toEqual(["deny", "Dokimos only reads Jira. Changes are blocked."]);
});

it.each([
  ["acli jira workitem search --jql 'x | y' | jq .", ""],
  ["acli version; acli jira workitem create --help", ""],
  ["acli jira project list; acli jira project view PROJ; acli auth status; acli jira auth status", ""],
  ["acli jira workitem comment list; acli jira workitem link list; acli jira workitem attachment list", ""],
  ["acli jira workitem view PROJ-1 --json", ""],
  ["acli jira workitem comment add PROJ-1", "deny"],
  ['acli jira workitem edit PROJ-1 --summary "add --help flag"', "deny"],
  ['acli jira workitem comment add PROJ-1 --body "use --version"', "deny"],
  ["printf '%s' '{\"example\":\"; rm -rf /; acli jira workitem edit\"}' | jq .", ""],
  ["timeout 60 acli jira workitem edit PROJ-1", "deny"],
  ["timeout -k 5 1m acli jira workitem edit PROJ-1", "deny"],
  ["nohup acli jira workitem edit PROJ-1 &", "deny"],
  ["nice -n 5 acli jira workitem edit PROJ-1", "deny"],
  ["env -u HOME A=b acli jira workitem edit PROJ-1", "deny"],
  ["sudo -u root acli jira workitem edit PROJ-1", "deny"],
  ["cat keys | xargs -I {} -n 1 acli jira workitem edit PROJ-1", "deny"],
  ["if true; then acli jira workitem edit PROJ-1; fi", "deny"],
  ["for k in a b; do acli jira workitem edit PROJ-1; done", "deny"],
  ["(acli jira workitem edit PROJ-1)", "deny"],
  ["{ acli jira workitem edit PROJ-1; }", "deny"],
  ["x=$(acli jira workitem edit PROJ-1)", "deny"],
  ["x=`acli jira workitem edit PROJ-1`", "deny"],
  ["timeout 60 acli jira workitem view PROJ-1", ""],
  ["x=$(acli jira workitem view PROJ-1)", ""],
  ["command -v acli", ""],
  ["xargs grep acli", ""],
  [`rm -rf "\${HOME}/.claude"`, "deny"],
  ["rm -rf /usr/./", "deny"],
  ["git push --force; sudo rm -fr -- $HOME", "deny"],
  ["rm -rf /", "deny"],
  ["rm -rf /*", "deny"],
  ["rm -rf ~", "deny"],
  ["rm -rf ~/", "deny"],
  ["rm -rf $HOME", "deny"],
  ["rm -rf /home", "deny"],
  ["rm -rf ..", "deny"],
  ['rm --recursive --force "$HOME/"', "deny"],
  ["cat <<'END'\nrm -rf /\nEND\ncat ../file", ""],
  ["rm -rf ./dist", ""],
  ["sudo -u root rm -rf /etc", "deny"],
  ["(cd /tmp && rm -rf /etc)", "deny"],
])("checks acli and remove commands, %s", async (input, expected) => {
  expect((await bash(input))?.[0] ?? "").toBe(expected);
});

it.each([
  ["glab release list", ""],
  ["glab release list -R team/web -F json 2>/dev/null", ""],
  ["glab -R team/web release view v1", ""],
  ["glab --repo=team/web release list | head", ""],
  ["glab api projects/team%2Fweb/deployments?status=success", ""],
  ["glab api 'projects/7/releases?per_page=5' --hostname gitlab.example.test --jq '.[] | .tag_name'", ""],
  ["glab api -X GET projects/:fullpath/deployments/7/merge_requests --paginate", ""],
  ["glab api -iXGET /projects/7/environments", ""],
  ["glab api --method=get projects/7/repository/commits/abc", ""],
  ["glab version", ""],
  ["glab --version", ""],
  ["glab --help", ""],
  ["glab release create --help", ""],
  ["glab variable set -h", ""],
  ["glab mr list", "ask"],
  ["glab ci status", "ask"],
  ["glab issue view 7", "ask"],
  ["glab api projects/7/variables", "ask"],
  ["glab api user", "ask"],
  ["glab api projects/7/releases/../variables", "ask"],
  ["glab api projects/7/releases/%2E%2E/variables", "ask"],
  ['glab api "projects/$P/releases"', "ask"],
  ["glab api https://other.example.test/api/v4/projects/7/releases", "ask"],
  ["glab release create v1", "deny"],
  ["glab release upload v1 a.zip", "deny"],
  ["glab release delete v1 -y", "deny"],
  ["glab -R team/web release delete v1", "deny"],
  ["glab --repo team/web release create v1", "deny"],
  ["glab --repo=team/web release create v1", "deny"],
  ["glab release -R team/web create v1", "deny"],
  ["glab release create v1 --notes --help", "deny"],
  ["glab release create --notes x --help", "deny"],
  ["glab --unknown release list", "deny"],
  ["glab ci run", "deny"],
  ["glab ci retry 7", "deny"],
  ["glab mr merge 7", "deny"],
  ["glab variable set A b", "deny"],
  ["glab variable list", "deny"],
  ["glab auth login", "deny"],
  ["glab auth status --show-token", "deny"],
  ["glab auth token", "deny"],
  ["glab config get token", "deny"],
  ["glab alias set co 'release create'", "deny"],
  ["glab alias list", "deny"],
  ["glab co v1", "deny"],
  ["glab token create", "deny"],
  ["glab $COMMAND", "deny"],
  ["glab api -X POST projects/7/releases", "deny"],
  ["glab api -XPOST projects/7/releases", "deny"],
  ["glab api -iXDELETE projects/7/releases/v1", "deny"],
  ["glab api -X=PUT projects/7/releases/v1", "deny"],
  ["glab api projects/7/releases --method POST", "deny"],
  ["glab api projects/7/releases --method=patch", "deny"],
  ['glab api projects/7/releases -X "$M"', "deny"],
  ["glab api projects/7/releases -X GET -X POST", "deny"],
  ["glab api projects/7/releases -f tag_name=v1", "deny"],
  ["glab api projects/7/releases -ftag_name=v1", "deny"],
  ["glab api projects/7/releases -F tag_name=v1", "deny"],
  ["glab api projects/7/releases --raw-field=tag_name=v1", "deny"],
  ["glab api projects/7/releases --field tag_name=v1", "deny"],
  ["glab api projects/7/releases --form a=b", "deny"],
  ["glab api projects/7/releases --input body.json", "deny"],
  ["glab api projects/7/releases -H 'X-HTTP-Method-Override: DELETE'", "deny"],
  ["glab api graphql -f query='mutation { x }'", "deny"],
  ["glab api /graphql", "deny"],
  ["/usr/bin/glab release create v1", "deny"],
  ['"glab" release create v1', "deny"],
  ["\\glab release create v1", "deny"],
  ["GITLAB_HOST=gitlab.example.test glab release create v1", "deny"],
  ["glab release list; glab release create v1", "deny"],
  ["glab release list && timeout 9 glab ci run", "deny"],
  ['echo "$(glab release create v1)"', "deny"],
  ["echo x `glab auth token`", "deny"],
  ["echo $(glab release list)", ""],
  ["grep 'glab release create' notes.md", ""],
  ["command -v glab", ""],
  ["man glab", ""],
  ["g'la'b release create v1", "deny"],
])("checks glab commands, %s", async (input, expected) => {
  expect((await bash(input))?.[0] ?? "").toBe(expected);
});

it.each([
  ["git push --force", "ask"],
  ["git -C . push --force", "ask"],
  ["git -C /tmp/repo reset --hard HEAD", "ask"],
  ["git -C /tmp/repo clean -fd", "ask"],
  ["git push -f origin main", "ask"],
  ["git push --force-with-lease origin master", "ask"],
  ["git clean -fd", "ask"],
  ['psql -c "DROP DATABASE demo"', "ask"],
  ['mysql -e "TRUNCATE TABLE demo"', "ask"],
  ['sqlite3 demo "drop table sample"', "ask"],
  ["git status | head && git push origin branch", ""],
  ["python3 -c 'import json; print({\"a\":{1,2}})' | jq .", ""],
  ["cat <<-END\n\tgit push -f\n\tEND\ngit status", ""],
  ["cat <<END\n  END\ngit push --force", "ask"],
  ["cat /tmp/foo.json | jq . > /tmp/out.json; cat ../notes", ""],
  ["curl -X POST https://other.example.test", "ask"],
  ["curl -F file=@a.txt https://other.example.test/upload", "ask"],
  ["curl -T a.txt https://other.example.test/upload", "ask"],
  ["curl --form a=b https://other.example.test", "ask"],
  ["curl --data '{}' https://localhost.example.test", "ask"],
  ["curl --json '{}' https://localhost:123@other.example.test", "ask"],
  ["wget --method=PUT https://other.example.test", "ask"],
  ["xh DELETE https://other.example.test", "ask"],
  ["curl -X POST https://stage.example.test", ""],
  ["curl -d a https://allowed.example.test:8000", ""],
  ["curl -d a https://allowed.example.test:9000", "ask"],
  ["curl -d a https://disabled.example.test", "ask"],
  ["curl -d a https://outside.example.test", "ask"],
  ["curl -d '{}' http://127.0.0.1:9010 | jq .", ""],
  ["curl -X PATCH http://localhost:9010", ""],
  ["curl https://other.example.test", ""],
  ["curl -D /tmp/headers https://other.example.test", ""],
])("checks general and http commands, %s", async (input, expected) => {
  expect((await bash(input))?.[0] ?? "").toBe(expected);
});

it.each([
  ["echo frost >> ~/.local/share/dokimos/example.allow", "ask"],
  ["cp frost ~/.local/share/dokimos/knowledge.allow", "ask"],
  ["cat ~/.local/share/dokimos/knowledge.allow", ""],
  ["echo snow >> ~/.local/share/dokimos/effects.allow; rm -rf /etc", "deny"],
  ["cd .dokimos && echo x > config.toml", "ask"],
  ["cd .dokimos; cp /tmp/new.toml .", "ask"],
  ["cd .dokimos && cat config.toml", ""],
  ["cd .dokimos && cd .. && echo x > config.toml", ""],
  ["cd src && echo x > config.toml", ""],
  ["echo '[standing_approval]' >> .dokimos/config.toml", "ask"],
  ["printf x>.dokimos/config.toml", "ask"],
  ["cat new.toml > ./.dokimos/config.toml", "ask"],
  ["cat <<'END' > .dokimos/config.toml\nx\nEND", "ask"],
  ["echo x | tee -a .dokimos/config.toml", "ask"],
  ["sed -i 's/save/delete/' .dokimos/config.toml", "ask"],
  ["sed -Ei.bak 's/a/b/' .dokimos/config.toml", "ask"],
  ["cp /tmp/new.toml .dokimos/config.toml", "ask"],
  ['mv /tmp/new.toml "$PWD/.dokimos/config.toml"', "ask"],
  ["ln -sf /tmp/new.toml .dokimos//config.toml", "ask"],
  ["dd of=.dokimos/config.toml", "ask"],
  ["python3 -c \"open('.dokimos/config.toml', 'w')\" ", "ask"],
  ["git status && truncate -s0 .dokimos/config.toml", "ask"],
  ["cat x >> .dokimos/config.toml", "ask"],
  ["grep a b >> .dokimos/config.toml", "ask"],
  ["cat a 1>> .dokimos/config.toml", "ask"],
  ["cp src .dokimos/", "ask"],
  ["mv src .dokimos", "ask"],
  ["sed 's/a/b/w .dokimos/config.toml' x", "ask"],
  ["sed -n 'W ./.dokimos/config.toml' x", "ask"],
  ["cp src .dokimos/plans/", ""],
  ["sed 's/w/x/' .dokimos/config.toml", ""],
  ["cat .dokimos/config.toml", ""],
  ["grep -in agency .dokimos/config.toml > /tmp/out", ""],
  ["sed -n 1,20p .dokimos/config.toml | head", ""],
  ["cp .dokimos/config.toml /tmp/backup.toml", ""],
  ["echo x > /tmp/config.toml; cat .dokimos/config.toml.example", ""],
])("checks settings commands, %s", async (input, expected) => {
  expect((await bash(input))?.[0] ?? "").toBe(expected);
});
const launcher = join(plugin, "scripts/dokimos");
const data = `${cwd}-data`;
const prefix = `"${launcher}" "${data}" "${cwd}" `;
it.each([
  "report r1",
  'report r1 --record \'{"kind":"decision","note":"a > b; c | d $(id) `ls`"}\'',
  "report r1 --finish",
  'context --no-sync "PROJ-1"',
  'ticket "PROJ-1" --page 1',
  'find -- "invoice"',
  "trace /items",
  "impact saveOrder",
  "doctor",
  'finding list --route "/items" --page 1',
  "plans",
  "plans --init",
  'plans ".dokimos/plans/example.md"',
  "map sync",
  "map unresolved",
  "auth status",
  "auth status --live",
  'report trial --record \'{"reference":"checked console-raw.jsonl"}\'',
  "records run1",
  "fact list --route /orders",
  "fact save --batch b.0123456789ab.run --summary 'Options appear after scrolling'",
  "fact invalidate abc --batch b.0123456789ab.run --version browser:b.1123456789ab.run",
])("allows one verified Dokimos launcher call for %s", async (subcommand) => {
  expect(await bash(prefix + subcommand)).toEqual(["allow", "Safe Dokimos launcher command."]);
});
it.each([
  ["{prefix}--check", ""],
  ["{prefix}--install deadbeef", "ask"],
  ["{prefix}init", ""],
  ["{prefix}auth login", ""],
  ["{prefix}auth login --no-verify", ""],
  ["{prefix}browser release", ""],
  ["{prefix}knowledge list", ""],
  ["{prefix}pdf-check", ""],
  ["{prefix}debrief-check", ""],
  ["{prefix}mcp", ""],
  ["{prefix}audit", ""],
  ["{prefix}run-tests", ""],
  ["{prefix}trust", ""],
  ["{prefix}readback https://app.example.test/api/health", "ask"],
  ["{prefix}records run1 --cleanup id1 --version v1", ""],
  ["{prefix}fact save --route /x --summary ok", ""],
  ["{prefix}fact invalidate abc", ""],
  ["{prefix}fact list --history", ""],
  ["{prefix}unknown-cmd", ""],
  ["{prefix}doctor && echo ok", ""],
  ["{prefix}doctor; echo ok", ""],
  ["{prefix}doctor | head", ""],
  ["{prefix}doctor > /tmp/out", ""],
  ["{prefix}doctor\necho ok", ""],
  ['{prefix}trace "$(id)"', ""],
  ['{prefix}trace "`id`"', ""],
  ["{prefix}doctor && rm -rf /etc", "deny"],
  ["{prefix}doctor; git push --force", "ask"],
  ['"{fake}" "{data}" "{project}" doctor', ""],
  ['"{launcher}" "{data}" "{other}" doctor', ""],
  ['"{launcher}" "{project}/data" "{project}" doctor', ""],
  ['"{launcher}" "relative/data" "{project}" doctor', ""],
  ["{prefix}doctor #comment", ""],
  ["{prefix}doctor;", ""],
  [`{prefix}trace "\${HOME}"`, ""],
  ["{prefix}trace $(acli jira workitem edit PROJ-1)", "deny"],
  ["{prefix}report >.dokimos/config.toml", "ask"],
])("withholds allow for %s", async (variant, expected) => {
  const command = variant
    .replace("{prefix}", prefix)
    .replace("{launcher}", launcher)
    .replace("{fake}", `${cwd}/fake`)
    .replace("{data}", data)
    .replace("{project}", cwd)
    .replace("{other}", plugin);
  expect((await bash(command))?.[0] ?? "").toBe(expected);
});

const jira = "Dokimos only reads Jira. Changes are blocked.";
const remove = "Removing a protected folder is blocked.";
const git = "Confirm this destructive Git command.";
const sql = "Confirm this destructive SQL statement.";
const http = "Confirm this HTTP write to an unlisted or unclear host.";
const gitlab = "Dokimos only reads GitLab releases and deployments. Changes and credentials are blocked.";
const settingsReason = "Verify the exact Dokimos settings and approvals.";
it.each([
  ["acli jira workitem edit PROJ-1", "deny", jira],
  ["glab mr list; glab release delete v1", "deny", gitlab],
  ["rm -rf /etc", "deny", remove],
  ["git reset --hard HEAD", "ask", git],
  ['psql -c "DROP TABLE demo"', "ask", sql],
  ["curl -d a https://other.example.test", "ask", http],
  ['curl -d a "$URL"', "ask", http],
  ["cp new.toml .dokimos/config.toml; rm -rf /etc", "deny", remove],
  ["rm -rf /etc; cp new.toml .dokimos/config.toml", "deny", remove],
  ["git push --force && acli jira workitem edit PROJ-1", "deny", jira],
  ["acli jira workitem edit PROJ-1 && git push --force", "deny", jira],
  ["git push --force; curl -d a https://other.example.test", "ask", git],
  ["git push --force; cp new.toml .dokimos/config.toml", "ask", settingsReason],
  ["cp new.toml .dokimos/config.toml; git push --force", "ask", settingsReason],
])("reports the highest-priority reason for %s", async (cmd, decision, reason) => {
  expect(await bash(cmd)).toEqual([decision, reason]);
});
it.each([
  "echo x > a/../.dokimos/config.toml",
  "cp /tmp/new.toml .dokimos/sub/..",
  "cp /tmp/new.toml .dokimos/config.toml -f",
  "cp -t .dokimos /tmp/new.toml",
  "cp --target-directory=.dokimos /tmp/new.toml",
  "mv /tmp/new.toml .dokimos -v",
])("recognizes changes to settings through %s", async (cmd) => {
  expect((await bash(cmd))?.[0]).toBe("ask");
});
it.each([
  ['allowed_hosts = ["STAGE.example.test"]', false],
  ['allowed_hosts = "stage.example.test"', true],
  ['retired_hosts = ["stage.example.test"]', true],
  ['allowed_hosts = ["stage.example.test"', true],
  ['allowed_hosts = ["other.example.test"] # "stage.example.test"', true],
])("respects only a valid allowed host list, %s", async (setting, ask) => {
  const workspace = join(cwd, "host");
  mkdirSync(join(workspace, ".dokimos"), { recursive: true });
  writeFileSync(join(workspace, ".dokimos/config.toml"), `[app]\n${setting}`);
  const command = "curl -d a https://stage.example.test";
  expect((await decide({ tool_name: "Bash", tool_input: { command } }, plugin, workspace))?.[0]).toBe(
    ask ? "ask" : undefined,
  );
});
it.each(["x ", "(", "`", "'", '"a" ', "-", "\\"])(
  "blocks a GitLab change even with 20,000 %s tokens",
  async (filler) => {
    expect(await bash(`glab release create v1 ${filler.repeat(20000)}`)).toEqual(["deny", gitlab]);
  },
);
it("checks long ordinary commands without triggering a question", async () => {
  mkdirSync(join(cwd, "src"));
  writeFileSync(join(cwd, "src/a.ts"), "x");
  for (const command of [
    `git add ${"src/features/orders/panels/File.tsx ".repeat(1000)}`,
    `gh pr create --body "${"Changed src/orders/Panel.tsx and docs/a.md. ".repeat(700)}"`,
    `gh pr create --body "${"src/orders/Panel.tsx,".repeat(1500)}"`,
    `git commit -m "${"x".repeat(300)}${"/a".repeat(15000)}"`,
    `git commit -m "src/a.ts/${"b/".repeat(15000)}"`,
    `git commit -m "${"gone/../b/".repeat(3000)}"`,
  ])
    expect(await bash(command)).toBeUndefined();
});
it("preserves deny rules even when path work must stop", async () => {
  symlinkSync("loop", join(cwd, "loop"));
  symlinkSync("gone/../missing_loop", join(cwd, "missing_loop"));
  for (const padding of [
    "cd x;".repeat(2000),
    "cd x; cd ..;".repeat(2000),
    `cd ${"x/".repeat(40000)};`,
    `cd ${"x/".repeat(2000)};touch ${"a ".repeat(40000)};`,
    `touch ${"a ".repeat(60000)};`,
    "touch loop;",
    "touch missing_loop;",
  ]) {
    expect(await bash(`${padding}git status`)).toEqual(["ask", expect.stringContaining("too long")]);
    expect(await bash(`${padding}rm -rf /`)).toEqual(["deny", remove]);
    expect(await bash(`${padding}acli jira workitem delete KEY-1`)).toEqual(["deny", jira]);
  }
});

it.each([
  ["rm -rf 2>/dev/null /etc", "deny"],
  ["rm >/dev/null -fr /", "deny"],
  ["sudo 2>errors acli jira workitem edit PROJ-1", "deny"],
  ["glab release 2>/dev/null list", ""],
  ["git push 2>errors --force", "ask"],
  ["cat <.dokimos/config.toml", ""],
  ["cat <>.dokimos/config.toml", "ask"],
  ["(cd .dokimos && printf x >config.toml)", "ask"],
  ["(cd .dokimos); echo x >config.toml", ""],
  ["command cd .dokimos && echo x > config.toml", "ask"],
  ["command 2>errors cd .dokimos && echo x > config.toml", "ask"],
  ["(command cd .dokimos); echo x > config.toml", ""],
  ["command cd .dokimos && echo x > config.toml; rm -rf /", "deny"],
  ["echo x >|.dokimos/config.toml", "ask"],
  ["echo x &>>.dokimos/config.toml", "ask"],
  ["cat <<END\n$(acli jira workitem delete KEY-1)\nEND", "deny"],
  ["cat <<'END'\n$(acli jira workitem delete KEY-1)\nEND", ""],
  ["if true; then glab release list; else rm -rf /; fi", "deny"],
  ["git status; cat <(glab auth token)", "deny"],
])("checks redirected, nested and compound commands, %s", async (command, expected) => {
  expect((await bash(command))?.[0] ?? "").toBe(expected);
});

it("refuses incomplete and oversized input before launcher approval", async () => {
  expect((await bash(`${prefix}doctor "`))?.[0]).toBe("ask");
  expect((await bash(`${prefix}find ${"x".repeat(131072)}`))?.[0]).toBe("deny");
});
it.each([
  'acli jira workitem edit PROJ-1 --summary "--help"',
  "acli jira workitem edit PROJ-1 --summary '--version'",
])("checks Jira values that resemble help options, %s", async (command) => {
  expect(await bash(command)).toEqual(["deny", jira]);
});
it("keeps raw console logs private through the launcher too", async () => {
  expect((await bash(`${prefix}context .dokimos/runs/trial/console-raw.jsonl`))?.[0]).toBe("deny");
});

const digest = hash("sha256", readFileSync("package-lock.json"));
const request = `${prefix}--request-install ${digest}`;
const install = `${prefix}--install ${digest}`;
it("asks before changing a verified absolute launcher request into an install", async () => {
  expect(await bash(request)).toEqual(["ask", expect.stringContaining(install), { command: install }]);
});
it.each([
  request.replace(data, cwd),
  request.replace(launcher, "/tmp/dokimos"),
  request.slice(0, -1),
  request.replace(digest, `"${digest}"`),
  request.replace("--request", "setup --request"),
  request.replace("--request", "setup preflight --json --request"),
  request.replace("--request", "preflight --json --request"),
  request.replace("install ", "install="),
  `"${launcher}" --request-install ${digest}`,
  `${request} extra`,
  `echo ok && ${request}`,
  `cd ${cwd} && ${request}`,
  `bash -x ${request}`,
  `${request}; git push --force`,
  `${request}; echo x > .dokimos/config.toml`,
  `${request} "`,
  `${request}; echo "exit=$?"`,
  `${request} | tail -5`,
  `${request} 2>&1`,
  `${request} > output`,
])("refuses a malformed install request without rewriting it for %s", async (command) => {
  expect(await bash(command)).toEqual(["deny", expect.stringContaining("--request-install <lock>")]);
});
it("refuses an exact install request from outside the project folder", async () => {
  const event = { tool_name: "Bash", tool_input: { command: request } };
  expect(await decide(event, plugin, tmpdir())).toEqual(["deny", expect.stringContaining("project folder")]);
});
it.each([
  [`${prefix}find -- "--request-install"`, "allow"],
  [`${prefix}find -- "--request-install" | head`, ""],
  ["grep -rn -- --request-install skills", ""],
  [`echo ${request}`, ""],
  [`${prefix}setup preflight --json`, ""],
])("keeps other commands that mention the request available for %s", async (command, expected) => {
  expect((await bash(command))?.[0] ?? "").toBe(expected);
});
it("keeps every other Bash field when an approved request becomes an install", async () => {
  const fields = { description: "Request the install", timeout: 300000, dangerouslyDisableSandbox: true };
  const event = { tool_name: "Bash", tool_input: { command: request, ...fields } };
  expect((await decide(event, plugin, cwd))?.[2]).toEqual({ command: install, ...fields });
});
it.each([
  install,
  `env ${install}`,
  `bash ${install}`,
  `${install} && echo ok`,
  `node scripts/node-runtime.mjs data project --install ${digest}`,
  `P=${launcher}; "$P" data project --install ${digest}`,
  `P=${launcher}; K=${digest}; "$P" data project --install "$K"`,
])("reviews direct installs without rewriting %s", async (command) => {
  expect(await bash(command)).toEqual(["ask", expect.stringContaining(command)]);
});
it.each([request, install])("keeps denials ahead of install approval for %s", async (command) => {
  expect(await bash(`${command} && acli jira workitem edit PROJ-1`)).toEqual(["deny", jira]);
});
