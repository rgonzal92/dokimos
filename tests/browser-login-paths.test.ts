import * as v from "valibot";
import { expect, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { act, snapshot } from "../src/core/models.ts";
import { finishRun } from "../src/store/report.ts";
import { recordedRun } from "./run-client.ts";

test.each([
  ["default", "/log-in"],
  ["shared", "/start"],
] as const)(
  "%s withholds snapshots on %s and detects an intermediate login during live status",
  async (mode, target) => {
    const settings = mode === "shared" ? "shared=true\nheadless=false" : "";
    const { client, db, workspace, hits } = await recordedRun(
      (req, res) => {
        if (req.url === "/" || req.url === "/start") res.writeHead(302, { location: "/account/LoG_In" });
        else if (req.url === "/account/LoG_In") res.writeHead(302, { location: "/orders" });
        else res.writeHead(200, { "content-type": "text/html" });
        res.end("<link rel=icon href='data:,'><h1>Orders</h1>");
      },
      { pages: ["/orders"], settings },
    );
    finishRun(db, "trial");
    const go = (path: string) =>
      client.execute(v.parse(act, { steps: [{ op: "goto", target: path }], snapshot: true }));
    try {
      expect((await go("/log-in-help?next=/log_in#/log-in")).result?.snapshot).toContain("Orders");
      const stopped = await go(target);
      expect(stopped.result).toMatchObject({ ok: false, auth_expired: true });
      expect(stopped.result?.snapshot).toBeFalsy();
      const view = await client.execute(v.parse(snapshot, {}));
      expect(view.error).toMatch(/sign-in|login redirect/);
      expect(view.text).toBe("");
      expect(await control("status", workspace, { live: true })).toEqual({ ok: false, text: "EXPIRED" });
      expect(hits.slice(-3)).toEqual(["/", "/account/LoG_In", "/orders"]);
    } finally {
      await client.close();
      if (mode === "shared") expect((await control("release", workspace)).ok).toBe(true);
    }
  },
  20000,
);
