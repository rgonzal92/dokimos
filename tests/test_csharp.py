"""Fictional backend shapes, including registrations split over several units."""

from contextlib import closing
from pathlib import Path

import pytest
from blake3 import blake3

from dokimos.codemap import csharp
from dokimos.codemap.sync import sync_repos
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.surface.map_report import sync_report
from sample_code import command, sync_peak, workspace


@pytest.mark.parametrize("shape", ["record", "record struct"])
def test_floe_record(shape: str) -> None:
    data = csharp.extract(f"""
    public {shape} Floe(int Id,[Required,RegularExpression("abc"),MaxLength(8)]string Tag);
    public class Tide(int size) {{ [MaxLength(5)] public string Label {{get;set;}} }}
    """)
    fields = {s.name: s for s in data if s.kind == "input"}
    assert fields["Floe"].parameters == ("Id", "Tag")
    assert set(fields["Floe"].rules) == {
        ("Tag", "required", ""),
        ("Tag", "regex", "abc"),
        ("Tag", "max", "8"),
    }
    assert fields["Tide"].rules == [("Label", "max", "5")]


def test_frost_messages_and_workers() -> None:
    data = csharp.extract("""
    class SnowConsumer : IMessageHandler<Flurry> {public void Handle(Flurry e){} private void Cleanup(){} }
    class ThawHandler : Weather.MessageHandler<Frost.Melt, Reply, Fault> {
        public Reply Handle(Melt e)=>null; }
    class WeatherStation : BackgroundService { protected void Execute(){} }
    class Gauge : IJob { public void Run(){} }
    class Sensor { public bool GetWeather()=>true; }
    class Probe { public string GetTime()=>""; }
    """)
    assert {(s.kind, s.name, tuple(s.aliases)) for s in data} == {
        ("consumer", "SnowConsumer", ("Flurry",)),
        ("consumer", "ThawHandler", ("Melt",)),
        ("worker", "WeatherStation", ()),
        ("worker", "Gauge", ()),
    }


def test_frost_public_root_only() -> None:
    data = csharp.extract("""
    [ExtendObjectType(OperationTypeNames.Query)] class North {
        private void CanSee(){} protected void Blank(){} internal bool IsIce()=>false;
        [NonAction] public void Other(){} [GraphQLIgnore] public void Ignore(){}
        public async Task<Ice> GetIce(int id) {
            await auth.AuthorizeItem(id);
            await CheckPermission(id);
            await ReadPermission(id);
            return null;
        }
        class Unrelated { public void GetHidden(){} }
    }
    [ExtendObjectType(OperationTypeNames.Subscription)] class Alerts {
        [Subscribe] public string Drifting()=>null;
    }
    """)
    assert {(s.name, s.category) for s in data if s.kind == "resolver"} == {
        ("GetIce", "query"),
        ("Drifting", "subscription"),
    }
    guards = {s.name for s in data if s.kind == "guard"}
    assert guards == {
        "tentative authorization call AuthorizeItem",
        "tentative authorization call CheckPermission",
    }
    assert {("guard", g) for g in guards} <= set(next(s for s in data if s.name == "GetIce").refs)


def test_public_action_in_a_restricted_controller() -> None:
    data = csharp.extract("""
    [Authorize(Policy="Admin")][Route("floe")] class IceController {
        [AllowAnonymous][HttpGet("open")] public string Open()=>"";
        [HttpGet("shut")] public string Shut()=>"";
    }
    [AllowAnonymous][Route("tide")] class TideController {
        [Authorize][HttpGet] public string Read()=>"";
    }""")
    assert {s.name: s.rules for s in data if s.kind == "api"} == {
        "/floe/open": [],
        "/floe/shut": [("access", "authorize", 'Policy="Admin"')],
        "/tide": [],
    }


def test_action_name_links_only_the_public_post_after_each_sync(tmp_path: Path) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""
function Checkout(){fetch('/api/book/Reserve',{method:'POST'})}
function Other(){fetch('/api/book/Submit',{method:'POST'})}
const app=<Route path="/checkout" component={Checkout}/>
const other=<Route path="/other" component={Other}/>""")
    for attribute, public, missing, linked, unlinked in (
        (', ActionName("Reserve")', "Reserve", "Submit", "/checkout", "/other"),
        ("", "Submit", "Reserve", "/other", "/checkout"),
    ):
        (tmp_path / "api/Book.cs").write_text(f"""[Route("api/book")][Route("v2/book")]
public class BookController : ControllerBase {{
    [HttpPost("[action]"){attribute}]
    public void Submit() {{}}
}}""")
        command(tmp_path, "map", "sync")
        for prefix in ("/api/book", "/v2/book"):
            path = f"{prefix}/{public}"
            assert f"api {path} POST (api:Book.cs:3)" in command(tmp_path, "impact", path)
            assert "No matches" in command(tmp_path, "impact", f"{prefix}/{missing}")
        assert f"/api/book/{public} handles Submit POST (api:Book.cs:3)" in command(tmp_path, "trace", linked)
        assert "handles" not in command(tmp_path, "trace", unlinked)
        assert f"requests /api/book/{public} POST" in command(tmp_path, "context", linked, "--inventory")
        assert f"Unlinked request POST /api/book/{missing}" in command(
            tmp_path, "context", unlinked, "--inventory"
        )


def test_action_name_expands_controller_and_method_templates_only_for_its_action() -> None:
    data = csharp.extract("""
    [Route("api/[action]")] class BookController {
        [Microsoft.AspNetCore.Mvc.ActionNameAttribute(name: "Reserve")]
        [HttpPost, Route("create"), Route("~/v2/[action]"), Route("/fixed")]
        public Task SubmitAsync() => Task.CompletedTask;
        [HttpGet] public Task ListAsync() => Task.CompletedTask;
    }""")
    assert {s.name: (s.owner, s.aliases) for s in data if s.kind == "api"} == {
        "/api/Reserve/create": ("/api/Reserve", ["SubmitAsync"]),
        "/v2/Reserve": ("/api/Reserve", ["SubmitAsync"]),
        "/fixed": ("/api/Reserve", ["SubmitAsync"]),
        "/api/List": ("/api/List", ["ListAsync"]),
    }


def test_large_controller_and_action_route_product_reports_partial_map() -> None:
    prefixes = "".join(f'[Route("api/v{i}")]' for i in range(16))
    paths = "".join(f'[Route("list{i}")]' for i in range(16))
    endpoints = csharp.extract(
        f"{prefixes} class OrdersController {{ [HttpGet]{paths} public void Read(){{}} }}"
    )
    assert len(endpoints) == 128
    assert any("limit: route combinations exceed 128" in endpoint.issues for endpoint in endpoints)


def test_action_with_several_addresses() -> None:
    data = csharp.extract("""
    [Route("floe")] class IceController {
        [HttpGet("a")] [HttpGet("b"), HttpPost("b")]
        public string Read(){ if (empty) return NotFound(); return ""; }
    }""")
    found = [s for s in data if s.kind == "api"]
    assert {(s.name, s.category) for s in found} == {
        ("/floe/a", "GET"),
        ("/floe/b GET", "GET"),
        ("/floe/b POST", "POST"),
    }
    assert all(("guard", "blocks if empty") in s.refs for s in found)
    assert len([s for s in data if s.kind == "guard"]) == 1


@pytest.mark.parametrize(
    "refusal", ["Problem()", "Results.Problem()", "NotFound()", "StatusCode(402)", "Results.NotFound()"]
)
def test_floe_refusal(refusal: str) -> None:
    data = csharp.extract(f"""
    [Route("floe")]class IceController {{
        [HttpGet] public ActionResult GetIce() {{ if (empty) return {refusal}; return Ok(); }}
    }}""")
    assert any(s.kind == "guard" and s.name == "blocks if empty" for s in data)


def test_floe_validator() -> None:
    data = csharp.extract("""
    class SnowValidator : AbstractValidator<Snow> {
        public SnowValidator(){
            RuleFor(x=>x).Must(Valid);
            When(x=>x.Freezes,()=>{ RuleFor(x=>x.Tag).NotEmpty(); });
        }
    }""")
    assert data[0].rules == [
        ("(object)", "must", "Valid"),
        ("Tag", "required", ""),
        ("Tag", "when", "x=>x.Freezes"),
    ]


def test_floe_partial_roots(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    backend = tmp_path / "api"
    marker = backend / "Mark.cs"
    marker.write_text("namespace Ice; [ExtendObjectType(OperationTypeNames.Query)] partial class Floe {}")
    (backend / "Read.cs").write_text("namespace Ice { partial class Floe { public int GetDrift()=>1; } }")
    (backend / "Else.cs").write_text("namespace Sun; partial class Floe { public int GetHeat()=>1; }")
    conflict = backend / "Conflict.cs"
    with closing(db.connect(tmp_path / "state.db")) as conn:

        def roots() -> set[str]:
            return {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM code_nodes WHERE kind='resolver' AND name!='GetStatus'"
                )
            }

        sync_repos(conn, cfg.repos)
        assert roots() == {"GetDrift"}
        assert sync_repos(conn, cfg.repos).parsed == 0
        conflict.write_text(
            "namespace Ice; [ExtendObjectType(OperationTypeNames.Mutation)] partial class Floe{}"
        )
        out = sync_report(conn, cfg, sync_repos(conn, cfg.repos))
        assert "conflicting partial roots" in out and not roots()
        assert "conflicting partial roots" in sync_report(conn, cfg, sync_repos(conn, cfg.repos))
        conflict.unlink()
        assert "conflicting partial roots" not in sync_report(conn, cfg, sync_repos(conn, cfg.repos))
        assert roots() == {"GetDrift"}
        marker.unlink()
        sync_repos(conn, cfg.repos)
        assert not roots()
        marker.write_text("server.AddType<Floe>();")
        sync_repos(conn, cfg.repos)
        assert not roots()
        marker.write_text("server.AddType<Sun.Floe>();")
        sync_repos(conn, cfg.repos)
        assert roots() == {"GetHeat"}


def test_floe_excluded_sources(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for path in ["Breeze.g.cs", "Plate.Designer.cs", "Tide.generated.cs", "Migrations/Snow.cs"]:
        file = tmp_path / "api" / path
        file.parent.mkdir(exist_ok=True)
        file.write_text("public record Frost(int Id);")
    (tmp_path / "api" / "Lake.cs").write_text("\ufeffpublic record Lake(int Key);")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in (True, False):
            out = sync_report(conn, cfg, sync_repos(conn, cfg.repos, full=full))
            assert "generated or migration C# files skipped=4" in out
            assert [
                (r[0]) for r in conn.execute("SELECT name FROM code_nodes WHERE name IN ('Lake','Frost')")
            ] == ["Lake"]


def test_full_sync_memory_stays_below_the_csharp_source_size(tmp_path: Path) -> None:
    workspace(tmp_path / "warm")
    workspace(tmp_path / "app")
    body = "".join(f"  total = total + Scale(total, {n}) * (total - {n});\n" for n in range(600))
    for i in range(400):
        source = f"class Drift{i} {{ private int Melt(int total) {{\n{body}  return total; }} }}"
        (tmp_path / f"app/api/Drift{i}.cs").write_text(source)
    parsed, peak = sync_peak(tmp_path / "app", tmp_path / "warm")
    # Holding only the raw text would already use this much. Held syntax trees use far more.
    assert parsed > 400 and peak < 400 * len(body)


@pytest.mark.parametrize("change", ["edited", "linked", "removed"])
def test_split_root_changed_before_its_second_read_is_detected(tmp_path: Path, change: str) -> None:
    sources = {
        "Mark.cs": b"[ExtendObjectType(OperationTypeNames.Query)] partial class Floe {}",
        "Read.cs": b"partial class Floe { public int GetDrift()=>1; }",
    }
    files = csharp.Sources(tmp_path, {})
    for name, data in sources.items():
        (tmp_path / name).write_bytes(data)
        files.add(name, blake3(data).hexdigest(), data)
    file = tmp_path / "Read.cs"
    if change == "edited":
        file.write_text("partial class Floe { public int GetGale()=>1; }")
    else:
        file.rename(tmp_path / "moved")
        if change == "linked":
            file.symlink_to("moved")
    with pytest.raises(store.MapChanged, match="Map inputs changed"):
        files.finish()
