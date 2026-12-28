import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { existsSync, linkSync, mkdirSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, test } from "vitest";
import { checkPdf, pdfCheck, sandboxWorker } from "../src/surface/pdf-check.ts";

const path = join(homedir(), "private input.pdf");
const sample = Buffer.from("%PDF-1.7\nsynthetic\n%%EOF");
const rule = { page: 1, prefix: "Code:", expected: "PLAN-4" };
const info = (n = 1) => Buffer.from(`Title: private\nPages: ${n}\nEncrypted: no\n`);
function input() {
  writeFileSync(path, sample);
  return { path, rule };
}
test.each([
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
])("ambiguous output cannot confirm the line %s", async (text) => {
  const run = async (_: Buffer, page: number | null) => (page === null ? info() : Buffer.from(text));
  expect(await checkPdf(input(), { run })).toBe("pages=1 BLOCKED");
});
test.each([
  "Pages: 2\nEncrypted: yes (no password)",
  "Pages: 1\nPages: 2\nEncrypted: no",
  "Pages: 1\nEncrypted: no\nEncrypted: yes",
  "Pages: 0\nEncrypted: no",
  "Pages: 2",
])("refuse encrypted or malformed metadata %s", async (text) => {
  expect(await checkPdf(input(), { run: async () => Buffer.from(text) })).toBe("BLOCKED");
});
test("both parsers share one snapshot, a 256 KiB budget and one deadline", async () => {
  const records: { page: number | null; limit: number; deadline: number; data: Buffer }[] = [];
  const run = async (data: Buffer, page: number | null, limit: number, deadline: number) => {
    records.push({ data, page, limit, deadline });
    writeFileSync(path, "changed");
    return page === null ? info(2) : Buffer.from("Header\r\nCode: PLAN-4\r\n\r\nFooter");
  };
  const start = performance.now();
  expect(await checkPdf({ ...input(), rule: { ...rule, page: 2 } }, { run })).toBe("pages=2 MATCH");
  const deadline = records[0]?.deadline;
  expect(deadline).toBeGreaterThan(start);
  expect(deadline).toBeLessThanOrEqual(performance.now() + 5000);
  expect(records).toEqual([
    { data: sample, page: null, limit: 262144, deadline },
    { data: sample, page: 2, limit: 262144 - info(2).length, deadline },
  ]);
  expect(await checkPdf({ ...input(), rule: { ...rule, page: 3 } }, { run })).toBe("pages=2 BLOCKED");
});
test.each([20, 21, 25, 100, 101])(
  "only one page may be checked within the chosen limit of up to 100 (%i pages)",
  async (pages) => {
    const calls: (number | null)[] = [];
    const run = async (_: Buffer, page: number | null) => {
      calls.push(page);
      return page === null ? info(pages) : Buffer.from("Code: PLAN-4");
    };
    input();
    const count = `pages=${pages}`;
    expect(await checkPdf({ path }, { run })).toBe(count + (pages > 20 ? " BLOCKED over-limit" : ""));
    expect(await checkPdf({ path, rule, limit: 100 }, { run })).toBe(
      count + (pages > 100 ? " BLOCKED over-limit" : " MATCH"),
    );
    expect(await checkPdf({ path, rule, limit: 101 }, { run })).toBe("BLOCKED");
    expect(calls).toEqual(pages > 100 ? [null, null] : [null, null, 1]);
  },
);
test("invalid PDFs and unsafe paths are rejected before a parser can read them", async () => {
  const folder = join(homedir(), "private");
  mkdirSync(folder);
  const pdf = join(folder, "sample.pdf"),
    link = join(folder, "link"),
    hard = join(folder, "hard"),
    dir = join(homedir(), "linkdir");
  writeFileSync(pdf, sample);
  symlinkSync(pdf, link);
  symlinkSync(folder, dir);
  let calls = 0;
  const run = async () => {
    calls++;
    return info();
  };
  const invalid = async (path: string) => expect(await checkPdf({ path }, { run })).toBe("BLOCKED");
  for (const name of [folder, "relative.pdf", link, join(dir, "sample.pdf")]) await invalid(name);
  linkSync(pdf, hard);
  await invalid(hard);
  const other = join(folder, "other.pdf");
  writeFileSync(other, Buffer.alloc(5 * 1024 * 1024 + 1));
  expect(await checkPdf({ path: other }, { run })).toBe("BLOCKED over-limit (5 MiB)");
  for (const bytes of ["%PDF-1.7", "fake\n%%EOF", ""]) {
    writeFileSync(other, bytes);
    await invalid(other);
  }
  expect(calls).toBe(0);
});
test("a text parser failure preserves only the safe count", async () => {
  const run = async (_: Buffer, page: number | null) => {
    if (page !== null) throw new Error("private diagnostic");
    return info();
  };
  expect(await checkPdf(input(), { run })).toBe("pages=1 BLOCKED");
});
test("pdf-check refuses arguments or redirected streams", async () => {
  await expect(pdfCheck([path])).rejects.toThrow(/^BLOCKED$/);
  await expect(pdfCheck([])).rejects.toThrow(/^BLOCKED$/);
});

async function terminal(answers: string[]) {
  const driver = join(homedir(), "terminal.mjs");
  const source = pathToFileURL(join(process.cwd(), "src/surface/pdf-check.ts")).href;
  writeFileSync(
    driver,
    `import {pdfCheck} from "${source}";
 const run=async (_,page)=> Buffer.from(page===null?"Pages: 25\\nEncrypted: no":"Code: PRIVATE");
 try{console.log(await pdfCheck([],run))}catch(e){console.log(e.message)}
 console.log(process.stdin.isRaw?"RAW":"RESTORED");
 `,
  );
  const child = spawn("/usr/bin/script", ["-qec", `"${process.execPath}" "${driver}"`, "/dev/null"], {
    env: { PATH: "/usr/bin", SHELL: "/bin/sh", HOME: homedir() },
    cwd: homedir(),
    timeout: 4000,
  });
  let output = "";
  for (const stream of [child.stdout, child.stderr]) {
    stream.on("data", (chunk) => {
      output += chunk;
      if (output.includes("(input hidden)") && answers.length)
        child.stdin.write(`${answers.splice(0).join("\n")}\n`);
    });
  }
  await once(child, "close");
  expect(output).not.toContain(path);
  expect(output).not.toMatch(/PRIVATE|Code:|RAW/);
  expect(output).toContain("RESTORED");
  return output;
}
test.skipIf(!existsSync("/usr/bin/script"))(
  "the private terminal hides every answer and restores echo after success, interruption and refusal",
  async () => {
    input();
    expect(await terminal([path, "30", "2", "yes", "Code:", "PRIVATE"])).toContain("pages=25 MATCH");
    expect(await terminal([path, "", "2", "yes", "Code:", "PRIVATE"])).toContain(
      "pages=25 BLOCKED over-limit",
    );
    expect(await terminal([path, "30", "2", "no"])).toContain("pages=25");
    expect(await terminal([path, "30", "2", "yes", "Code: ", "PRIVATE"])).toContain("BLOCKED");
    expect(await terminal([path, "\x03"])).toContain("BLOCKED");
  },
  20000,
);

test.each([
  "ok",
  "split",
  "truncated",
  "oversize",
  "isolation",
  "silent",
  "stall",
  "warning",
  "flood",
  "fail",
  "invalid",
])("the real PDF worker with a synthetic child handles %s", async (outcome) => {
  const record = Object.fromEntries(
    ["pid", "mnt", "net"].map((name) => [
      `${name}-namespace`,
      statSync(`/proc/self/ns/${name}`).ino + Number(outcome !== "isolation"),
    ]),
  );
  const code = `
 const fs=require("node:fs"), kind=${JSON.stringify(outcome)};
 const status=JSON.stringify(${JSON.stringify(record)});
 if(kind==="silent")setTimeout(()=>{},10000);
 else{
  if(kind==="oversize")fs.writeSync(3," ".repeat(4096));
  fs.writeSync(3,status.slice(0,-1));
  if(kind==="truncated")process.exit(0);
  setTimeout(()=>{
   if(kind!=="invalid")fs.writeSync(3,"}");
   else fs.writeSync(3,"invalid}");
   process.stdin.resume().on("end",()=>{
    if(kind==="stall")setTimeout(()=>{},10000);
    if(kind==="warning")process.stderr.write("private");
    if(kind==="fail")process.exit(1);
    process.stdout.write(kind==="flood"?"x".repeat(50000):"ok");
   });
  },kind==="split"?50:0);
 }
 `;
  const build = () => [process.execPath, "-e", code, "--"];
  const deadline = performance.now() + (["silent", "stall"].includes(outcome) ? 500 : 3000);
  const result = sandboxWorker(Buffer.alloc(9000), 1, 3, deadline, build);
  if (["ok", "split"].includes(outcome)) expect((await result).toString()).toBe("ok");
  else await expect(result).rejects.toThrow("BLOCKED");
});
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
  if (["bwrap", "pdfinfo", "pdftotext"].some((tool) => !existsSync(`/usr/bin/${tool}`)))
    skip("Optional parser tools missing");
  const probe = spawnSync(
    "/usr/bin/bwrap",
    ["--unshare-all", "--unshare-user", "--disable-userns", "--info-fd", "1", "--", "/missing"],
    { cwd: "/", env: {}, timeout: 3000 },
  );
  if (!probe.stdout.length && probe.stderr.includes("namespace")) skip("Host does not allow user namespaces");
  writeFileSync(path, syntheticPdf());
  expect(await checkPdf({ path })).toBe("pages=1");
  expect(await checkPdf({ path, rule })).toBe("pages=1 MATCH");
  expect(await checkPdf({ path, rule: { ...rule, expected: "PLAN-40" } })).toBe("pages=1 BLOCKED");
  expect(await checkPdf(input())).toBe("BLOCKED");
}, 15000);
