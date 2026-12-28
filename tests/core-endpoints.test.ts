import { expect, test } from "vitest";
import {
  declaredPageRoute,
  matches,
  normalizeRoute,
  pageRoute,
  recordId,
  urlPath,
} from "../src/core/endpoints.ts";

test("only unrestricted parameters share a declared Page, including the Page in a citation", () => {
  expect(declaredPageRoute("/orders/:order/")).toBe("/orders/:id");
  expect(pageRoute("web:/orders/:id")).toBe("/orders/:id");
  expect(pageRoute("")).toBe("");
  for (const route of ["/step/1", "/orders/:order?", "/orders/:order(abc)", "/orders/*"])
    expect(pageRoute(route)).toBe(route);
  const uuid = "4fcd2d11-a9c1-4444-a75a-88407421fa0f";
  for (const id of ["42", uuid]) {
    expect(normalizeRoute(`https://example.test//orders/${id}/?a=3#tabs`)).toBe("/orders/:id#tabs");
    expect(recordId("/orders/:id", `/orders/${id}`)).toBe(id);
  }
  expect(normalizeRoute("/orders/:order")).toBe("/orders/:id");
  expect(normalizeRoute("/orders/abc/")).toBe("/orders/abc");
  expect(recordId("/orders/:id", "/people/12")).toBe("");
  expect(recordId("/orders/:id", "/orders/name")).toBe("");
  expect(recordId("/:id/:id", "/2/3")).toBe("");
});

test.each([
  ["/API/{id} [route]", "/api/1", true],
  ["/v{version:apiVersion}/orders", "/v1.2/orders", true],
  ["/v{version:apiVersion}/orders", "/latest/orders", false],
  ["/api/{id:int}", "/api/2", true],
  ["rest:GET /api/{param}", "/api/2", true],
  ["/api/{id}", "/api/", false],
  ["/api/{id}", "/api/2/3", false],
  ["/API", "/api", true],
] as const)("match controller template %s against %s", (template, path, expected) => {
  expect(matches(template, path)).toBe(expected);
});

test("extract a concrete URL path without query, fragment or host", () => {
  expect(urlPath("https://example.test/orders/42?actor=1#info")).toBe("/orders/42");
});
