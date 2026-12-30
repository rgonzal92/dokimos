import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { existsSync, linkSync, mkdirSync, readFileSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, test } from "vitest";
import { pdfCheck } from "../src/surface/pdf-check.ts";

const path = join(homedir(), "private input.pdf");
const sample = Buffer.from("%PDF-1.7\nsynthetic\n%%EOF");
const source = pathToFileURL(join(process.cwd(), "src/surface/pdf-check.ts")).href;
let seq = 0;

function writeSample(target = path) {
  writeFileSync(target, sample);
  return target;
}
function ruleAnswers(target: string, page = 1, limit = "", expected = "PLAN-4") {
  return [target, limit, String(page), "yes", "Code:", expected];
}

async function runPty(
  driverBody: string,
  answerQueue: string[][],
  { timeout = 6000, checkOutput }: { timeout?: number; checkOutput?: (out: string) => void } = {},
) {
  const id = ++seq;
  const driver = join(homedir(), `driver-${id}.mjs`);
  const resultFile = join(homedir(), `result-${id}.json`);
  writeFileSync(
    driver,
    `import { writeFileSync } from "node:fs";
import { pdfCheck } from "${source}";
const resultFile = ${JSON.stringify(resultFile)};
async function ask(deps) {
  process.stdin.resume();
  try { return await pdfCheck([], deps); } catch (e) { return e.message; }
}
${driverBody}
`,
  );
  const child = spawn("/usr/bin/script", ["-qec", `"${process.execPath}" "${driver}"`, "/dev/null"], {
    env: { PATH: "/usr/bin", SHELL: "/bin/sh", HOME: homedir() },
    cwd: homedir(),
    timeout,
  });
  let output = "";
  let sent = 0;
  for (const stream of [child.stdout, child.stderr]) {
    stream.on("data", (chunk) => {
      output += chunk;
      const matches = output.match(/\(input hidden\)/g)?.length ?? 0;
      while (sent < matches && sent < answerQueue.length) {
        child.stdin.write(`${answerQueue[sent]?.join("\n")}\n`);
        sent++;
      }
    });
  }
  await once(child, "close");
  checkOutput?.(output);
  return existsSync(resultFile) ? JSON.parse(readFileSync(resultFile, "utf8")) : output;
}

test("pdf-check refuses arguments or redirected streams", async () => {
  await expect(pdfCheck([path])).rejects.toThrow(/^BLOCKED$/);
  await expect(pdfCheck([])).rejects.toThrow(/^BLOCKED$/);
});

test.skipIf(!existsSync("/usr/bin/script"))(
  "the private terminal hides every answer and restores echo after success, interruption and refusal",
  async () => {
    writeSample();
    const cases: [string[], string][] = [
      [[path, "30", "2", "yes", "Code:", "PRIVATE"], "pages=25 MATCH"],
      [[path, "", "2", "yes", "Code:", "PRIVATE"], "pages=25 BLOCKED over-limit"],
      [[path, "30", "2", "no"], "pages=25"],
      [[path, "30", "2", "yes", "Code: ", "PRIVATE"], "BLOCKED"],
      [[path, "\x03"], "BLOCKED"],
    ];
    for (const [answers, expected] of cases) {
      const output = await runPty(
        `const run = async (_, page) => Buffer.from(page === null ? "Pages: 25\\nEncrypted: no" : "Code: PRIVATE");
console.log(await ask({ run }));
console.log(process.stdin.isRaw ? "RAW" : "RESTORED");`,
        [answers],
        {
          checkOutput: (out) => {
            expect(out).not.toContain(path);
            expect(out).not.toMatch(/PRIVATE|Code:|RAW/);
            expect(out).toContain("RESTORED");
          },
        },
      );
      expect(output).toContain(expected);
    }
  },
  20000,
);

test.skipIf(!existsSync("/usr/bin/script"))(
  "ambiguous output and encrypted or malformed metadata are blocked through pdfCheck",
  async () => {
    writeSample();
    const ambiguous = [
      "Code: PLAN-40",
      "Code: PLAN-4   Other: yes",
      "Code: PLAN-4 ",
      "Code: PLAN-4\n0",
      "Code: PLAN-4\nmore words",
      "Code: PLAN-4\n\nCode: PLAN-4",
      "Code: PLAN-\n4",
      "Code: plan-4",
      "Other Code: PLAN-4",
      "Code: PLAN-4\ufffd",
      "",
    ];
    const malformed = [
      "Pages: 2\nEncrypted: yes (no password)",
      "Pages: 1\nPages: 2\nEncrypted: no",
      "Pages: 1\nEncrypted: no\nEncrypted: yes",
      "Pages: 0\nEncrypted: no",
      "Pages: 2",
    ];
    const answers = [
      ...ambiguous.map(() => ruleAnswers(path)),
      ...malformed.map(() => ruleAnswers(path)),
      ruleAnswers(path),
    ];
    const results = (await runPty(
      `const ambiguous = ${JSON.stringify(ambiguous)};
const malformed = ${JSON.stringify(malformed)};
const info = Buffer.from("Title: private\\nPages: 1\\nEncrypted: no\\n");
const out = [];
for (const text of ambiguous)
  out.push(await ask({ run: async (_, p) => (p === null ? info : Buffer.from(text)) }));
for (const text of malformed)
  out.push(await ask({ run: async () => Buffer.from(text) }));
out.push(await ask({ run: async (_, p) => { if (p !== null) throw new Error("private diagnostic"); return info; } }));
writeFileSync(resultFile, JSON.stringify(out));`,
      answers,
      { timeout: 10000 },
    )) as string[];
    expect(results).toEqual([
      ...ambiguous.map(() => "pages=1 BLOCKED"),
      ...malformed.map(() => "BLOCKED"),
      "pages=1 BLOCKED",
    ]);
  },
  15000,
);

test.skipIf(!existsSync("/usr/bin/script"))(
  "both parsers share one snapshot, a 256 KiB budget, one deadline and page limits up to 100",
  async () => {
    writeSample();
    const pages = [20, 21, 25, 100, 101];
    const answers: string[][] = [
      ruleAnswers(path, 2),
      ruleAnswers(path, 3),
      ...pages.flatMap(() => [[path, "", ""], ruleAnswers(path, 1, "100"), ruleAnswers(path, 1, "101")]),
    ];
    const data = (await runPty(
      `const path = ${JSON.stringify(path)};
const sample = Buffer.from("%PDF-1.7\\nsynthetic\\n%%EOF");
const info = (n = 1) => Buffer.from("Title: private\\nPages: " + n + "\\nEncrypted: no\\n");
const records = [];
const run = async (bytes, page, limit, deadline) => {
  records.push({ same: bytes.equals(sample), page, limit, deadline });
  writeFileSync(path, "changed");
  return page === null ? info(2) : Buffer.from("Header\\r\\nCode: PLAN-4\\r\\n\\r\\nFooter");
};
const start = performance.now();
const matched = await ask({ run });
const end = performance.now();
writeFileSync(path, sample);
const missingPage = await ask({ run });
const limits = [];
for (const n of ${JSON.stringify(pages)}) {
  const calls = [];
  const countRun = async (_, p) => { calls.push(p); return p === null ? info(n) : Buffer.from("Code: PLAN-4"); };
  writeFileSync(path, sample);
  const a = await ask({ run: countRun });
  const b = await ask({ run: countRun });
  const c = await ask({ run: countRun });
  limits.push({ n, a, b, c, calls });
}
writeFileSync(resultFile, JSON.stringify({ start, end, matched, missingPage, records, limits, infoLen: info(2).length }));`,
      answers,
      { timeout: 10000 },
    )) as {
      start: number;
      end: number;
      matched: string;
      missingPage: string;
      records: { same: boolean; page: number | null; limit: number; deadline: number }[];
      limits: { n: number; a: string; b: string; c: string; calls: (number | null)[] }[];
      infoLen: number;
    };
    expect(data.matched).toBe("pages=2 MATCH");
    const first = data.records.slice(0, 2);
    const deadline = first[0]?.deadline;
    expect(deadline).toBeGreaterThan(data.start);
    expect(deadline).toBeLessThanOrEqual(data.end + 5000);
    expect(first).toEqual([
      { same: true, page: null, limit: 262144, deadline },
      { same: true, page: 2, limit: 262144 - data.infoLen, deadline },
    ]);
    expect(data.missingPage).toBe("pages=2 BLOCKED");
    for (const row of data.limits) {
      const count = `pages=${row.n}`;
      expect(row.a).toBe(count + (row.n > 20 ? " BLOCKED over-limit" : ""));
      expect(row.b).toBe(count + (row.n > 100 ? " BLOCKED over-limit" : " MATCH"));
      expect(row.c).toBe("BLOCKED");
      expect(row.calls).toEqual(row.n > 100 ? [null, null] : [null, null, 1]);
    }
  },
  15000,
);

test.skipIf(!existsSync("/usr/bin/script"))(
  "invalid PDFs and unsafe paths are rejected before a parser can read them",
  async () => {
    const folder = join(homedir(), "private");
    mkdirSync(folder);
    const pdf = join(folder, "sample.pdf"),
      link = join(folder, "link"),
      hard = join(folder, "hard"),
      dir = join(homedir(), "linkdir"),
      other = join(folder, "other.pdf");
    writeSample(pdf);
    symlinkSync(pdf, link);
    symlinkSync(folder, dir);
    linkSync(pdf, hard);
    const badPaths = [folder, "relative.pdf", link, join(dir, "sample.pdf"), hard];
    const answers = [
      ...badPaths.map((p) => [p, "", ""]),
      [other, "", ""],
      [other, "", ""],
      [other, "", ""],
      [other, "", ""],
    ];
    const data = (await runPty(
      `const badPaths = ${JSON.stringify(badPaths)};
const other = ${JSON.stringify(other)};
let calls = 0;
const run = async () => { calls++; return Buffer.from("Pages: 1\\nEncrypted: no\\n"); };
const invalid = [];
for (let i = 0; i < badPaths.length; i++) invalid.push(await ask({ run }));
writeFileSync(other, Buffer.alloc(5 * 1024 * 1024 + 1));
const big = await ask({ run });
const malformed = [];
for (const bytes of ["%PDF-1.7", "fake\\n%%EOF", ""]) {
  writeFileSync(other, bytes);
  malformed.push(await ask({ run }));
}
writeFileSync(resultFile, JSON.stringify({ invalid, big, malformed, calls }));`,
      answers,
      { timeout: 10000 },
    )) as { invalid: string[]; big: string; malformed: string[]; calls: number };
    expect(data.invalid).toEqual(badPaths.map(() => "BLOCKED"));
    expect(data.big).toBe("BLOCKED over-limit (5 MiB)");
    expect(data.malformed).toEqual(["BLOCKED", "BLOCKED", "BLOCKED"]);
    expect(data.calls).toBe(0);
  },
  15000,
);

test.skipIf(!existsSync("/usr/bin/script"))(
  "the real PDF worker with a synthetic child handles isolation, framing, flood, stall and errors",
  async () => {
    writeSample();
    const outcomes = [
      "ok",
      "split",
      "truncated",
      "oversize",
      "isolation",
      "warning",
      "flood",
      "fail",
      "invalid",
      "silent",
      "stall",
    ];
    const ns = Object.fromEntries(
      ["pid", "mnt", "net"].map((name) => [`${name}-namespace`, statSync(`/proc/self/ns/${name}`).ino]),
    );
    const results = await Promise.all(
      outcomes.map(async (outcome) => {
        const record = Object.fromEntries(
          Object.entries(ns).map(([k, v]) => [k, v + Number(outcome !== "isolation")]),
        );
        const childCode = `
const fs = require("node:fs"), kind = ${JSON.stringify(outcome)};
const status = JSON.stringify(${JSON.stringify(record)});
if (kind === "silent") setTimeout(() => {}, 10000);
else {
  if (kind === "oversize") fs.writeSync(3, " ".repeat(4096));
  fs.writeSync(3, status.slice(0, -1));
  if (kind === "truncated") process.exit(0);
  setTimeout(() => {
    fs.writeSync(3, kind === "invalid" ? "invalid}" : "}");
    process.stdin.resume().on("end", () => {
      if (kind === "stall") setTimeout(() => {}, 10000);
      if (kind === "warning") process.stderr.write("private");
      if (kind === "fail") process.exit(1);
      process.stdout.write(kind === "flood" ? "x".repeat(300000) : "Pages: 1\\nEncrypted: no\\n");
    });
  }, kind === "split" ? 50 : 0);
}`;
        const out = (await runPty(
          `const build = () => [${JSON.stringify(process.execPath)}, "-e", ${JSON.stringify(childCode)}, "--"];
writeFileSync(resultFile, JSON.stringify(await ask({ build })));`,
          [[path, "", ""]],
          { timeout: 10000 },
        )) as string;
        return [outcome, out] as const;
      }),
    );
    for (const [outcome, out] of results) {
      if (outcome === "ok" || outcome === "split") expect(out, outcome).toBe("pages=1");
      else expect(out, outcome).toBe("BLOCKED");
    }
  },
  20000,
);

function syntheticPdf() {
  const text = "BT /F 16 Tf 20 80 Td (Code: PLAN-4) Tj ET\n";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] /Resources << /Font << /F 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${text.length} >>\nstream\n${text}endstream`,
  ];
  let doc = "%PDF-1.4\n";
  let table = "xref\n0 6\n0000000000 65535 f \n";
  for (const [index, obj] of objects.entries()) {
    table += `${String(doc.length).padStart(10, "0")} 00000 n \n`;
    doc += `${index + 1} 0 obj\n${obj}\nendobj\n`;
  }
  return `${doc}${table}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${doc.length}\n%%EOF\n`;
}

test("real isolated parsers can count and verify one synthetic PDF without reading a path", async ({
  skip,
}) => {
  if (
    !existsSync("/usr/bin/script") ||
    ["bwrap", "pdfinfo", "pdftotext"].some((tool) => !existsSync(`/usr/bin/${tool}`))
  )
    skip("Optional parser tools missing");
  const probe = spawnSync(
    "/usr/bin/bwrap",
    ["--unshare-all", "--unshare-user", "--disable-userns", "--info-fd", "1", "--", "/missing"],
    { cwd: "/", env: {}, timeout: 3000 },
  );
  if (!probe.stdout.length && probe.stderr.includes("namespace")) skip("Host does not allow user namespaces");
  const pdf = syntheticPdf();
  const answers = [
    [path, "", ""],
    ruleAnswers(path, 1, "", "PLAN-4"),
    ruleAnswers(path, 1, "", "PLAN-40"),
    ruleAnswers(path, 1, "", "PLAN-4"),
  ];
  const results = (await runPty(
    `const path = ${JSON.stringify(path)};
writeFileSync(path, ${JSON.stringify(pdf)});
const a = await ask();
const b = await ask();
const c = await ask();
writeFileSync(path, "%PDF-1.7\\nsynthetic\\n%%EOF");
const d = await ask();
writeFileSync(resultFile, JSON.stringify([a, b, c, d]));`,
    answers,
    { timeout: 12000 },
  )) as string[];
  expect(results).toEqual(["pages=1", "pages=1 MATCH", "pages=1 BLOCKED", "BLOCKED"]);
}, 20000);
