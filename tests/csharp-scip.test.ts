import { expect, test } from "vitest";
import { enrichScip, extractCsharp } from "../src/codemap/csharp/index.ts";

// Encoded by protoc from scip.proto. Api.cs uses Cold/Snow# on line 3 and
// Hot/Snow# on line 4. Validator.cs uses a typed range, the others packed ranges.
const index = Buffer.from(
  `
El0KBkFwaS5jcxIpCgMCERYSInNjaXAtZG90bmV0IG51Z2V0IEFwcCAxIENvbGQvU25vdyMSKAoDAxEW
EiFzY2lwLWRvdG5ldCBudWdldCBBcHAgMSBIb3QvU25vdyMSNwoKSGFuZGxlci5jcxIpCgMAJSkSInNj
aXAtZG90bmV0IG51Z2V0IEFwcCAxIENvbGQvU25vdyMSOgoMVmFsaWRhdG9yLmNzEioSInNjaXAtZG90
bmV0IG51Z2V0IEFwcCAxIENvbGQvU25vdyNCBBApGC0SNAoIT3RoZXIuY3MSKAoDACUpEiFzY2lwLWRv
dG5ldCBudWdldCBBcHAgMSBIb3QvU25vdyM=`,
  "base64",
);

function sample() {
  const sources = [
    [
      "Api.cs",
      `using Draft=Cold.Snow;
 class IceController { [HttpPost("ice")]
 public void Add(Draft draft) => Send(draft);
 public void Log(Hot.Snow draft) => Log(draft);
 }`,
    ],
    ["Handler.cs", "class SaveHandler : IRequestHandler<Snow> {}"],
    ["Validator.cs", "class SnowValidator : AbstractValidator<Snow> {}"],
    ["Other.cs", "class MeltHandler : IRequestHandler<Snow> {}"],
  ] as const;
  return new Map(sources.map(([path, source]) => [path, extractCsharp(source, path)]));
}

test("SCIP links the exact request behind a C# alias without leaking another method's references", () => {
  const files = sample();
  enrichScip(index, files);
  expect(files.get("Api.cs")?.[0]?.refs.filter(([, ref]) => ref.includes("#"))).toEqual([
    ["handler", "Handler.cs#SaveHandler"],
    ["validator", "Validator.cs#SnowValidator"],
  ]);
  expect(files.get("Handler.cs")?.[0]?.refs).toContainEqual(["validator", "Validator.cs#SnowValidator"]);
  expect(files.get("Other.cs")?.[0]?.refs).not.toContainEqual(["validator", "Validator.cs#SnowValidator"]);
  expect(files.get("Other.cs")?.[0]?.refs).not.toContainEqual(["validator", "Snow"]);
});

test.each([
  ["empty input", Buffer.alloc(0)],
  ["truncated document", index.subarray(0, -1)],
  ["truncated varint", Buffer.from([0x12, 0x80])],
  ["short packed range", Buffer.from([0x12, 7, 0x0a, 1, 65, 0x12, 2, 0x0a, 0])],
  ["invalid UTF-8", Buffer.from([0x12, 3, 0x0a, 1, 255])],
  ["unsupported wire type", Buffer.from([0x16, 0])],
])("rejects %s before publishing any SCIP enrichment", (_reason, bytes) => {
  const files = sample();
  const original = structuredClone(files);
  expect(() => enrichScip(bytes, files)).toThrow("Cannot read index.scip");
  expect(files).toEqual(original);
});
test("links direct calls to their SCIP method definitions", () => {
  const files = sample();
  files.set(
    "Api.cs",
    extractCsharp(
      `class IceController {
 [HttpPost("ice")]
 public void Add() { service.Handle(); check.Validate(); }
 }`,
      "Api.cs",
    ),
  );
  files.set(
    "Handler.cs",
    extractCsharp("class SaveHandler : IRequestHandler<Snow> { public void Handle() {} }", "Handler.cs"),
  );
  files.set(
    "Validator.cs",
    extractCsharp(
      "class SnowValidator : AbstractValidator<Snow> { public void Validate() {} }",
      "Validator.cs",
    ),
  );
  // Method references on Api.cs line 3 and corresponding definitions, encoded by protoc.
  const calls = Buffer.from(
    `
EoIBCgZBcGkuY3MSOQoDAiIoEjJzY2lwLWRvdG5ldCBudWdldCBBcHAgMSBDb2xkL1NhdmVIYW5kbGVy
I0hhbmRsZSgpLhI9CgMCMTkSNnNjaXAtZG90bmV0IG51Z2V0IEFwcCAxIENvbGQvU25vd1ZhbGlkYXRv
ciNWYWxpZGF0ZSgpLhJJCgpIYW5kbGVyLmNzEjsKAwA6QBIyc2NpcC1kb3RuZXQgbnVnZXQgQXBwIDEg
Q29sZC9TYXZlSGFuZGxlciNIYW5kbGUoKS4YARJQCgxWYWxpZGF0b3IuY3MSQBI2c2NpcC1kb3RuZXQg
bnVnZXQgQXBwIDEgQ29sZC9Tbm93VmFsaWRhdG9yI1ZhbGlkYXRlKCkuGAFCBBA+GEY=`,
    "base64",
  );
  enrichScip(calls, files);
  expect(files.get("Api.cs")?.[0]?.refs).toEqual([
    ["handler", "Handler.cs#SaveHandler"],
    ["validator", "Validator.cs#SnowValidator"],
  ]);
});
