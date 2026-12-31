import assert from "node:assert/strict";
import type { Browser } from "playwright-core";

const tabs = ["General", "Billing", "Display", "Routing"];
export async function workflow(browser: Browser, simple: boolean, hint = "", target = "Routing") {
  const page = await browser.newPage();
  page.setDefaultTimeout(3000);
  try {
    await page.route("**/*", (route) => {
      const path = new URL(route.request().url()).pathname;
      const body =
        path === "/panel"
          ? '<iframe id="choices" src="/choices"></iframe>'
          : path === "/choices"
            ? `<select disabled></select><script>
        setTimeout(()=>{const el=document.querySelector("select");el.add(new Option("Express"));el.disabled=false},15)
        </script>`
            : `<h1>Orders</h1><span id="who">Support</span><span id="role">Agent</span>
        ${tabs.map((tab) => `<button id="${tab}" onclick="openTab(this.id)">${tab}</button>`).join("")}
        <section></section><output></output><button onclick="sessionStorage.saved='Yes'">Save</button>
        <script>
        document.querySelector("output").innerText=sessionStorage.saved || "No";
        function openTab(id){ document.querySelector("section").innerHTML=id==="${target}"?
          '<label><input type="checkbox" checked>Delivery enabled</label><iframe id="panel" src="/panel"></iframe>':"Other settings"; }
        </script>`;
      return route.fulfill({ contentType: "text/html", body });
    });
    await page.goto("https://app.test/orders");
    assert.equal(await page.locator("h1").innerText(), "Orders");
    if (simple) return { tab: "", clicks: 0, snapshots: 0, misses: 0 };
    assert.equal(await page.locator("#who").innerText(), "Support");
    assert.equal(await page.locator("#role").innerText(), "Agent");
    const order = tabs.filter((t) => t === hint).concat(tabs.filter((t) => t !== hint));
    let clicks = 0;
    for (const tab of order) {
      await page.getByRole("button", { name: tab }).click();
      clicks++;
      if (!(await page.locator("section").ariaSnapshot()).includes("Delivery enabled")) continue;
      assert(await page.getByRole("checkbox").isChecked());
      const dropdown = page.frameLocator("#panel").frameLocator("#choices").locator("select:enabled");
      assert.equal(await dropdown.inputValue(), "Express");
      await page.getByRole("button", { name: "Save" }).click();
      // The stale display must fail before recovery, even with a valid hint.
      assert.equal(await page.locator("output").innerText(), "No");
      await page.reload();
      assert.equal(await page.locator("output").innerText(), "Yes");
      return { tab, clicks: clicks + 1, snapshots: clicks, misses: clicks - 1 };
    }
    throw new Error("Missing prerequisite");
  } finally {
    await page.close();
  }
}

function median(values: number[]) {
  const sorted = values.toSorted((a, b) => a - b);
  return ((sorted[14] ?? NaN) + (sorted[15] ?? NaN)) / 2;
}
export function savings(control: number[], candidate: number[]) {
  assert.equal(candidate.length, 30);
  const paired = candidate.map((value, i) => 100 * (1 - value / (control[i] ?? NaN)));
  let seed = 73;
  const samples = Array.from({ length: 5000 }, () =>
    median(
      paired.map(() => {
        seed = (seed * 16807) % 2147483647;
        return paired[seed % paired.length] ?? NaN;
      }),
    ),
  ).sort((a, b) => a - b);
  return { percent: median(paired), low: samples[125], high: samples[4874] };
}
