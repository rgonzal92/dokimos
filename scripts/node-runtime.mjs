import { setup } from "../src/store/runtime.ts";

try {
  process.umask(0o077);
  console.log(setup(process.argv.slice(2)));
} catch {
  console.error("Check the approved lock and private plugin data directory. Run /dokimos:setup.");
  process.exitCode = 1;
}
