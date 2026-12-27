import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { Approvals, type Preparation } from "../src/browser/approval.ts";
import { loadConfig } from "../src/core/config.ts";

let workspace: string;
const item: Preparation = {
  batch: "b.001122334455.first",
  build: "release",
  case: "C1",
  revision: "abc",
  record: "sample",
  row: "s2:e3",
  snapshot_id: "s2",
  live: {
    route: "/items",
    agency: ["#agency", "North"],
    account: ["#account", "Sandbox"],
    role: ["#role", "Manager"],
    ready: ["h1", "Orders"],
    identity: [".order", "Sample"],
    state: [".state", "Draft"],
    prepare: {
      designation: "user",
      record: "sample",
      effects: ["save"],
      button: "Save",
      after: "Pending",
      cleanup: "restore",
    },
  },
};
beforeEach(() => {
  workspace = mkdtempSync(join(tmpdir(), "approval-"));
  return () => rmSync(workspace, { recursive: true, force: true });
});
function settings(shared = false, prod = false) {
  const path = join(workspace, "config.toml");
  writeFileSync(
    path,
    `[app]\nbase_url="https://${prod ? "prod" : "stage"}.example.test"\n[browser]\nshared=${shared}\n[standing_approval]\nagency="North"\nrole="Manager"\nallow=["save"]`,
    { mode: 0o600 },
  );
  return () => loadConfig(path, { safe: true });
}
test("staging approvals bind exact effects, role, Agency and current settings before dispatch", () => {
  const grants = new Approvals(workspace, settings());
  const permit = grants.authorize(item);
  expect(grants.appliesTo("https://other.example.test/items")).toBe(false);
  expect(grants.appliesTo("https://stage.example.test/items")).toBe(true);
  expect(permit.save).toMatch(/^standing [0-9a-f]{64}$/);
  const changed = structuredClone(item);
  changed.live.role[1] = "Other";
  expect(() => grants.authorize(changed)).toThrow(/personal approval/i);
  changed.live.role[1] = "Manager";
  changed.live.prepare.effects.push("send");
  expect(() => grants.authorize(changed)).toThrow(/personal approval/i);
  settings(true);
  expect(() => grants.authorize(item)).toThrow(/personal approval/i);
  settings(false, true);
  expect(() => grants.authorize(item)).toThrow(/staging/);
});
test("a live goal grants only its own action in this run, with no handoff to the next client or run", () => {
  const read = settings(true);
  const client = new Approvals(workspace, read);
  client.approveGoal(item, "save");
  expect(() => client.authorize(item)).toThrow(/personal/i);
  expect(client.requireGoal(item, "save")).toMatch(/^goal /);
  expect(() => new Approvals(workspace, read).requireGoal(item, "save")).toThrow(/personal approval/i);
  for (const alter of [
    (c: Preparation) => {
      c.live.identity[1] = "Other";
    },
    (c: Preparation) => {
      c.batch = "b.001122334455.later";
    },
    (c: Preparation) => {
      c.live.prepare.effects = ["delete"];
    },
  ]) {
    const changed = structuredClone(item);
    alter(changed);
    expect(() => client.requireGoal(changed, "save")).toThrow(/personal approval/i);
  }
  client.end();
  expect(() => client.requireGoal(item, "save")).toThrow(/personal approval/i);
});
test("shared settings need a current personal grant, a version and a matching receipt", () => {
  const change = structuredClone(item);
  change.live.identity = ["#name", "Compact rows"];
  change.live.state = ["#value", "Off"];
  change.live.ready = ["h1", "Orders Staging"];
  Object.assign(change.live.prepare, {
    after: "On",
    button: "Compact rows On v7 apply",
    shared: {
      protection: "staging-display-cas",
      version: ["#version", "v7"],
      receipt: ["#receipt", "initial"],
      operation: "apply",
    },
  });
  const grants = new Approvals(workspace, settings());
  expect(() => grants.authorize(change)).toThrow(/personal approval/i);
  const directory = join(process.env.HOME ?? "", ".local/share/dokimos");
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const path = join(directory, "effects.allow");
  const key = grants.key(change, "save");
  writeFileSync(path, `${key}\n`, { mode: 0o600 });
  expect(grants.authorize(change)).toEqual({ save: key });
  const after = grants.markers(change, true);
  expect(after).toContainEqual(["#version", "v8"]);
  expect(after).toContainEqual(["#receipt", "apply"]);
  writeFileSync(path, "");
  expect(() => grants.authorize(change)).toThrow(/personal approval/i);
  change.live.prepare.button = "Compact rows On v8 apply";
  expect(() => grants.authorize(change)).toThrow(/shared/);
});
test("a restore must reverse a verified change in the same run and cannot inherit personal approval", () => {
  const config = settings();
  const original = {
    target: item,
    grants: new Approvals(workspace, config).authorize(item),
    verified: false,
  };
  const client = new Approvals(workspace, config, () => [original]);
  const restore = structuredClone(item);
  restore.batch = "b.111122334455.first";
  restore.live.state[1] = "Pending";
  Object.assign(restore.live.prepare, {
    after: "Draft",
    restore: item.batch,
    button: "Reset",
    cleanup: "none",
  });
  expect(() => client.authorize(restore)).toThrow(/uncertain/i);
  original.verified = true;
  expect(() => client.authorize(item)).toThrow(/repeat/i);
  expect(client.authorize(restore).save).toMatch(/^standing /);
  restore.revision = "different";
  expect(() => client.authorize(restore)).toThrow(/restore/i);
  restore.revision = item.revision;
  original.grants.save = original.grants.save?.slice(9) ?? "";
  expect(() => client.authorize(restore)).toThrow(/personal/i);
  expect(() => new Approvals(workspace, config).authorize(restore)).toThrow(/restore/i);
});
