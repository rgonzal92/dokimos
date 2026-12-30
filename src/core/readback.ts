import { allowed, type loadConfig, signInUrl } from "./config.ts";
import { evidenceText } from "./sanitize.ts";

type App = ReturnType<typeof loadConfig>["app"];
type FetchFn = typeof globalThis.fetch;

export type ReadbackOptions = {
  method?: "GET" | "HEAD";
  headers?: Record<string, string>;
  timeoutMs?: number;
  maxBytes?: number;
  fetch?: FetchFn;
};

export type ReadbackResult = {
  ok: boolean;
  status: number;
  url: string;
  body: string;
  truncated: boolean;
  error: string;
};

const MAX_READBACK_BYTES = 65_536;

async function readBoundedStream(response: Response, limit: number) {
  const reader = response.body?.getReader();
  if (!reader) return { bytes: Buffer.alloc(0), truncated: false };
  const chunks: Uint8Array[] = [];
  let total = 0;
  let truncated = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value?.byteLength) continue;
      if (total + value.byteLength > limit) {
        const room = Math.max(0, limit - total);
        if (room > 0) chunks.push(value.subarray(0, room));
        truncated = true;
        await reader.cancel().catch(() => {});
        break;
      }
      chunks.push(value);
      total += value.byteLength;
    }
  } finally {
    reader.releaseLock();
  }
  return { bytes: Buffer.concat(chunks), truncated };
}

function failReadback(url: string, error: string, status = 0): ReadbackResult {
  return { ok: false, status, url, body: "", truncated: false, error };
}

export async function readbackCheck(
  url: string,
  app: App,
  options: ReadbackOptions = {},
): Promise<ReadbackResult> {
  const method = options.method ?? "GET";
  if (method !== "GET" && method !== "HEAD") return failReadback(url, "Readback allows GET or HEAD only.");
  if (!allowed(app, url) || signInUrl(app, url))
    return failReadback(url, "Readback destination outside approved application hosts.");
  const limit = Math.min(Math.max(1, options.maxBytes ?? MAX_READBACK_BYTES), MAX_READBACK_BYTES);
  const timeout = Math.min(Math.max(100, options.timeoutMs ?? 5000), 15000);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const fn = options.fetch ?? globalThis.fetch;
    const response = await fn(url, {
      method,
      headers: options.headers,
      redirect: "error",
      signal: controller.signal,
    });
    const { bytes, truncated } =
      method === "HEAD"
        ? { bytes: Buffer.alloc(0), truncated: false }
        : await readBoundedStream(response, limit);
    const body = evidenceText(new TextDecoder("utf-8", { fatal: false }).decode(bytes));
    return {
      ok: response.ok && !truncated,
      status: response.status,
      url,
      body,
      truncated,
      error: truncated ? `Readback aborted after ${limit} decoded bytes.` : "",
    };
  } catch (err) {
    const aborted = err instanceof Error && err.name === "AbortError";
    return failReadback(url, aborted ? "Readback timed out." : "Readback request failed or redirected.");
  } finally {
    clearTimeout(timer);
  }
}
