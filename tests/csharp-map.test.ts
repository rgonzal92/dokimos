import { expect, test } from "vitest";
import { bindCsharp, extractCsharp } from "../src/codemap/csharp/index.ts";

test("every public action uses its own alias under all controller prefixes", () => {
  const symbols = extractCsharp(
    `
[Route("api/[controller]/[action]")][Route("v2/[action]")] class BookController {
 [Microsoft.AspNetCore.Mvc.ActionNameAttribute(name: "Reserve")]
 [HttpPost, Route("create"), Route("~/v3/[action]"), Route("/fixed")]
 public Task SubmitAsync() => Task.CompletedTask;
 [HttpGet(Name = "ListRoute")] public Task ListAsync() => Task.CompletedTask;
 [NonAction][HttpGet] public void Skip(){}
 [HttpGet] private void Hide(){}
}`,
    "Book.cs",
  );
  expect(symbols.map((s) => [s.name, s.category, s.aliases, s.owner])).toEqual([
    ["/api/Book/Reserve/create", "POST", ["SubmitAsync"], "/api/Book/Reserve"],
    ["/v2/Reserve/create", "POST", ["SubmitAsync"], "/v2/Reserve"],
    ["/v3/Reserve", "POST", ["SubmitAsync"], ["/api/Book/Reserve", "/v2/Reserve"]],
    ["/fixed", "POST", ["SubmitAsync"], ["/api/Book/Reserve", "/v2/Reserve"]],
    ["/api/Book/List", "GET", ["ListAsync"], "/api/Book/List"],
    ["/v2/List", "GET", ["ListAsync"], "/v2/List"],
  ]);
  expect(symbols[0]?.effects).toMatchObject([
    { line: 3, action: "handles", subject: "SubmitAsync", value: "POST" },
  ]);
});
test("reordered and duplicate routes disambiguate verbs and cap the route product", () => {
  const symbols = extractCsharp(
    `[Route("api")][Route("api")] class TestController {
   [HttpGet("show"),HttpGet("show"),HttpPost("show")] public void Show() {}
 }`,
    "Test.cs",
  );
  expect(symbols.map((s) => [s.name, s.aliases, s.owner])).toEqual([
    ["/api/show GET", ["Show", "/api/show"], "/api"],
    ["/api/show POST", ["Show", "/api/show"], "/api"],
  ]);
  const routes = Array.from({ length: 16 }, (_, i) => `[Route("v${i}")]`).join("");
  const large = extractCsharp(
    `${routes} class OrdersController {
   [HttpGet]${routes} public void Show() {}
 }`,
    "Large.cs",
  );
  expect(large).toHaveLength(128);
  expect(large[0]?.issues).toContain("limit: route combinations exceed 128");
});
test.each(["record", "record struct"])(
  "keeps annotation arguments intact on a %s and its properties",
  (shape) => {
    const symbols = extractCsharp(
      `\uFEFFpublic ${shape} Booking(int Id,[Required,RegularExpression("^id=[0-9]+$", ErrorMessage = "a=b"),MaxLength(8)]string Tag) {
  [Range(1,10,MinimumIsExclusive=true)] public int Qty {get; set;}
  [Range(0,5,MaximumIsExclusive = true)] public int Seats {get; set;}
  [StringLength(50, MinimumLength = 3)] public string Name { get; set; }
  [MinLength(3)] public string Ref {get;set;}
  public Speed? Speed {get;set;}
 }
 public enum Speed { Slow, Fast=2 }
 class Envelope {public Speed[] Options {get;set;} }
 `,
      "Input.cs",
    );
    expect(symbols).toMatchObject([
      {
        kind: "input",
        name: "Booking",
        line: 1,
        refs: [["enum", "Speed"]],
        rules: [
          ["Qty", "GreaterThan", "1"],
          ["Qty", "max", "10"],
          ["Seats", "min", "0"],
          ["Seats", "LessThan", "5"],
          ["Name", "max", "50"],
          ["Name", "min", "3"],
          ["Ref", "min", "3"],
          ["Tag", "required", ""],
          ["Tag", "regex", "^id=[0-9]+$"],
          ["Tag", "max", "8"],
        ],
      },
      { kind: "input", name: "Envelope", refs: [["enum", "Speed"]] },
      { kind: "enum", name: "Speed", rules: [["Speed", "enum", "Slow|Fast"]] },
    ]);
  },
);
test("keeps conditional FluentValidation chains and the request aliases for handlers and consumers", () => {
  const symbols = extractCsharp(
    `
 class SnowValidator : AbstractValidator<Weather.Snow> {
  public SnowValidator(){
   RuleFor(x=>x).Must(Valid);
   RuleFor(x=>x.Name).NotEmpty().MaximumLength(8).Must(n => IsValid(n, 2)).When(x => x.Kind == "Retail");
   When(x=>x.Freezes,()=>{ RuleForEach(x=>x.Tags).Matches("^x=y$"); });
   RuleFor(x=>x.Size).GreaterThanOrEqualTo(1).LessThanOrEqualTo(5);
  }
 }
 class SnowHandler : IRequestHandler<Snow,Reply> {}
 class ThawHandler : Weather.MessageHandler<Frost.Melt, Reply, Fault> {}
 class Gauge : IJob {}
 class Sensor { public bool GetWeather()=>true; }
 `,
    "Weather.cs",
  );
  expect(symbols).toMatchObject([
    {
      kind: "validator",
      name: "SnowValidator",
      aliases: ["Snow"],
      rules: [
        ["(object)", "must", "Valid"],
        ["Name", "required", ""],
        ["Name", "max", "8"],
        ["Name", "must", "n => IsValid(n, 2)"],
        ["Name", "when", 'x => x.Kind == "Retail"'],
        ["Tags", "regex", "^x=y$"],
        ["Tags", "when", "x=>x.Freezes"],
        ["Size", "min", "1"],
        ["Size", "max", "5"],
      ],
    },
    { kind: "handler", name: "SnowHandler", aliases: ["Snow"], refs: [["validator", "Snow"]] },
    { kind: "consumer", name: "ThawHandler", aliases: ["Melt"] },
    { kind: "worker", name: "Gauge" },
  ]);
});
test("authorization and nested refusal conditions stay with each method and all its addresses", () => {
  const symbols = extractCsharp(
    `
 [Authorize(Policy="Admin")][Route("ice")] class IceController {
   [AllowAnonymous][HttpGet("open")] public string Open()=>"";
   [HttpPost("save"),HttpPut("edit")] public async Task Save(Input input, [FromServices] IService service) {
    if(input.Freezes) { Save(); } else { throw new E(); }
    if(input.Valid) { Go(); } else if (input.Empty) return Results.NotFound();
    await auth.AuthorizeItem(input);
    await CheckPermission(input);
    await ReadPermission(input);
    mediator.Send(new Update(input));
   }
 }
 [AllowAnonymous] class TideController { [Authorize,HttpGet("tide")] public string Read()=>""; }
 `,
    "Ice.cs",
  );
  expect(symbols.filter((s) => s.kind === "api" && s.category === "GET").map((s) => s.rules)).toEqual([
    [],
    [],
  ]);
  const guards = symbols.filter((s) => s.kind === "guard").map((s) => s.name);
  expect(guards).toEqual([
    "blocks if !(input.Freezes)",
    "blocks if input.Empty",
    "tentative authorization call AuthorizeItem",
    "tentative authorization call CheckPermission",
  ]);
  const writes = symbols.filter((s) => s.kind === "api" && s.category !== "GET");
  expect(writes).toHaveLength(2);
  for (const api of writes) {
    expect(api.rules).toEqual([["access", "authorize", 'Policy="Admin"']]);
    expect(api.refs).toEqual(
      expect.arrayContaining([
        ...guards.map((g) => ["guard", g]),
        ["input", "Input"],
        ["handler", "Update"],
        ["consumer", "Update"],
        ["validator", "Update"],
      ]),
    );
    expect(api.refs).not.toContainEqual(["input", "IService"]);
  }
});
function limits(body: string, params = "OrderRequest request,int page") {
  const symbols = extractCsharp(
    `class OrdersController { [HttpPost("orders")] public IActionResult Create(${params}) { ${body} } }`,
    "Orders.cs",
  );
  return symbols[0]?.rules;
}
test("only unconditional refusals before an early success constrain unmodified inputs", () => {
  expect(
    limits(`
  if (request.StartsOn < new DateOnly(2026, 1, 1)) throw new ArgumentException("early");
  if (request.Seats < 1 || request.Seats > 8 || 0.5m > request.Share) { return BadRequest(); }
  if (!Regex.IsMatch(request.Code, @"^[A-Z]{3}$")) return BadRequest();
  if (page <= 0) return StatusCode(StatusCodes.Status400BadRequest);
  if (request.Age < 18 && strict) return Forbid();
  if (total > 90) return BadRequest();
  request.Size += 2;
  if (request.Size > 7) return BadRequest();
  if (strict) { if (request.Depth > 7) return BadRequest(); }
  if (request.Trusted) return Ok();
  if (request.Seats > 5) return BadRequest();
  return Ok();
 `),
  ).toEqual([
    ["StartsOn", "min", "2026-01-01"],
    ["Seats", "min", "1"],
    ["Seats", "max", "8"],
    ["Share", "min", "0.5"],
    ["Code", "regex", "^[A-Z]{3}$"],
    ["page", "GreaterThan", "0"],
  ]);
});
test.each(["seats++;", "--seats;", "Fix(ref seats);", "Read(out seats);", "(seats, a) = Two();"])(
  "drops an inferred bound after %s",
  (mutation) => {
    expect(limits(`${mutation} if (seats < 5) return BadRequest(); return Ok();`, "int seats,int a")).toEqual(
      [],
    );
  },
);
test("inverted acceptance, length checks and contradictory limits stay separate", () => {
  expect(
    limits(
      `
 if (!(code.Length <= 8 && rows.Count < 4 && box.Length >= 7)) return StatusCode(422);
 if (ids.Length > 5 || ids.Length > 6) return Problem();
 if (ids.Length <= 2) return StatusCode(StatusCodes.Status201Created);
 `,
      "string? code, List<int> rows, Box box, int[] ids",
    ),
  ).toEqual([
    ["code", "max", "8"],
    ["rows", "LessThan", "4"],
    ["Length", "min", "7"],
  ]);
});
test("long refusal conditions remain iterative", () => {
  const terms = Array.from({ length: 1500 }, (_, i) => `page == ${i}`).join(" || ");
  expect(limits(`if(page<1 || ${terms}) return BadRequest();`)).toEqual([["page", "min", "1"]]);
});

test.each(['("Query")', "(typeof(Query))", "<Query>", "(OperationTypeNames.Query)"])(
  "binds public HotChocolate resolvers marked by %s",
  (marker) => {
    const symbols = extractCsharp(
      `[ExtendObjectType${marker}] public class OrderQueries {
   private string GetPrivate()=>null;
   [GraphQLIgnore] public string GetHidden()=>null;
   [GraphQLName("recent")] public string GetOrdersAsync([Service] IService service)=>null;
   class Other { public void GetOther(){} }
 }
 [ExtendObjectType(OperationTypeNames.Subscription)] class Alerts {
   [Subscribe] public string Drifting()=>null;
 }
 class Startup {void Configure(){server.AddType<Ns.OrderQueries>();}}
 `,
      "Api.cs",
    );
    expect(symbols).toMatchObject([
      { kind: "registration", name: "OrderQueries" },
      {
        kind: "resolver",
        name: "GetOrders",
        category: "query",
        owner: "OrderQueries",
        aliases: ["recent"],
        refs: [],
      },
      { kind: "resolver", name: "Drifting", category: "subscription", aliases: ["Drifting"] },
    ]);
  },
);
test("a changed registration rebinds unchanged partial classes only in its namespace", () => {
  const raw = (source: string) => extractCsharp(source, "Api.cs", true);
  const cached = new Map([
    [
      "Read.cs",
      raw("namespace Ice { partial class Floe { public int GetDrift(){ if (empty) return NotFound(); } } }"),
    ],
    ["Else.cs", raw("namespace Sun; partial class Floe { public int GetHeat()=>1; }")],
  ]);
  const bind = (marker: string, more = "") => {
    const files = structuredClone(cached);
    files.set("Mark.cs", raw(marker));
    files.set("More.cs", raw(more));
    bindCsharp(files);
    return [...files.values()].flat();
  };
  const query = "namespace Ice; [ExtendObjectType<Query>] partial class Floe {}";
  expect(bind(query)).toMatchObject([
    { kind: "resolver", name: "GetDrift", category: "query" },
    { kind: "guard", name: "blocks if empty" },
  ]);
  const conflict = bind(query, "namespace Ice; [ExtendObjectType<Mutation>] partial class Floe {}");
  expect(conflict.some((s) => s.issues.includes("limit: conflicting partial roots"))).toBe(true);
  expect(conflict.filter((s) => s.kind !== "conflict")).toEqual([]);
  expect(bind("")).toEqual([]);
  expect(bind("server.AddType<Floe>();").filter((s) => s.kind === "resolver")).toEqual([]);
  expect(bind("server.AddType<Sun.Floe>();").filter((s) => s.kind === "resolver")).toMatchObject([
    { name: "GetHeat", category: "registered" },
  ]);
});
