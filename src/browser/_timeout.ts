export async function bounded<T>(
  work: Promise<T>,
  ms: number,
  timeout = () => new Error("timeout"),
): Promise<T> {
  let alarm: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([
      work,
      new Promise<never>((_, reject) => {
        alarm = setTimeout(() => reject(timeout()), ms);
      }),
    ]);
  } finally {
    clearTimeout(alarm);
  }
}
