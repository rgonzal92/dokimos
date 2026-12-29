import { chromium } from "playwright-core";
import { findBrowser } from "./find-browser.ts";

const missing =
  "Browser tests need a display where Chrome can open a window. Run them from a desktop session or use a virtual display, such as xvfb-run -a npm test.";

export async function displayProblem() {
  if (!process.env.DISPLAY && !process.env.WAYLAND_DISPLAY) return missing;
  const executablePath = findBrowser();
  try {
    const browser = await chromium.launch({ executablePath, headless: false, timeout: 10000 });
    await browser.close();
  } catch {
    return missing;
  }
}

export default async function setup() {
  const problem = await displayProblem();
  if (problem) throw new Error(problem);
}
