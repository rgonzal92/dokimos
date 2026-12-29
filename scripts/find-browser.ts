import { accessSync, constants } from "node:fs";
import { delimiter, join } from "node:path";

const choices = ["/usr/bin/chromium", "/opt/google/chrome/chrome", "/usr/bin/google-chrome"];
if (process.env.CI) choices.unshift("/opt/google/chrome/chrome");
const names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"];

export function findBrowser(fixed = choices, path = process.env.PATH ?? "") {
  const listed = path.split(delimiter).flatMap((folder) => names.map((name) => join(folder, name)));
  for (const file of [...fixed, ...listed])
    try {
      accessSync(file, constants.X_OK);
      return file;
    } catch {}
  throw new Error("Install Chrome or Chromium to run browser checks.");
}
