import { setTimeout as wait } from "node:timers/promises";

export const clock = {
  now: () => performance.timeOrigin + performance.now(),
  sleep: (ms: number) => wait(ms),
  setTimeout,
  clearTimeout,
};
export const dispatchWindow = 250;

export function timeLeft(ms: number, time = clock) {
  const end = time.now() + ms;
  const realEnd = clock.now() + ms;
  return () => Math.min(end - time.now(), realEnd - clock.now());
}

export async function bounded<T>(
  work: Promise<T>,
  ms: number,
  timeout = () => new Error("timeout"),
  time = clock,
): Promise<T> {
  let alarm: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([
      work,
      new Promise<never>((_, reject) => {
        alarm = time.setTimeout(() => reject(timeout()), ms);
      }),
    ]);
  } finally {
    time.clearTimeout(alarm);
  }
}
