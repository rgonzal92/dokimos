import { spawn } from "node:child_process";
import { timingSafeEqual } from "node:crypto";
import { closeSync } from "node:fs";
import { Socket } from "node:net";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import type { Outcome } from "../types.ts";
import { changed, deadline, type Notice, personal } from "./_chrome.ts";
import { Login } from "./_login.ts";
import { listen, peer, pin, proc, requireNative } from "./_native.ts";
import {
  BLOCKED,
  type Config,
  config,
  exists,
  HostError,
  LOGIN,
  LOST,
  MISMATCH,
  message,
  OPERATION,
  type Profile,
  STARTING,
  STOP,
  UNRESOLVED,
} from "./_profile.ts";
import { current, type Entry, Registry } from "./_registry.ts";
import { Activity, fail, ok, TabGuard, Tabs } from "./_tabs.ts";
import { type Hello, hello, type Request, request, startup, Wire } from "./_wire.ts";

const workspace = process.cwd();
const inconclusive = "INCONCLUSIVE. Check sign-in and open tabs before continuing.";
async function signIn(tabs: Tabs, cfg: Config, budget: Login, notice: Notice) {
  budget.remaining();
  const tab = await budget.wait(tabs.context.newPage());
  notice("Sign in personally in the new tab, then close that tab. Leave Chrome open.");
  await personal(tab, cfg, budget);
  if (tabs.context.pages().length > 1) notice("Close extra tabs. Leave only the original page open.");
  while (!tabs.gone && tabs.context.pages().length > 1) await changed(tabs.context, budget);
  if (tabs.gone || tabs.context.pages().length !== 1) throw new HostError(STOP);
}
async function verify(tabs: Tabs, cfg: Config, budget: Login | undefined, notice: Notice) {
  const { verifyPage } = await import("../passive/index.ts");
  if (tabs.context.pages().length !== 1 || tabs.gone) throw new HostError(STOP);
  return tabs.live.withManagedTab(async () => {
    if (budget) await signIn(tabs, cfg, budget, notice);
    budget?.remaining();
    const guard = new TabGuard(tabs.context);
    try {
      const opening = tabs.context.newPage();
      const tab = await (budget ? budget.wait(opening) : opening);
      try {
        guard.check(tab, [tabs.page, tab], LOGIN);
        budget?.remaining();
        const check = verifyPage(tab, cfg);
        const result = await (budget ? budget.wait(check) : check);
        guard.check(tab, [tabs.page, tab], LOGIN);
        return result;
      } finally {
        await deadline(tab.close(), 5000, inconclusive);
        guard.check(tab, [tabs.page], LOGIN);
      }
    } finally {
      guard.close();
    }
  });
}

class Owner {
  readonly #reg: Registry;
  readonly #record: Entry;
  readonly #starter: number;
  readonly #activity = new Activity();
  readonly #connections = new Set<Wire>();
  readonly #stop = Promise.withResolvers<void>();
  #stopping = false;
  #challenge: string;
  #tabs?: Tabs;
  #pinned?: Awaited<ReturnType<typeof pin>>;
  #exitUnverified = false;
  #attached?: Wire;
  #releasing?: Wire;
  #operation?: Promise<Outcome>;
  #caller?: Wire;
  #authStop = "";
  #reset = false;
  #verifiedAfterPageExpiry = false;
  constructor(reg: Registry, init: Hello, starter: number) {
    if (!init.identity) throw new HostError(BLOCKED);
    this.#reg = reg;
    this.#starter = starter;
    this.#challenge = init.challenge;
    this.#record = { identity: init.identity, owner: proc(process.pid), chrome: null };
  }
  #stopWork = () => {
    this.#stopping = true;
    this.#stop.resolve();
  };
  #authorize(pid: number, hi: Hello) {
    if (hi.project !== workspace) throw new HostError(BLOCKED);
    if (hi.identity && JSON.stringify(hi.identity) !== JSON.stringify(this.#record.identity))
      throw new HostError(MISMATCH);
    if (this.#challenge) {
      if (
        !hi.identity ||
        pid !== this.#starter ||
        !/^\w{64}$/.test(hi.challenge) ||
        !timingSafeEqual(Buffer.from(hi.challenge), Buffer.from(this.#challenge))
      )
        throw new HostError(STARTING);
      this.#challenge = "";
      return true;
    }
    if (hi.challenge) throw new HostError(BLOCKED);
    return false;
  }
  #active = () => !this.#caller?.abandoned && !this.#stopping;
  async #open(cfg: Config, notice: Notice, budget?: Login) {
    return Tabs.open(workspace, cfg, this.#activity, false, {
      login: budget ? notice : undefined,
      budget,
      active: this.#active,
      launching: () => {
        this.#exitUnverified = true;
      },
      verifyExit: this.#verifyExit,
      pin: async (context, path) => {
        this.#pinned = await pin(context, path);
        this.#record.chrome = this.#pinned.chrome;
        this.#reg.publish(this.#record);
        context.once("close", this.#stopWork);
      },
    });
  }
  async #auth(tabs: Tabs, cfg: Config, notice: Notice, budget?: Login) {
    this.#authStop = inconclusive;
    this.#verifiedAfterPageExpiry = false;
    tabs.boundary();
    try {
      notice("Shared Browser. The current page stays open.");
      const status = await verify(tabs, cfg, budget, notice);
      budget?.remaining();
      if (!this.#active()) throw new HostError(LOGIN);
      this.#authStop = status === "VALID" ? "" : LOGIN;
      this.#verifiedAfterPageExpiry = status === "VALID" && tabs.live.expired;
      this.#reset ||= status === "EXPIRED" || !!budget || this.#verifiedAfterPageExpiry;
      return ok(status);
    } catch {
      return fail(message(budget?.signal.reason, inconclusive));
    } finally {
      tabs.boundary();
    }
  }
  async #tool(tabs: Tabs, cfg: Config, req: Request): Promise<Outcome> {
    if (this.#authStop) return fail(this.#authStop);
    if (tabs.live.expired && !this.#verifiedAfterPageExpiry) return fail(LOGIN);
    if (req.action === "reset") {
      this.#reset = true;
      await tabs.swap(cfg);
      this.#reset = this.#verifiedAfterPageExpiry = false;
      return ok(
        `Shared Browser. Replaced managed tabs. Verify sign-in and configured context. ${tabs.first}`,
      );
    }
    if (this.#reset || tabs.gone || tabs.live.stopped || !("command" in req)) return fail(STOP);
    return tabs.execute(req.command);
  }
  #settings() {
    const cfg = config(workspace);
    if (JSON.stringify(this.#record.identity) !== JSON.stringify(current(cfg, workspace)))
      throw new HostError(MISMATCH);
    requireNative(cfg);
    return cfg;
  }
  async #ready(tabs: Tabs, cfg: Config) {
    if (!tabs.profile?.matches(cfg)) throw new HostError(BLOCKED);
    const blocked = await tabs.availability();
    if (blocked) throw new HostError(blocked);
    if (!this.#active()) throw new HostError(LOST);
  }
  async #perform(client: Wire, req: Request) {
    const budget = req.action === "login" ? new Login(req.remaining) : undefined;
    if (budget) client.socket.once("close", budget.cancel);
    const notice = (text: string) => {
      void client.send({ text, notice: true }).catch(() => client.close());
    };
    try {
      const cfg = this.#settings();
      if (client.abandoned) throw new HostError(LOST);
      this.#tabs ??= await this.#open(cfg, notice, budget);
      const tabs = this.#tabs;
      await this.#ready(tabs, cfg);
      if (req.action === "status" || budget) return await this.#auth(tabs, cfg, notice, budget);
      if (!this.#attached) {
        this.#attached = client;
        tabs.boundary();
      }
      const result = await this.#tool(tabs, cfg, req);
      if (!result.error && !client.abandoned) this.#activity.report(result);
      return result;
    } catch (error) {
      this.#reset = true;
      return fail(message(error, STOP));
    } finally {
      budget?.close();
    }
  }
  async #dispatch(client: Wire, req: Request) {
    const tool = ["act", "snapshot", "reset"].includes(req.action);
    if (this.#stopping || this.#operation) throw new HostError(OPERATION);
    if (tool && this.#attached && this.#attached !== client)
      throw new HostError("BUSY. ATTACHED. Another connection controls this Shared Browser.");
    if (req.action === "release") {
      this.#releasing = client;
      this.#stopWork();
      return false;
    }
    this.#caller = client;
    this.#operation = this.#perform(client, req);
    try {
      const result = await this.#operation;
      const detach = client !== this.#attached || this.#tabs?.live.expired;
      await client.send({ ...result, detach });
      return !detach;
    } catch {
      this.#reset = true;
      return false;
    } finally {
      client.active = false;
      this.#operation = undefined;
      this.#caller = undefined;
      if (!this.#tabs) this.#stopWork();
    }
  }
  async #handle(client: Wire) {
    this.#connections.add(client);
    let first = false;
    try {
      const pid = peer(client.socket);
      const hi = await client.read(hello, startup);
      first = this.#authorize(pid, hi);
      await client.send({ text: "ready" });
      let next = await client.read(request, startup);
      while (!this.#stopping) {
        if ((next.action === "release") !== !hi.identity) throw new HostError(BLOCKED);
        if (!this.#tabs && !first) throw new HostError(STARTING);
        client.begin();
        if (!(await this.#dispatch(client, next))) break;
        next = await client.read(request);
      }
    } catch (e) {
      await client.send({ error: message(e, BLOCKED), detach: true }).catch(() => {});
    } finally {
      this.#connections.delete(client);
      if (first && !this.#tabs && !this.#operation) this.#stopWork();
      if (this.#attached === client) {
        this.#attached = undefined;
        this.#tabs?.boundary();
      }
      if (client !== this.#releasing) client.close();
    }
  }
  #verifyExit = async (profile: Profile, cfg: Config) => {
    if (!this.#pinned) throw new HostError(UNRESOLVED);
    const end = performance.now() + 15000;
    while (!this.#pinned.exited() && performance.now() < end) await sleep(25);
    if (!this.#pinned.exited() || !profile.matches(cfg) || exists(`${profile.path}/SingletonLock`))
      throw new HostError(UNRESOLVED);
    this.#pinned.close();
    this.#exitUnverified = false;
  };
  async #shutdown() {
    if (this.#operation) await this.#operation;
    for (const client of this.#connections) if (client !== this.#releasing) client.close();
    await this.#tabs?.close(this.#verifyExit);
    if (this.#exitUnverified) throw new HostError(UNRESOLVED);
    this.#reg.forget();
  }
  async run(portal: Wire) {
    for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"]) process.on(signal, this.#stopWork);
    this.#reg.publish(this.#record);
    const stop = await listen(this.#reg, (socket) => {
      void this.#handle(new Wire(socket));
    });
    const timeout = setTimeout(() => {
      if (this.#challenge) this.#stopWork();
    }, startup);
    const check = setInterval(() => {
      if (this.#pinned?.exited()) this.#stopWork();
    }, 250);
    let result = fail(UNRESOLVED);
    try {
      await portal.send({ text: "listening" });
      portal.close();
      await this.#stop.promise;
      await this.#shutdown();
      stop();
      result = ok("Shared Browser closed.");
    } finally {
      clearTimeout(timeout);
      clearInterval(check);
      await this.#releasing?.send(result).catch(() => {});
      this.#releasing?.close();
    }
  }
}
async function serve() {
  process.umask(0o077);
  const portal = new Wire(new Socket({ fd: 4 }));
  const reg = new Registry(workspace);
  const init = await portal.read(hello, startup);
  if (init.project !== workspace || !init.identity || !/^[0-9a-f]{64}$/.test(init.challenge))
    throw new HostError(BLOCKED);
  const cfg = config(workspace);
  requireNative(cfg);
  if (JSON.stringify(init.identity) !== JSON.stringify(current(cfg, workspace)))
    throw new HostError(MISMATCH);
  reg.authorize(3);
  const owner = new Owner(reg, init, peer(portal.socket));
  try {
    await owner.run(portal);
  } finally {
    portal.close();
    closeSync(3);
  }
}
if (import.meta.main) {
  if (process.argv[2] === "bootstrap") {
    const child = spawn(process.execPath, [fileURLToPath(import.meta.url), "serve"], {
      detached: true,
      stdio: ["ignore", "ignore", "ignore", 3, 4],
    });
    child.unref();
  } else if (process.argv[2] === "serve") {
    try {
      await serve();
    } catch {
      process.exit(1);
    }
  }
}
