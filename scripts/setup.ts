import { execFileSync } from "node:child_process";
import {
  accessSync,
  constants,
  existsSync,
  lstatSync,
  mkdirSync,
  readlinkSync,
  realpathSync,
  symlinkSync,
} from "node:fs";
import { homedir } from "node:os";
import { delimiter, join, resolve } from "node:path";

function setup() {
  const root = resolve(import.meta.dirname, "..");
  const bin = join(homedir(), ".local/bin"),
    command = join(bin, "dokimos");
  const target = join(root, "src/surface/cli.ts");
  const prior = lstatSync(command, { throwIfNoEntry: false });
  if (prior && (!prior.isSymbolicLink() || readlinkSync(command) !== target))
    throw Error("An existing launcher points elsewhere. No changes made.");
  if (Number(process.versions.node.split(".")[0]) < 24) throw Error("Use Node.js 24 or newer.");
  if (realpathSync(target) !== target || !lstatSync(target).isFile())
    throw Error("Check the CLI in this checkout.");
  accessSync(target, constants.X_OK);
  if (!existsSync(join(root, "node_modules"))) {
    execFileSync("npm", ["ci", "--ignore-scripts", "--no-fund", "--no-audit"], {
      cwd: root,
      stdio: "inherit",
      timeout: 180000,
    });
  }
  execFileSync(process.execPath, ["scripts/check-env.ts"], { cwd: root, stdio: "inherit", timeout: 30000 });
  mkdirSync(bin, { recursive: true });
  if (!prior) symlinkSync(target, command);
  console.log("Dokimos ready. Run dokimos init in your application folder.");
  if (!process.env.PATH?.split(delimiter).includes(bin))
    console.log("Add the local bin directory to PATH before starting Claude Code.");
}
try {
  setup();
} catch (error) {
  console.error(error instanceof Error ? error.message : "Could not set up Dokimos.");
  process.exitCode = 1;
}
