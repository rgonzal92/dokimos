export const after = (text: string) => ["--after", /Use --after (v2-[0-9a-f]{24})/.exec(text)?.[1] ?? ""];
