import { realpathSync } from "node:fs";
import { evidenceText } from "../../core/sanitize.ts";
import type { Act, Command, Outcome, Reset, Snapshot } from "../types.ts";
import { type Notice, session } from "./_chrome.ts";
import { Client, shared } from "./_client.ts";
import { LOGIN_LIMIT, Login } from "./_login.ts";
import { type Config, config, hold, message, OPERATION, type Profile, SETUP } from "./_profile.ts";
import { Activity, fail, ok, Tabs } from "./_tabs.ts";

export { browsers } from "./_diagnostics.ts";
export { profileId } from "./_profile.ts";

type Options = {
  timeoutMs?: number;
  signal?: AbortSignal;
  live?: boolean;
  verify?: boolean;
  notice?: Notice;
};
async function status(
  cfg: Config,
  workspace: string,
  profile: Profile,
  login: Login | undefined,
  options: Options,
) {
  if (login) {
    const result = await session(cfg, workspace, profile, login, options.notice ?? (() => {}));
    if (options.verify === false) return result;
  }
  if (login || options.live) return session(cfg, workspace, profile, login);
  return profile.stale
    ? "UNCHECKED. A closed browser left a stale lock. Chrome replaces it on the next start."
    : "UNCHECKED";
}
export async function control(
  action: "status" | "login" | "release",
  workspace = process.cwd(),
  options: Options = {},
) {
  const budget =
    action === "login"
      ? new Login(options.timeoutMs ?? LOGIN_LIMIT - process.uptime() * 1000 - 20000, options.signal)
      : undefined;
  try {
    budget?.remaining();
    workspace = realpathSync(workspace);
    if (action === "release") return shared(workspace, action);
    const cfg = config(workspace);
    const login = action === "login";
    if (cfg.browser.shared && (login || options.live))
      return await shared(workspace, action, cfg, options.notice, budget);
    const profile = hold(cfg, workspace, login);
    try {
      const text = await status(cfg, workspace, profile, budget, options);
      budget?.remaining();
      return { text, ok: text === "VALID" || (login && text === "UNCHECKED") };
    } finally {
      profile.close();
    }
  } catch (error) {
    return { text: message(budget?.signal.reason ?? error), ok: false };
  } finally {
    budget?.close();
  }
}

function describe(cfg: Config) {
  if (cfg.browser.shared) return `mode=shared approval=none${cfg.start_check ? " start_check=on" : ""}`;
  const text = cfg.standing_approval ? JSON.stringify(cfg.standing_approval) : "none";
  const approval = text.length <= 180 && evidenceText(text) === text ? text : "withheld";
  const start = cfg.start_check ? " start_check=on" : "";
  return `mode=default approval=${approval} headless=${cfg.browser.headless}${start}`;
}

const WINDOW_LOST =
  "Window closed or crashed. Inspect what reached the site. Never replay an action. Call browser_reset.";
const RESET = "Reset failed. Get approval before retrying browser_reset.";
export class Browser {
  readonly #workspace: string;
  readonly #activity = new Activity();
  #cfg?: Config;
  #temporary = false;
  #blocked = "";
  #expired = false;
  #tabs?: Tabs;
  #client?: Client;
  #active?: Promise<Outcome>;
  #closed = false;
  constructor(workspace = process.cwd()) {
    this.#workspace = realpathSync(workspace);
  }
  info() {
    let cfg: Config | undefined;
    try {
      cfg = config(this.#workspace);
    } catch {}
    let info = cfg ? describe(cfg) : "mode=unknown approval=unknown";
    if (this.#tabs) {
      const owned = cfg && this.#tabs.profile?.matches(cfg);
      if (JSON.stringify(cfg) !== JSON.stringify(this.#cfg) || (!this.#temporary && !owned))
        info += " settings=changed";
      if (owned) info += " profile=owned";
      const page = this.#tabs.blank ? `blank${owned ? ` ${this.#tabs.first}` : ""}` : "open";
      return `${info}\npage=${page}`;
    }
    return `${info}\npage=${cfg && !cfg.browser.shared ? "none" : "unknown"}`;
  }
  async #retire() {
    const tabs = this.#tabs;
    this.#tabs = undefined;
    await tabs?.close();
  }
  async close() {
    this.#closed = true;
    this.#client?.close();
    await this.#active;
    this.#client?.close();
    this.#client = undefined;
    await this.#retire();
  }
  async #open(cfg: Config) {
    this.#blocked = RESET;
    this.#cfg = cfg;
    this.#tabs = await Tabs.open(
      this.#workspace,
      cfg,
      this.#activity,
      this.#temporary,
      undefined,
      () => !this.#closed,
    );
    this.#blocked = "";
    return this.#tabs;
  }
  async #reset(cfg: Config, cmd: Reset) {
    this.#client?.close();
    this.#client = undefined;
    this.#expired = false;
    this.#temporary = !cmd.reload_auth;
    this.#blocked = RESET;
    const first = "Closed any prior session on this connection.";
    let head = first,
      mode = "Saved profile opened";
    if (
      this.#tabs &&
      !this.#temporary &&
      this.#tabs.canSwap(cfg) &&
      JSON.stringify(cfg) === JSON.stringify(this.#cfg)
    ) {
      await this.#tabs.swap(cfg);
      head = "Replaced managed tabs.";
    } else {
      await this.#retire();
      this.#cfg = cfg;
      if (this.#temporary) {
        mode = "Temporary browser without saved sign-in opens on first use";
        if (cfg.browser.shared) head = "Detached from shared mode.";
      }
      if (!this.#temporary) await this.#open(cfg);
    }
    this.#blocked = "";
    return ok(
      `${head} ${mode}. Verify sign-in and Agency selection before protected actions.${this.#tabs ? ` ${this.#tabs.first}` : ""}${this.#activity.take(true)}`,
    );
  }
  async #refuse(cmd: Act | Snapshot) {
    if ("steps" in cmd && this.#expired)
      return (await import("../validation.ts")).refusal(this.#blocked, true);
    return fail(this.#blocked);
  }
  async #local(cfg: Config, cmd: Act | Snapshot) {
    if (!this.#tabs && "steps" in cmd && cmd.steps[0]?.op === "field_state") {
      const { refusal } = await import("../validation.ts");
      return refusal("Field state needs a current snapshot.");
    }
    const tabs = this.#tabs ?? (await this.#open(cfg));
    let outcome: Outcome | undefined;
    try {
      if (!tabs.gone) outcome = await tabs.execute(cmd);
    } finally {
      if (tabs.live.expired) {
        this.#expired = true;
        const reason = this.#temporary
          ? "Temporary session expired. Verify sign-in."
          : "Saved sign-in expired. Check auth status --live.";
        this.#blocked =
          outcome?.result?.error ||
          outcome?.error ||
          (tabs.gone ? `${reason} ${WINDOW_LOST}` : "Check sign-in, then call browser_reset.");
      }
      if (tabs.blocked) this.#blocked = tabs.blocked;
      else if (tabs.gone) {
        this.#blocked ||= WINDOW_LOST;
        await this.#retire().catch(() => {});
      } else if (tabs.live.expired) await this.#retire();
    }
    return outcome ?? this.#refuse(cmd);
  }
  async #route(cmd: Command) {
    const cfg = config(this.#workspace);
    const reset = "reload_auth" in cmd;
    const blocked = reset && (await this.#tabs?.availability());
    if (blocked) return fail(blocked);
    if (
      !reset &&
      this.#tabs &&
      (JSON.stringify(cfg) !== JSON.stringify(this.#cfg) ||
        (!this.#temporary && !this.#tabs.profile?.matches(cfg)))
    ) {
      this.#blocked = "Settings or profile changed. Verify the configuration and call browser_reset.";
      return fail(this.#blocked);
    }
    if (!reset && this.#cfg && cfg.browser.shared !== this.#cfg.browser.shared) return fail(RESET);
    if (cfg.browser.shared && (reset ? cmd.reload_auth : !this.#temporary)) {
      if (reset) {
        this.#blocked = RESET;
        this.#temporary = false;
        this.#expired = false;
        await this.#retire();
        if (this.#client?.lost || JSON.stringify(this.#cfg) !== JSON.stringify(cfg)) {
          this.#client?.close();
          this.#client = undefined;
        }
      }
      this.#cfg = cfg;
      this.#client ??= new Client(this.#workspace, cfg);
      const result = await this.#client.call(cmd);
      if (!result.error) this.#blocked = "";
      return result;
    }
    if (reset) return this.#reset(cfg, cmd);
    return this.#local(cfg, cmd);
  }
  async #run(cmd: Command): Promise<Outcome> {
    try {
      if (!("reload_auth" in cmd) && this.#blocked) return await this.#refuse(cmd);
      if ("steps" in cmd) {
        const { refusal, validateAct } = await import("../validation.ts");
        const reason = validateAct(cmd);
        if (typeof reason === "string") return refusal(reason);
      }
      return await this.#route(cmd);
    } catch (e) {
      if ("reload_auth" in cmd) {
        this.#blocked = RESET;
        await this.#retire().catch(() => {});
      }
      return fail(message(e, SETUP));
    }
  }
  async execute(cmd: Command): Promise<Outcome> {
    if (this.#closed) return fail("Connection closed.");
    if (this.#active) return fail(OPERATION);
    this.#active = this.#run(cmd);
    try {
      return await this.#active;
    } finally {
      this.#active = undefined;
    }
  }
}
