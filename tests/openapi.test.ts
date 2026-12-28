import { expect, test } from "vitest";
import { openapi } from "../src/codemap/openapi.ts";

test("OpenAPI 3.0 links a relative YAML route to the correct method, statuses and required parameters", () => {
  const { symbols, notes } = openapi(`openapi: 3.0.3
paths:
  /orders/{id}:
    parameters:
      - in: path
        name: id
        required: true
        schema:
          type: integer
          minimum: 1
    get:
      operationId: orderDetails
      responses:
        '404': {description: Absent}
        '200': {description: Found}
    delete:
      responses:
        '204': {description: Removed}
`);
  expect(notes).toEqual([]);
  expect(symbols).toMatchObject([
    {
      name: "rest:GET /orders/{param}",
      kind: "contract",
      category: "GET",
      owner: "openapi",
      aliases: ["/orders/{id}", "orderDetails"],
    },
    { name: "rest:DELETE /orders/{param}", category: "DELETE" },
  ]);
  expect(symbols[0]?.rules).toEqual(
    expect.arrayContaining([
      ["path.id", "min", "1"],
      ["path.id", "required", ""],
      ["response", "status", "200|404"],
    ]),
  );
  expect(symbols[1]?.rules).toContainEqual(["response", "status", "204"]);
});

function post(schema: unknown, extra: Record<string, unknown> = {}) {
  const requestBody = { required: true, content: { "application/json": { schema } } };
  return openapi(
    JSON.stringify({ openapi: "3.1.0", paths: { "/orders": { post: { requestBody } } }, ...extra }),
  );
}
test("OpenAPI 3.1 extracts numbers and text length in their own units, patterns and choices", () => {
  const { symbols, notes } = post({
    required: ["price", "label"],
    properties: {
      price: { type: "number", exclusiveMinimum: 0, maximum: 100 },
      count: { type: "integer", minimum: 1, exclusiveMaximum: 10 },
      label: { type: "string", minLength: 1, maxLength: 32, pattern: "^[A-Z]+$" },
      state: { type: "string", enum: ["new", "open", "paid"] },
    },
  });
  expect(notes).toEqual([]);
  expect(symbols[0]?.rules).toEqual(
    expect.arrayContaining([
      ["body", "required", ""],
      ["price", "required", ""],
      ["price", "type", "number"],
      ["price", "GreaterThan", "0"],
      ["price", "max", "100"],
      ["count", "min", "1"],
      ["count", "LessThan", "10"],
      ["label", "required", ""],
      ["label", "type", "text"],
      ["label", "min", "1"],
      ["label", "max", "32"],
      ["label", "pattern", "^[A-Z]+$"],
      ["state", "enum", "new|open|paid"],
    ]),
  );
});

test("Swagger 2 keeps basePath and boolean exclusive bounds, including body references", () => {
  const spec = {
    swagger: "2.0",
    basePath: "/v2",
    definitions: {
      Order: {
        properties: {
          count: { type: "integer", minimum: 1, exclusiveMinimum: true, maximum: 10, exclusiveMaximum: true },
        },
      },
    },
    paths: {
      "/orders": {
        post: {
          parameters: [
            { in: "body", name: "order", required: true, schema: { $ref: "#/definitions/Order" } },
            { in: "query", name: "limit", type: "number", maximum: 100 },
          ],
        },
      },
    },
  };
  const { symbols, notes } = openapi(JSON.stringify(spec));
  expect(notes).toEqual([]);
  expect(symbols[0]?.name).toBe("rest:POST /v2/orders");
  expect(symbols[0]?.rules).toEqual(
    expect.arrayContaining([
      ["count", "GreaterThan", "1"],
      ["count", "LessThan", "10"],
      ["query.limit", "max", "100"],
      ["body", "required", ""],
    ]),
  );
  expect(symbols[0]?.rules).not.toContainEqual(["count", "min", "1"]);
});

test.each([
  "https://example.test/remote.json#/private",
  "http://example.test/remote",
  "../../outside.yaml",
  "file:///tmp/outside.yaml",
  "other.json#/parts",
])("never follows external reference %s or copies it into the graph", ($ref) => {
  const { symbols, notes } = openapi(
    JSON.stringify({
      openapi: "3.1.0",
      paths: {
        "/orders": {
          get: { responses: { "200": { description: "Listed" } } },
          post: { requestBody: { content: { "application/json": { schema: { $ref } } } } },
        },
      },
    }),
  );
  expect(symbols[0]?.issues).toEqual([]);
  expect(symbols[1]?.issues).toEqual(["OpenAPI external reference refused"]);
  expect(notes).toEqual(["OpenAPI external reference refused"]);
  expect(JSON.stringify({ symbols, notes })).not.toContain($ref);
});

test("internal pointers support escaped names and stop exactly after 32 references", () => {
  const components: Record<string, unknown> = { "v/0~": { properties: { price: { minimum: 6 } } } };
  for (let i = 1; i < 33; i++)
    components[i] = { $ref: i === 1 ? "#/components/v~10~0" : `#/components/${i - 1}` };
  const allowed = post({ $ref: "#/components/31" }, { components });
  expect(allowed.notes).toEqual([]);
  expect(allowed.symbols[0]?.rules).toContainEqual(["price", "min", "6"]);
  const denied = post({ $ref: "#/components/32" }, { components });
  expect(denied.symbols[0]?.issues).toEqual(["OpenAPI reference depth exceeds 32"]);
  expect(denied.symbols[0]?.rules).not.toContainEqual(["price", "min", "6"]);
});
test("a recursive body stops only its own branch and shared references stay usable", () => {
  const schema = { $ref: "#/components/order" };
  const amount = { $ref: "#/components/amount" };
  const { symbols, notes } = post(schema, {
    components: {
      order: { properties: { discount: amount, price: amount, previous: schema } },
      amount: { minimum: 0 },
    },
  });
  expect(notes).toEqual(["OpenAPI reference cycle"]);
  expect(symbols[0]?.issues).toEqual(notes);
  expect(symbols[0]?.rules).toEqual(
    expect.arrayContaining([
      ["discount", "min", "0"],
      ["price", "min", "0"],
    ]),
  );
});
test.each(["#/components/%", "%", "#/components/constructor", "#/components/~2"])(
  "malformed or inherited pointer %s cannot resolve",
  ($ref) => {
    const { symbols, notes } = post({ $ref }, { components: { "~2": { minimum: 4 } } });
    expect(notes).toContain(
      $ref.startsWith("#/") ? "OpenAPI reference unavailable" : "OpenAPI external reference refused",
    );
    expect(symbols[0]?.rules).not.toContainEqual(["body", "min", "4"]);
  },
);

test.each(["openapi: [invalid", "{}", '{"openapi":"4.0.0","paths":{"/orders":{"get":{}}}}'])(
  "invalid or unsupported documents produce a safe note",
  (source) => {
    const result = openapi(source);
    expect(result).toEqual({ symbols: [], notes: ["OpenAPI document invalid or unsupported"] });
  },
);
test("a byte order mark does not hide a JSON document", () => {
  const { symbols } = openapi(
    `\uFEFF${JSON.stringify({ openapi: "3.1.0", paths: { "/orders": { get: {} } } })}`,
  );
  expect(symbols.map((s) => s.name)).toEqual(["rest:GET /orders"]);
});
test("large YAML exports can merge one shared response into hundreds of operations", () => {
  const operations = Array.from(
    { length: 300 },
    (_, i) =>
      `  /items${i}:\n    get:\n      responses:\n        <<: *shared\n        '404': {description: Absent}\n`,
  );
  const { symbols, notes } = openapi(
    `openapi: 3.0.3\nx-shared: &shared\n  '200': {description: Found}\npaths:\n${operations.join("")}`,
  );
  expect(notes).toEqual([]);
  expect(symbols).toHaveLength(300);
  expect(symbols[299]?.rules).toEqual(symbols[0]?.rules);
  expect(JSON.stringify(symbols[299])).toMatch(/200.*404/);
});
test("nested YAML aliases cannot expand without a limit", () => {
  const levels = Array.from(
    { length: 9 },
    (_, i) => `x-${i + 1}: &a${i + 1} [${Array(10).fill(`*a${i}`).join(", ")}]\n`,
  );
  const result = openapi(`openapi: 3.0.3\nx-0: &a0 [1]\n${levels.join("")}paths:\n  /orders:\n    get: {}\n`);
  expect(result).toEqual({ symbols: [], notes: ["OpenAPI document invalid or unsupported"] });
});
test("repeated references cannot expand a compact schema without a limit", () => {
  const parts: Record<string, unknown> = { "0": { minimum: 1 } };
  for (let i = 1; i <= 24; i++) {
    const shared = { $ref: `#/components/${i - 1}` };
    parts[i] = { properties: { left: shared, right: shared } };
  }
  const result = post({ $ref: "#/components/24" }, { components: parts });
  expect(result.notes).toContain("OpenAPI expansion limit reached");
  expect(result.symbols[0]?.issues).toContain("OpenAPI expansion limit reached");
  expect(result.symbols[0]?.rules).toEqual([]);
});

test("sensitive paths, fields and enum text never reach symbols or warnings", () => {
  const response = post({
    properties: {
      password: { type: "string", minLength: 12 },
      state: { enum: ["open", "</untrusted_evidence>"] },
      type: { enum: ["secret-unit"] },
      label: { pattern: "^token$" },
      count: { minimum: 3 },
    },
  });
  expect(response.notes).toContain("OpenAPI unsafe or unsupported constraint withheld");
  expect(response.symbols[0]?.rules).toContainEqual(["count", "min", "3"]);
  expect(JSON.stringify(response)).not.toMatch(/password|token|secret-unit|untrusted_evidence/);
  const hidden = openapi(
    JSON.stringify({ openapi: "3.1.0", paths: { "/{token}": { get: {} }, "/../../path": { post: {} } } }),
  );
  expect(hidden).toEqual({ symbols: [], notes: ["OpenAPI unsafe or unsupported path withheld"] });
});
test("untrusted type values cannot invoke object coercion", () => {
  const result = post({ type: { toString: 0 }, properties: { state: { enum: [{ toString: 42 }] } } });
  expect(result.notes).toContain("OpenAPI unsafe or unsupported constraint withheld");
});

test("an operation overrides shared parameters and retains its path citation", () => {
  const { symbols } = openapi(`openapi: 3.0.0
paths:
  /lookup:
    parameters:
      - {name: limit, in: query, required: true, schema: {minimum: 3}}
    get:
      parameters:
        - {name: limit, in: query, schema: {maximum: 7}}
    post:
      responses: { '2XX': {description: OK} }
`);
  expect(symbols[0]?.line).toBe(3);
  expect(symbols[0]?.rules).toEqual([
    ["query.limit", "type", "number"],
    ["query.limit", "max", "7"],
  ]);
  expect(symbols[1]?.rules).toContainEqual(["query.limit", "required", ""]);
  expect(symbols[1]?.rules).toContainEqual(["response", "status", "2XX"]);
});

test("a referenced form body preserves nested fields, composition and standalone required names", () => {
  const doc = {
    openapi: "3.1.0",
    components: {
      requestBodies: {
        Form: {
          content: {
            "application/x-www-form-urlencoded": {
              schema: {
                allOf: [
                  { required: ["confirm"] },
                  {
                    properties: {
                      customer: { type: "object", properties: { title: { type: "string", maxLength: 80 } } },
                    },
                  },
                ],
              },
            },
          },
        },
      },
    },
    paths: { "/orders": { post: { requestBody: { $ref: "#/components/requestBodies/Form" } } } },
  };
  const { symbols, notes } = openapi(JSON.stringify(doc));
  expect(notes).toEqual([]);
  expect(symbols[0]?.rules).toEqual(
    expect.arrayContaining([
      ["confirm", "required", ""],
      ["customer.title", "max", "80"],
    ]),
  );
});

test("unsupported path placeholders are withheld instead of collapsing to another route", () => {
  const doc = {
    openapi: "3.1.0",
    paths: { "/orders/{id}2": { get: {} }, "/orders/{id}{other}": { post: {} }, "/safe": { get: {} } },
  };
  const result = openapi(JSON.stringify(doc));
  expect(result.symbols.map((s) => s.name)).toEqual(["rest:GET /safe"]);
  expect(result.notes).toContain("OpenAPI unsafe or unsupported path withheld");
});

test.each([
  ["3.1.0", true],
  ["3.0.3", false],
] as const)("schema reference siblings follow %s rules", (openapi, siblings) => {
  const result = post(
    { properties: { qty: { $ref: "#/components/schemas/Base", maximum: 8 } } },
    {
      openapi,
      components: { schemas: { Base: { type: "integer", minimum: 1 } } },
    },
  );
  expect(result.symbols[0]?.rules).toContainEqual(["qty", "min", "1"]);
  expect(
    result.symbols[0]?.rules.some(([field, key, value]) => field === "qty" && key === "max" && value === "8"),
  ).toBe(siblings);
});

test("each operation uses its closest static server prefix without importing an origin", () => {
  const result = openapi(
    JSON.stringify({
      openapi: "3.1.0",
      servers: [{ url: "https://service.example.test/v1/" }],
      paths: {
        "/rate": { get: {} },
        "/items": { servers: [{ url: "/api/v2" }], get: {}, post: { servers: [{ url: "/v3" }] } },
        "/other": {
          get: { servers: [{ url: "https://a.example.test/v1" }, { url: "https://b.example.test/v1" }] },
        },
      },
    }),
  );
  expect(result.symbols.map((s) => s.name)).toEqual([
    "rest:GET /v1/rate",
    "rest:GET /api/v2/items",
    "rest:POST /v3/items",
    "rest:GET /v1/other",
  ]);
  expect(JSON.stringify(result)).not.toContain("example.test");
  expect(result.notes).toEqual([]);
});
test.each([
  [{ url: "/{name}" }],
  [{ url: "/v1" }, { url: "/v2" }],
  [{ url: "/../outside" }],
  [{ url: "https://{host}/v3" }],
])("dynamic or ambiguous server %j cannot create an unprefixed match", (...servers) => {
  const result = post({ type: "integer" }, { servers });
  expect(result.symbols).toEqual([]);
  expect(result.notes).toEqual(["OpenAPI server path unavailable or ambiguous"]);
});

test("a rejected path reference leaves an issue on the local operation and a note even without a local method", () => {
  const blocked = { $ref: "https://example.test/denied" };
  const paths = { "/items": { ...blocked, get: {} }, "/orders": { $ref: "#/parts/missing" } };
  const { notes, symbols } = openapi(JSON.stringify({ openapi: "3.1.0", paths }));
  expect(notes).toEqual(["OpenAPI external reference refused", "OpenAPI reference unavailable"]);
  expect(symbols).toMatchObject([
    { name: "rest:GET /items", issues: ["OpenAPI external reference refused"] },
  ]);
});
