import { hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { isProductionUrl, type loadConfig } from "../core/config.ts";
import { isWorkspaceTrusted, readAllowlist } from "../core/files.ts";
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
    agency?: Marker;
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
export class ApprovalError extends Error {}
type Prior = {
  target: Preparation;
  grants: Record<string, string>;
  verified: boolean;
  observedVersion?: string;
};
function liveScope(live: Pick<Preparation["live"], "agency" | "context">) {
  return live.agency?.[1] ?? Object.values(live.context ?? {})[0]?.[1] ?? "";
}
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
function validate(p: Preparation, cfg: Config) {
  const { live, record, revision, snapshot_id, row } = p;
  const { prepare: c } = live;
  if (isProductionUrl(cfg.app.base_url)) throw new ApprovalError("Only staging changes are allowed.");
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
  verifyTarget(p);
}
function verifyTarget(p: Preparation) {
  const { live } = p;
  const { prepare: c } = live;
  const labels = [
    ...live.ready,
    ...live.identity,
    ...live.state,
    c.record,
    c.button,
    c.after,
    live.route,
    live.frame_origin,
    liveScope(live),
  ].join(" ");
  if (
    live.state[1] === c.after ||
    /\b(?:permis\w*|secur\w*|access(?:control|level)?|auth\w*|admin\w*|privilege\w*|mfa|2fa|sso|roles?|prod(?:uction)?|polic(?:y|ies)|grants?|login|sign-?in|protect\w*|firewall|encryption)\b/i.test(
      labels,
    )
  )
    throw new ApprovalError("Restricted or already prepared record.");
  if (
    c.shared ? unsafeShared(p, c.shared) : /shared|global|feature.?flag|\b(?:On|Off)\s+v\d+\b/i.test(labels)
  )
    throw new ApprovalError("Verify the shared setting, version, operation and cleanup.");
}
type OwnedCheck = (runId: string, recordId: string) => boolean;
function policyAllows(
  workspace: string,
  cfg: Config,
  { live }: Preparation,
  effect: Effect,
  owned?: boolean,
) {
  const { prepare: c } = live;
  if (cfg.browser.shared || c.shared) return false;
  const { allow_writes: writes, scope, role } = cfg.policy;
  if (!writes.length) return false;
  if (scope && scope !== liveScope(live)) return false;
  if (role && role !== live.role[1]) return false;
  const permitted =
    effect === "delete"
      ? !!owned && writes.includes("cleanup_owned")
      : (effect === "save" || effect === "create" || effect === "edit") && writes.includes(effect);
  return permitted && isWorkspaceTrusted(workspace);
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
        (identity[1] !== p.live.identity[1] || liveScope(target.live) !== liveScope(p.live))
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
    const base = new URL(this.#config().app.base_url);
    const current = new URL(url);
    return (
      current.origin === base.origin &&
      `${current.pathname}/`.startsWith(`${base.pathname.replace(/\/$/, "")}/`)
    );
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
    validate(p, cfg);
    const grants: Record<string, string> = {};
    const routine = this.#historyAllowsStanding(p, cfg);
    const { prepare: c } = p.live;
    const isOwned = this.#owned?.(p.batch.slice(15), p.record);
    for (const effect of c.effects) {
      const digest = this.#key(p, effect, cfg);
      if (routine && policyAllows(this.#workspace, cfg, p, effect, isOwned))
        grants[effect] = `policy ${digest}`;
      else if (personal().has(digest)) grants[effect] = digest;
      else throw new ApprovalError(`Personal approval required in effects.allow for ${effect} ${digest}`);
    }
    return grants;
  }
}
