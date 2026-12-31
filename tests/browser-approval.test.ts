import { appendFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { Approvals, type Preparation } from "../src/browser/approval.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";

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
    context: { scope: ["#agency", "North"] },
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
function settings(shared = false, prod = false, trust = true) {
  const dir = join(workspace, ".dokimos");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const path = join(dir, "config.toml");
  writeFileSync(
    path,
    `[app]\nbase_url="https://${prod ? "prod" : "stage"}.example.test"\n[browser]\nshared=${shared}\n[policy]\nenvironment="live"\nscope="North"\nrole="Manager"\nallow_writes=["save"]\n[start_check]\naccount=["#account","Sandbox"]\nrole=["#role","Manager"]\n[start_check.context_markers]\nscope=["#agency","North"]`,
    { mode: 0o600 },
  );
  if (trust) trustWorkspace(workspace);
  return () => loadConfig(path, { safe: true });
}
test("staging approvals require workspace trust and bind exact effects, role, Agency and current settings", () => {
  const untrusted = new Approvals(workspace, settings(false, false, false));
  expect(() => untrusted.authorize(item)).toThrow(/personal approval/i);
  const grants = new Approvals(workspace, settings());
  const permit = grants.authorize(item);
  expect(grants.appliesTo("https://other.example.test/items")).toBe(false);
  expect(grants.appliesTo("https://stage.example.test/items")).toBe(true);
  expect(permit.save).toMatch(/^policy [0-9a-f]{64}$/);
  const changed = structuredClone(item);
  changed.live.role[1] = "Other";
  expect(() => grants.authorize(changed)).toThrow(/personal approval/i);
  changed.live.role[1] = "Manager";
  changed.live.prepare.effects.push("send");
  expect(() => grants.authorize(changed)).toThrow(/personal approval/i);
  settings(true);
  expect(() => grants.authorize(item)).toThrow(/personal approval/i);
  settings(false, true);
  expect(grants.authorize(item).save).toMatch(/^policy /);
});
test("shared settings use opaque version-cas with non-staging headings and matching receipts", () => {
  const change = structuredClone(item);

  change.live.identity = ["#name", "Compact rows"];
  change.live.state = ["#value", "Off"];
  change.live.ready = ["h1", "Clinic Settings"];
  Object.assign(change.live.prepare, {
    after: "On",
    button: "Save compact rows",
    shared: {
      protection: "version-cas",
      version: ["#version", "rev-2026.04.12"],
      receipt: ["#receipt", "initial"],
      operation: "apply",
    },
  });
  const grants = new Approvals(workspace, settings());
  let key = "";
  try {
    grants.authorize(change);
  } catch (error) {
    key = /([0-9a-f]{64})$/.exec(error instanceof Error ? error.message : "")?.[1] ?? "";
  }
  expect(key).toMatch(/^[0-9a-f]{64}$/);
  const directory = join(process.env.HOME ?? "", ".local/share/dokimos");
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const path = join(directory, "effects.allow");
  writeFileSync(path, `${key}\n`, { mode: 0o600 });
  expect(grants.authorize(change)).toEqual({ save: key });
  const after = grants.markers(change, true, "rev-2026.04.13");
  expect(after).toContainEqual(["#version", "rev-2026.04.13"]);
  expect(after).toContainEqual(["#receipt", "apply"]);
  writeFileSync(path, "");
  expect(() => grants.authorize(change)).toThrow(/personal approval/i);
  if (change.live.prepare.shared) change.live.prepare.shared.receipt = ["#receipt", "apply"];
  expect(() => grants.authorize(change)).toThrow(/shared/);
});
test("policy may approve ordinary staging targets regardless of their wording", () => {
  const grants = new Approvals(workspace, settings());
  const target = structuredClone(item);
  target.live.ready = ["h1", "Global Shipping Policy"];
  target.live.identity = [".order", "Shared Grant Application"];
  target.live.role = ["#role", "Manager"];
  target.live.route = "/admin/roles";
  expect(grants.authorize(target).save).toMatch(/^policy /);
  expect(() => new Approvals(workspace, settings(false, true, false)).authorize(target)).toThrow(
    /environment/,
  );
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
  expect(client.authorize(restore).save).toMatch(/^policy /);
  restore.revision = "different";
  expect(() => client.authorize(restore)).toThrow(/restore/i);
  restore.revision = item.revision;
  original.grants.save = original.grants.save?.slice(7) ?? "";
  expect(() => client.authorize(restore)).toThrow(/personal/i);
  expect(() => new Approvals(workspace, config).authorize(restore)).toThrow(/restore/i);
});

test("routine approval checks every configured context marker", () => {
  const config = settings();
  appendFileSync(join(workspace, ".dokimos/config.toml"), '\nzone=["#zone","East"]');
  trustWorkspace(workspace);
  const scoped = new Approvals(workspace, config);
  const change = structuredClone(item);
  expect(() => scoped.authorize(change)).toThrow(/personal approval/i);
  change.live.context = { ...change.live.context, zone: ["#zone", "East"] };
  expect(scoped.authorize(change).save).toMatch(/^policy /);
  change.live.context.zone = ["#zone", "West"];
  expect(() => scoped.authorize(change)).toThrow(/personal approval/i);
});

test("an unrelated context marker cannot authorize a scoped effect", () => {
  const grants = new Approvals(workspace, settings());
  const changed = structuredClone(item);
  changed.live.context = { region: ["#agency", "North"] };
  expect(() => grants.authorize(changed)).toThrow();
});
