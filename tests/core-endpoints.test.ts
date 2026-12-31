import { expect, test } from "vitest";
import {
  bindApiPath,
  declaredPageRoute,
  matches,
  matchesCasePage,
  normalizeRoute,
  pageRoute,
  sameAddress,
  supportedApi,
  unfilled,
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
    expect(bindApiPath("/orders/:id", `/orders/${id}`, "/:id")).toBe(`/${id}`);
  }
  expect(normalizeRoute("/orders/:order")).toBe("/orders/:id");
  expect(normalizeRoute("/orders/abc/")).toBe("/orders/abc");
  expect(bindApiPath("/orders/:id", "/people/12", "/:id")).toBeUndefined();
  expect(bindApiPath("/:id/:id", "/2/3", "/:id")).toBeUndefined();
  expect(
    bindApiPath("/shops/:shop/orders/:order", "/shops/blue-door/orders/ord_42", "/v2/:shop/orders/:order"),
  ).toBe("/v2/blue-door/orders/ord_42");
  for (const status of [401, 403, 422, 503])
    expect(
      supportedApi({
        method: "POST",
        status,
        path: "https://api.example.test/v1.2/:shop/orders/:id",
        requires: "status",
      }),
    ).toBe(true);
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

test.each(["ord_123", "blue-door", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "4fcd2d11-a9c1-4444-a75a-88407421fa0f"])(
  "case routes match an opaque ID %s inside a multi-parameter path",
  (id) => {
    const route = "/shops/:shop/orders/:order";
    const path = `/shops/north/orders/${id}`;
    expect(matchesCasePage(route, path, false)).toBe(true);
    expect(matchesCasePage(route, `${path}/details`, true)).toBe(true);
    expect(matchesCasePage(route, `${path}/details`, false)).toBe(false);
    expect(matchesCasePage(route, path.replace("/orders/", "/invoices/"), true)).toBe(false);
  },
);

test("extract a concrete URL path without query, fragment or host", () => {
  expect(urlPath("https://example.test/orders/42?actor=1#info")).toBe("/orders/42");
});
test.each([
  ["/orders/17", "/orders/17", true],
  ["/orders/17", "/orders/18", false],
  ["/orders#", "/orders", true],
  ["/orders?status=In Progress", "/orders?status=In%20Progress", true],
  ["/orders?status=Open", "/orders?status=Closed", false],
  ["/orders/:id", "/orders/123456789", true],
  ["/orders/:id", "/orders/1/edit", false],
  ["/orders/:id", "/orders", false],
  ["/orders/[id]/lines", "/orders/9/lines", true],
  ["/orders/:id?tab=lines", "/orders/9?tab=notes", false],
  ["/orders?id={id}", "/orders?id=9", true],
  ["/orders?id={id}", "/orders?id=9&all=1", false],
  ["/#/orders/:id", "/#/orders/9", true],
  ["/#/orders/:id", "/#/users/9", false],
  ["/a.b/:id", "/axb/9", false],
  ["/orders?q=a%2526b", "/orders?q=a%26b", false],
  ["/orders?q=a%2526b", "/orders?q=a%2526b", true],
  ["/orders/a%3Ab", "/orders/a%3ab", true],
  ["/orders/%7Bid%7D", "/orders/9", true],
])("the saved address %s and %s name the same place: %s", (saved, target, same) => {
  expect(sameAddress(saved, `https://app.test${target}`)).toBe(same);
});
test.each([
  ["/orders/:id", true],
  ["/orders/%7Bid%7D", true],
  ["/orders/%3Aid", true],
  ["/docs/[...slug]", true],
  ["/orders/%7Bid%7D?q=100%", true],
  ["/search?q=100%", false],
  ["/find?name=Jos%E9", false],
  ["https://app.test:8080/orders", false],
])("%s still has a blank to fill in: %s", (address, blank) => {
  expect(unfilled(address)).toBe(blank);
});
