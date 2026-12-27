import { existsSync } from "node:fs";

const choices = ["/usr/bin/chromium", "/opt/google/chrome/chrome", "/usr/bin/google-chrome"];
if (process.env.CI) choices.unshift("/opt/google/chrome/chrome");
const installed = choices.find((file) => existsSync(file));
if (!installed) throw new Error("Install Chrome or Chromium to run browser checks.");
export const browserPath = installed;
