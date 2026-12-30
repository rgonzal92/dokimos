import { hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { isProductionUrl, type loadConfig } from "../core/config.ts";
import { isWorkspaceTrusted, readAllowlist } from "../core/files.ts";
import { snapshotId } from "../core/operations.ts";
import { isPrivate } from "../core/sanitize.ts";

type Config = ReturnType<typeof loadConfig>;
type Effect = "save" | "create" | "edit" | "delete" | "command" | "send";
type Marker = [string, string];
type Shared = {
  protection: "staging-display-cas" | "version-cas";
  version: Marker;
  receipt: Marker;
  operation: string;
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
    agency: Marker;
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
type Prior = { target: Preparation; grants: Record<string, string>; verified: boolean };
function reverse(prior: Preparation, current: Preparation) {
  const { prepare: a, ...before } = prior.live;
  const { prepare: b, ...now } = current.live;
  if (a.shared || b.shared) {
    if (!a.shared || !b.shared) return false;
    const { version, receipt, operation } = a.shared;
    if (
      !isDeepStrictEqual(
        [b.shared.version, b.shared.receipt],
        [
          [version[0], `v${Number(version[1].slice(1)) + 1}`],
          [receipt[0], operation],
        ],
      )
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
function unsafeShared(p: Preparation, shared: Shared) {
  const { ready, identity, state, prepare: c } = p.live;
  const {
    version: [, version],
    receipt: [, receipt],
    operation,
  } = shared;
  const displayCas = shared.protection === "staging-display-cas";
  if (!displayCas && shared.protection !== "version-cas") return true;
  if (
    displayCas &&
    (c.button !== [identity[1], c.after, version, operation].join(" ") ||
      !["On", "Off"].every((value) => [state[1], c.after].includes(value)))
  )
    return true;
  return (
    !/^v(?:0|[1-9]\d{0,4})$/.test(version) ||
    Number(version.slice(1)) > (c.restore ? 99998 : 99997) ||
    !/^[a-zA-Z0-9][\w.-]{0,79}$/.test(operation) ||
    isPrivate(operation) ||
    receipt === operation ||
    !/\bstaging\b/i.test(ready[1]) ||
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
    live.agency[1],
  ].join(" ");
  if (
    live.state[1] === c.after ||
    /permis|secur|access|auth|admin|privilege|mfa|2fa|sso|role|prod(?:uction)?\b|polic(?:y|ies)|grant|login|protect|firewall|encryption/i.test(
      labels,
    )
  )
    throw new ApprovalError("Restricted or already prepared record.");
  if (
    c.shared ? unsafeShared(p, c.shared) : /shared|global|feature.?flag|\b(?:On|Off)\s+v\d+\b/i.test(labels)
  )
    throw new ApprovalError("Verify the shared setting, version, operation and cleanup.");
}
function standing(cfg: Config, { live }: Preparation, effect: Effect) {
  const s = cfg.standing_approval;
  const { prepare: c } = live;
  return (
    !!s &&
    !cfg.browser.shared &&
    !c.shared &&
    s.agency === live.agency[1] &&
    (!s.role || s.role === live.role[1]) &&
    s.allow.some((e) => e === effect)
  );
}
type OwnedCheck = (runId: string, recordId: string) => boolean;
type GrantKind = "standing" | "policy" | "goal";
function grantToken(kind: GrantKind, digest: string) {
  return `${kind} ${digest}`;
}
function policyAllows(
  workspace: string,
  cfg: Config,
  { live }: Preparation,
  effect: Effect,
  owned?: boolean,
) {
  const { prepare: c } = live;
  if (cfg.browser.shared || c.shared) return false;
  const s = cfg.standing_approval;
  if (s && (s.agency !== live.agency[1] || (s.role && s.role !== live.role[1]))) return false;
  const writes = cfg.policy.allow_writes;
  if (!writes.length) return false;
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
  readonly #goals = new Set<string>();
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
  key(p: Preparation, effect: Effect) {
    const cfg = this.#config();
    validate(p, cfg);
    return this.#key(p, effect, cfg);
  }
  approveGoal(p: Preparation, effect: Effect) {
    const { prepare: c } = p.live;
    if (c.shared || c.restore || c.designation !== "user" || !c.effects.includes(effect))
      throw new ApprovalError("A separate personal approval is required.");
    this.#goals.add(this.key(p, effect));
  }
  requireGoal(p: Preparation, effect: Effect) {
    const digest = this.key(p, effect);
    if (!this.#goals.has(digest)) throw new ApprovalError("Personal approval required for this goal.");
    return grantToken("goal", digest);
  }
  #historyAllowsStanding(p: Preparation, cfg: Config) {
    const { prepare: c } = p.live;
    let found = false,
      routine = true;
    for (const { target, grants, verified } of this.#history()) {
      if (target.batch.slice(15) !== p.batch.slice(15)) continue;
      const { identity, agency, prepare: before } = target.live;
      if (
        target.record !== p.record &&
        (identity[1] !== p.live.identity[1] || agency[1] !== p.live.agency[1])
      )
        continue;
      if (!verified) throw new ApprovalError("Uncertain preparation. Never replay.");
      if (found || !reverse(target, p)) throw new ApprovalError("Cannot repeat or restore this change.");
      for (const effect of before.effects) {
        const key = this.#key(target, effect, cfg);
        if (grants[effect] === key) routine = false;
        else if (
          grants[effect] !== grantToken("standing", key) &&
          grants[effect] !== grantToken("policy", key)
        )
          throw new ApprovalError("Restore approval changed.");
      }
      found = true;
    }
    if (!found && c.restore) throw new ApprovalError("No verified change to restore.");
    return routine;
  }
  end() {
    this.#goals.clear();
  }
  appliesTo(url: string) {
    const base = new URL(this.#config().app.base_url);
    const current = new URL(url);
    return (
      current.origin === base.origin &&
      `${current.pathname}/`.startsWith(`${base.pathname.replace(/\/$/, "")}/`)
    );
  }
  markers(p: Preparation, after: boolean): Marker[] {
    const { identity, state, prepare: c } = p.live;
    const result: Marker[] = [identity, after ? [state[0], c.after] : state];
    if (c.shared) {
      const { version, receipt, operation } = c.shared;
      if (after) result.push([version[0], `v${Number(version[1].slice(1)) + 1}`], [receipt[0], operation]);
      else {
        result.push(version, receipt);
        if (c.shared.protection === "staging-display-cas") result.push(["button", c.button]);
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
      if (routine && standing(cfg, p, effect)) grants[effect] = grantToken("standing", digest);
      else if (routine && policyAllows(this.#workspace, cfg, p, effect, isOwned))
        grants[effect] = grantToken("policy", digest);
      else if (personal().has(digest)) grants[effect] = digest;
      else throw new ApprovalError(`Personal approval required in effects.allow for ${effect} ${digest}`);
    }
    return grants;
  }
}
