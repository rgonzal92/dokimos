import { allowed, type loadConfig, signInUrl } from "./config.ts";
import { evidenceText } from "./sanitize.ts";

type App = ReturnType<typeof loadConfig>["app"];
export type ReadbackOptions = {
  method?: "GET" | "HEAD";
  headers?: Record<string, string>;
  timeoutMs?: number;
  maxBytes?: number;
  expectedContext?: string;
  fetch?: typeof globalThis.fetch;
};
export type ReadbackResult = {
  ok: boolean;
  status: number;
  url: string;
  body: string;
  truncated: boolean;
  error: string;
};

const MAX_BYTES = 65_536;

async function readBoundedStream(response: Response, limit: number) {
  const reader = response.body?.getReader();
  if (!reader) return { bytes: Buffer.alloc(0), truncated: false };
  const chunks: Uint8Array[] = [];
  let total = 0,
    truncated = false;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value?.byteLength) continue;
      if (total + value.byteLength > limit) {
        if (limit > total) chunks.push(value.subarray(0, limit - total));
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

function finish(
  req: { url: string; method: "GET" | "HEAD"; limit: number; expected?: string },
  response: Response,
  bytes: Buffer,
  truncated: boolean,
): ReadbackResult {
  const body = evidenceText(new TextDecoder("utf-8", { fatal: false }).decode(bytes));
  const marker = req.expected?.trim();
  const contextOk = !marker || (req.method !== "HEAD" && body.includes(marker));
  const error = truncated
    ? `Readback aborted after ${req.limit} decoded bytes.`
    : contextOk
      ? ""
      : "Readback response missing expected account or scope context.";
  return {
    ok: response.ok && !truncated && contextOk,
    status: response.status,
    url: req.url,
    body,
    truncated,
    error,
  };
}

const fail = (url: string, error: string): ReadbackResult => ({
  ok: false,
  status: 0,
  url,
  body: "",
  truncated: false,
  error,
});

export async function readbackCheck(
  url: string,
  app: App,
  options: ReadbackOptions = {},
): Promise<ReadbackResult> {
  const method = options.method ?? "GET";
  if (method !== "GET" && method !== "HEAD") return fail(url, "Readback allows GET or HEAD only.");
  if (!allowed(app, url) || signInUrl(app, url))
    return fail(url, "Readback destination outside approved application hosts.");
  const limit = Math.min(Math.max(1, options.maxBytes ?? MAX_BYTES), MAX_BYTES);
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
    return finish({ url, method, limit, expected: options.expectedContext }, response, bytes, truncated);
  } catch (err) {
    return fail(
      url,
      err instanceof Error && err.name === "AbortError"
        ? "Readback timed out."
        : "Readback request failed or redirected.",
    );
  } finally {
    clearTimeout(timer);
  }
}
