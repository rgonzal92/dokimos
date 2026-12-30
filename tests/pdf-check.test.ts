import { spawnSync } from "node:child_process";
import { existsSync, linkSync, mkdtempSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { pdfCheck } from "../src/surface/pdf-check.ts";

let folder: string;
let path: string;
const sample = Buffer.from("%PDF-1.7\nsynthetic\n%%EOF");
const info = (pages = 1) => Buffer.from(`Pages: ${pages}\nEncrypted: no\n`);
beforeEach(() => {
  folder = mkdtempSync(join(tmpdir(), "dokimos-pdf-"));
  path = join(folder, "private input.pdf");
  writeFileSync(path, sample);
});
afterEach(() => rmSync(folder, { recursive: true, force: true }));

test("extracts multiple columns and lines from one bounded snapshot", async () => {
  const calls: [Buffer, number | null, number, number][] = [];
  const result = await pdfCheck(["--page", "2", "--max-pages", "30", path], {
    run: async (data, page, limit, deadline) => {
      calls.push([data, page, limit, deadline]);
      writeFileSync(path, "changed after opening");
      return page === null ? info(25) : Buffer.from("Code: PLAN-4    Other column\nNext row\n");
    },
  });
  const deadline = calls[0]?.[3];
  expect(calls).toEqual([
    [sample, null, 262144, deadline],
    [sample, 2, 262144 - info(25).length, deadline],
  ]);
  expect(result).toContain("Code: PLAN-4    Other column\nNext row");
  expect(result).not.toContain(path);
});

test("keeps limits for input size, page counts, malformed metadata and output", async () => {
  const run = async () => info(21);
  await expect(pdfCheck([path], { run })).rejects.toThrow(/^pages=21 BLOCKED over-limit$/);
  await expect(pdfCheck(["--max-pages", "100", path], { run })).resolves.toBe("pages=21");
  await expect(pdfCheck(["--page", "22", "--max-pages", "21", path], { run })).rejects.toThrow(
    /^pages=21 BLOCKED$/,
  );
  await expect(pdfCheck(["--max-pages", "101", path], { run })).rejects.toThrow(/^BLOCKED$/);
  await expect(
    pdfCheck([path], { run: async () => Buffer.from("Pages: 2\nEncrypted: yes") }),
  ).rejects.toThrow(/^BLOCKED$/);
  await expect(
    pdfCheck(["--page", "1", path], {
      run: async (_, page) => (page === null ? info() : Buffer.alloc(262144)),
    }),
  ).rejects.toThrow(/^pages=1 BLOCKED$/);
  writeFileSync(path, Buffer.alloc(5 * 1024 * 1024 + 1));
  await expect(pdfCheck([path], { run })).rejects.toThrow(/^BLOCKED over-limit \(5 MiB\)$/);
});

test("refuses symlinks, hardlinks, directories, relative paths and malformed PDFs", async () => {
  const linked = join(folder, "link");
  const hard = join(folder, "hard");
  symlinkSync(path, linked);
  linkSync(path, hard);
  const run = async () => {
    throw new Error("Parser should never be called");
  };
  await expect(pdfCheck([])).rejects.toThrow(/^BLOCKED$/);
  for (const input of [linked, hard, folder, "relative.pdf"])
    await expect(pdfCheck([input], { run })).rejects.toThrow(/^BLOCKED$/);
  const broken = join(folder, "broken.pdf");
  writeFileSync(broken, "%PDF-1.7");
  await expect(pdfCheck([broken], { run })).rejects.toThrow(/^BLOCKED$/);
});

test("the real worker rejects bad isolation, framing, flood, stall and errors", async () => {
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
      const build = () => [process.execPath, "-e", childCode, "--"];
      const out = await pdfCheck([path], { build }).catch((error: Error) => error.message);
      return [outcome, out] as const;
    }),
  );
  for (const [outcome, out] of results) {
    if (outcome === "ok" || outcome === "split") expect(out, outcome).toBe("pages=1");
    else expect(out, outcome).toBe("BLOCKED");
  }
}, 20000);

function syntheticPdf() {
  const text =
    "BT /F 16 Tf 20 80 Td (Code: PLAN-4) Tj 140 0 Td (Other column) Tj 0 -20 Td (Next row) Tj ET\n";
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

test("counts and extracts a synthetic PDF with the real isolated parsers", async ({ skip }) => {
  if (["bwrap", "pdfinfo", "pdftotext"].some((tool) => !existsSync(`/usr/bin/${tool}`)))
    skip("Optional parser tools missing");
  const probe = spawnSync(
    "/usr/bin/bwrap",
    ["--unshare-all", "--unshare-user", "--disable-userns", "--info-fd", "1", "--", "/missing"],
    { cwd: "/", env: {}, timeout: 3000 },
  );
  if (!probe.stdout.length && probe.stderr.includes("namespace")) skip("Host does not allow user namespaces");
  writeFileSync(path, syntheticPdf());
  await expect(pdfCheck([path])).resolves.toBe("pages=1");
  const text = await pdfCheck(["--page", "1", path]);
  expect(text).toContain("Code: PLAN-4");
  expect(text).toContain("Other column");
  expect(text).toContain("Next row");
});
