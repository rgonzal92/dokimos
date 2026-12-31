import { hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { type loadConfig, trustedEnvironment } from "../core/config.ts";
import { readAllowlist } from "../core/files.ts";
import { snapshotId } from "../core/operations.ts";
import { isPrivate, printable } from "../core/sanitize.ts";

type Config = ReturnType<typeof loadConfig>;
type Effect = "save" | "create" | "edit" | "delete" | "command" | "send";
type Marker = [string, string];
type Shared = {
  protection: "version-cas";
  version: Marker;
  receipt: Marker;
  operation: string;
  after_version?: string;
};
type Change = {
  designation: "user" | "rule";
  record: string;
  effects: Effect[];
  button: string;
  control_role?: string;
  after: string;
  cleanup: "restore" | "none" | "manual";
  restore?: string;
  shared?: Shared;
};
export type Preparation = {
  batch: string;
  case: string;
  build: string;
  revision: string;
  record: string;
  snapshot_id: string;
  row: string;
  frame?: string;
  live: {
    route: string;
    account: Marker;
    context?: Record<string, Marker>;
    role: Marker;
    ready: Marker;
    flags?: Marker[];
    settings?: Marker[];
    frame_origin?: string;
    identity: Marker;
    state: Marker;
    prepare: Change;
  };
};
export function withinEnvironment(base: URL, current: URL) {
  return (
    current.origin === base.origin &&
    `${current.pathname}/`.startsWith(`${base.pathname.replace(/\/$/, "")}/`)
  );
}
export class ApprovalError extends Error {}
type Prior = {
  target: Preparation;
  grants: Record<string, string>;
  verified: boolean;
  observedVersion?: string;
};
function reverse(prior: Preparation, current: Preparation, observedVersion?: string) {
  const { prepare: a, ...before } = prior.live;
  const { prepare: b, ...now } = current.live;
  if (a.shared || b.shared) {
    if (!a.shared || !b.shared) return false;
    const { version, receipt, operation, after_version } = a.shared;
    const expectedVersion = observedVersion || after_version;
    if (
      b.shared.version[0] !== version[0] ||
      !b.shared.version[1].trim() ||
      b.shared.version[1] === version[1] ||
      (expectedVersion && b.shared.version[1] !== expectedVersion) ||
      !isDeepStrictEqual(b.shared.receipt, [receipt[0], operation])
    )
      return false;
  }
  return (
    prior.batch === b.restore &&
    prior.batch.slice(15) === current.batch.slice(15) &&
    prior.case === current.case &&
    prior.revision === current.revision &&
    prior.build === current.build &&
    prior.record === current.record &&
    a.designation === b.designation &&
    !a.restore &&
    a.cleanup === "restore" &&
    b.cleanup === "none" &&
    before.state[1] === b.after &&
    isDeepStrictEqual(now, { ...before, state: [before.state[0], a.after] })
  );
}
function validVersion(value: string) {
  return value.length >= 1 && value.length <= 80 && printable(value) && !isPrivate(value);
}
function unsafeShared(p: Preparation, shared: Shared) {
  const { prepare: c } = p.live;
  const {
    version: [, version],
    receipt: [, receipt],
    operation,
    after_version,
  } = shared;
  return (
    shared.protection !== "version-cas" ||
    !validVersion(version) ||
    (after_version !== undefined && (!validVersion(after_version) || after_version === version)) ||
    !/^[a-zA-Z0-9][\w.-]{0,79}$/.test(operation) ||
    isPrivate(operation) ||
    receipt === operation ||
    c.designation !== "user" ||
    !c.button.trim() ||
    c.cleanup !== (c.restore ? "none" : "restore") ||
    c.effects.some((e) => e !== "save" && e !== "edit")
  );
}
function validate(p: Preparation) {
  const { live, record, revision, snapshot_id, row } = p;
  const { prepare: c } = live;
  if (
    !/^b\.[a-f\d]{12}\.[a-zA-Z0-9][\w.-]{0,79}$/.test(p.batch) ||
    !snapshotId.test(snapshot_id) ||
    !row.startsWith(`${snapshot_id}:`) ||
    !/^s\d+:(?:f\d+)?e\d+$/.test(row)
  )
    throw new ApprovalError("Bind the change to this run and a fresh Snapshot row.");
  if (
    !p.build ||
    !record ||
    record !== c.record ||
    !revision ||
    /^(?:unknown|n\/a|unverified)$/i.test(revision) ||
    !c.effects.length ||
    new Set(c.effects).size !== c.effects.length
  )
    throw new ApprovalError("Match the record, build and revision before preparing a change.");
  if (live.state[1] === c.after) throw new ApprovalError("Record is already prepared.");
  if (c.shared && unsafeShared(p, c.shared))
    throw new ApprovalError("Verify the shared setting, version, operation and cleanup.");
}
type OwnedCheck = (runId: string, recordId: string) => boolean;
function policyAllows(cfg: Config, { live }: Preparation, effect: Effect, owned?: boolean) {
  const { prepare: c } = live;
  if (cfg.browser.shared || c.shared) return false;
  const { allow_writes: writes } = cfg.policy;
  if (!writes.length) return false;
  if (
    cfg.policy.environment === "live" &&
    (!cfg.start_check?.account ||
      !cfg.start_check.role ||
      (cfg.policy.scope && !cfg.start_check.context_markers?.scope))
  )
    return false;
  return effect === "delete"
    ? !!owned && writes.includes("cleanup_owned")
    : (effect === "save" || effect === "create" || effect === "edit") && writes.includes(effect);
}
function personal() {
  try {
    return readAllowlist("effects.allow");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return new Set<string>();
    throw new ApprovalError("Check the owner-only effects.allow file.");
  }
}
function fingerprint(values: unknown[]) {
  return hash("sha256", JSON.stringify(values));
}
export function authorizer(workspace: string, config: () => Config, owned?: OwnedCheck) {
  return ({ history, preparation }: { history: Prior[]; preparation?: Preparation | undefined }) => {
    if (!preparation) throw new ApprovalError("Require a complete, approved preparation.");
    return new Approvals(workspace, config, () => history, owned).authorize(preparation);
  };
}
// One instance per active client. Only trusted run code can supply a live answer.
export class Approvals {
  readonly #workspace: string;
  readonly #config: () => Config;
  readonly #history: () => Prior[];
  readonly #owned?: OwnedCheck;
  constructor(
    workspace: string,
    config: () => Config,
    history: () => Prior[] = () => [],
    owned?: OwnedCheck,
  ) {
    this.#workspace = realpathSync(workspace);
    this.#config = config;
    this.#history = history;
    this.#owned = owned;
  }
  #key(p: Preparation, effect: Effect, cfg: Config) {
    const { batch, build, revision, live, snapshot_id, frame, row } = p;
    return fingerprint([
      this.#workspace,
      batch.slice(15),
      p.case,
      build,
      revision,
      cfg.app.base_url,
      cfg.policy,
      cfg.start_check,
      cfg.browser.shared ? [snapshot_id, frame ?? "", row] : null,
      live,
      effect,
    ]);
  }
  #historyAllowsStanding(p: Preparation, cfg: Config) {
    const { prepare: c } = p.live;
    let found = false,
      routine = true;
    for (const { target, grants, verified, observedVersion } of this.#history()) {
      if (target.batch.slice(15) !== p.batch.slice(15)) continue;
      const { identity, prepare: before } = target.live;
      if (
        target.record !== p.record &&
        (identity[1] !== p.live.identity[1] || !isDeepStrictEqual(target.live.context, p.live.context))
      )
        continue;
      if (!verified) throw new ApprovalError("Uncertain preparation. Never replay.");
      if (found || !reverse(target, p, observedVersion))
        throw new ApprovalError("Cannot repeat or restore this change.");
      for (const effect of before.effects) {
        const key = this.#key(target, effect, cfg);
        if (grants[effect] === key) routine = false;
        else if (grants[effect] !== `policy ${key}`) throw new ApprovalError("Restore approval changed.");
      }
      found = true;
    }
    if (!found && c.restore) throw new ApprovalError("No verified change to restore.");
    return routine;
  }
  appliesTo(url: string) {
    return withinEnvironment(new URL(this.#config().app.base_url), new URL(url));
  }
  markers(p: Preparation, after: boolean, observedVersion?: string): Marker[] {
    const { identity, state, prepare: c } = p.live;
    const result: Marker[] = [identity, after ? [state[0], c.after] : state];
    if (c.shared) {
      const { version, receipt, operation, after_version } = c.shared;
      if (after) {
        const next = observedVersion || after_version;
        if (next) result.push([version[0], next]);
        result.push([receipt[0], operation]);
      } else {
        result.push(version, receipt);
      }
    }
    return result;
  }
  authorize(p: Preparation): Record<string, string> {
    const cfg = this.#config();
    validate(p);
    const environment = trustedEnvironment(this.#workspace, cfg);
    if (!environment || environment === "read_only")
      throw new ApprovalError("Require personal approval of the exact write environment.");
    const { account, role, context_markers } = cfg.start_check ?? {};
    if (
      (account && !isDeepStrictEqual(account, p.live.account)) ||
      (role && !isDeepStrictEqual(role, p.live.role)) ||
      (cfg.policy.role && cfg.policy.role !== p.live.role[1]) ||
      (cfg.policy.scope && p.live.context?.scope?.[1] !== cfg.policy.scope) ||
      Object.entries(context_markers ?? {}).some(
        ([key, value]) => !isDeepStrictEqual(p.live.context?.[key], value),
      )
    )
      throw new ApprovalError("Personal approval does not match this session.");
    const grants: Record<string, string> = {};
    const routine = this.#historyAllowsStanding(p, cfg);
    const { prepare: c } = p.live;
    const isOwned = this.#owned?.(p.batch.slice(15), p.record);
    for (const effect of c.effects) {
      const digest = this.#key(p, effect, cfg);
      if (routine && policyAllows(cfg, p, effect, isOwned)) grants[effect] = `policy ${digest}`;
      else if (personal().has(digest)) grants[effect] = digest;
      else throw new ApprovalError(`Personal approval required in effects.allow for ${effect} ${digest}`);
    }
    return grants;
  }
}
