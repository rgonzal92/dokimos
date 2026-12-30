import { lstatSync, readlinkSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, normalize, resolve } from "node:path";
import type { Decision } from "./_policy.ts";

const roots = new Set(
  "/ .. /home /etc /usr /boot /root /bin /lib /sbin /dev /var /sys /proc /opt /run /lib64".split(" "),
);

export function expand(path: string) {
  return path.replace(/^~(?=\/|$)|\$\{HOME\}|\$HOME\b/g, () => homedir());
}

export function protectedRoot(raw: string) {
  const path = normalize(expand(raw.replace(/\*$/, ""))).replace(/\/$/, "") || "/";
  return roots.has(path) || [homedir(), `${homedir()}/.claude`, `${homedir()}/.codex`].includes(path);
}

export class PathLimit extends Error {}
export const tooLong: Decision = ["ask", "This command is too long to check. Confirm it or split it."];

export function append(folder: string, path: string) {
  return isAbsolute(path) ? path : `${folder}/${path}`;
}

export class Paths {
  #remaining = 4_000_000;

  #spend(path: string) {
    this.#remaining -= path.length + 64;
    if (this.#remaining < 0) throw new PathLimit();
  }

  spellings(folder: string, raw: string) {
    const path = append(folder, expand(raw));
    const normalized = resolve(path);
    const resolved = this.follow(path);
    return [normalized, resolved, path === normalized ? "" : this.follow(normalized)].join("\n");
  }

  follow(path: string, rejectLinks = false) {
    this.#spend(path);
    let pending = path.split("/").reverse();
    let dir = "/";
    let links = 0;
    while (pending.length) {
      const part = pending.pop();
      if (!part || part === ".") continue;
      if (part === "..") {
        dir = dirname(dir);
        continue;
      }
      const next = resolve(dir, part);
      this.#spend(next);
      const link = this.#link(next);
      if (link === undefined) {
        const rest = this.#remainder(next, pending, rejectLinks);
        if (!rest.retry) return rest.path;
        dir = "/";
        pending = rest.path.split("/").reverse();
        continue;
      }
      if (!link) dir = next;
      else {
        if (++links > 40) throw new PathLimit();
        this.#spend(link);
        if (isAbsolute(link)) dir = "/";
        pending.push(...link.split("/").reverse());
      }
    }
    return links && rejectLinks ? "" : dir;
  }

  #remainder(next: string, pending: string[], rejectLinks: boolean) {
    if (rejectLinks) return { retry: false, path: "" };
    const path = resolve(next, pending.reverse().join("/"));
    this.#spend(path);
    return { path, retry: path !== next && !path.startsWith(`${next}/`) };
  }

  #link(path: string) {
    try {
      const info = lstatSync(path, { throwIfNoEntry: false });
      if (!info) return;
      return info.isSymbolicLink() ? readlinkSync(path) : "";
    } catch {
      return;
    }
  }
}

export function approval(path: string): Decision | undefined {
  if (/\.dokimos\/[./]*config\.toml\b/.test(path))
    return ["ask", "Verify the exact Dokimos settings and approvals."];
  if (/\.(?:allow|trust)\b/.test(path)) {
    const name =
      /\b(counted|jira|knowledge|effects|console|workspaces)\.(?:allow|trust)\b/.exec(path)?.[1] ??
      "personal";
    return ["ask", `Confirm the exact ${name} approval change.`];
  }
}
