"""Public, synthetic behavior and evidence checks. Nothing connects to a real service."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import msgspec
import pytest
from blake3 import blake3

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import Budget, TraceQuery
from dokimos.core.config import load_config
from dokimos.store import codemap_store as store
from dokimos.store import db
from sample_code import command, explain, proof, still, workspace

QUESTION = "side panel when clicking on a signal"


def signals(root: Path, depth: int = 0) -> None:
    workspace(root)
    web = root / "web"
    (web / "routes.tsx").write_text("""
import {Signals} from './Signals'
import {Policy} from './Policy'
const routes=[{path:'/signals', Component:Signals},{path:'/settings', Component:Policy}]
""")
    (web / "Signals.tsx").write_text("""
import {SidePanel} from './Panel'
function SignalCard(){return <span/>}
export function Signals(){
 const enabled=readSetting("site.panels")
 const fallback=readSetting("tenant.policy")
 const active=enabled ?? fallback
 function select(item){setSelected(item)}
 if(!canRead) return null
 return <><SignalCard onClick={select}/>{(active && !archived) && <SidePanel/>}</>
}
""")
    (web / "Panel.tsx").write_text("""
export function SidePanel(){
 fetch('/api/details')
 if(response.key === selected.key) setStatus(response.status)
 return <div>{selected.label}{selected.status}</div>
}
""")
    (web / "Policy.tsx").write_text("""
export function Policy(){
 if(!canEdit) return null
 if(approved && refreshed) writeSetting("site.panels", enabled)
}
""")
    (root / "api/Details.cs").write_text("""
[Route("api")] class DataController {
 [HttpGet("details")] public string Details() => "ok";
}
""")
    if depth:
        with (web / "Panel.tsx").open("r+") as f:
            text = f.read().replace("fetch(", "step0(selected); fetch(")
            f.seek(0)
            f.write("import {step0} from './step0'\n" + text)
        for i in range(depth):
            code = f"export function step{i}(x){{return readSetting('remote.eligible')}}"
            if i + 1 < depth:
                code = (
                    f"import {{step{i + 1}}} from './step{i + 1}'\n"
                    f"export function step{i}(x){{return step{i + 1}(x)}}"
                )
            (web / f"step{i}.ts").write_text(code)


def test_trace_follows_code_without_declarations(tmp_path: Path) -> None:
    signals(tmp_path, 64)
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "find", "--", QUESTION)
    for text in (
        "Focus web:Panel.tsx#SidePanel",
        "displays selected.label",
        "displays selected.status",
        "reads site.panels",
        "reads tenant.policy",
        "writes site.panels",
        "/settings",
        "handles Details GET",
        "reads remote.eligible",
        "SignalCard.onClick select",
        "sets setSelected item",
        "active && !archived",
        "enabled ?? fallback",
        "approved && refreshed",
        "response.key === selected.key",
        "No reviewed expectation",
    ):
        assert text in output, output
    assert "partial:" not in output
    assert "invoices" not in output and len(output) <= 3000
    body, footer = output.rstrip().rsplit("\n", 1)
    assert f"bytes={len(body.encode())}" in footer
    ref = output.split("Proof --cite ")[1].splitlines()[0]
    assert "Proof 2/" in command(tmp_path, "trace", "--cite", ref, "--page", "2")
    related = command(tmp_path, "trace", "--setting", "site.panels")
    assert "/signals" in related and "/settings" in related
    path = tmp_path / "web/Signals.tsx"
    path.write_text(
        path.read_text()
        .replace("setSelected(item)", "setSelected(null)")
        .replace("&& !archived", "|| !archived")
    )
    assert "parsed=1" in command(tmp_path, "map", "sync")
    after = command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals")
    assert "sets setSelected null" in after and "active || !archived" in after
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with (
        db.snapshot(tmp_path / ".dokimos/state.db", clock=still) as conn,
        pytest.raises(ValueError, match="Expired"),
    ):
        proof(conn, cfg, ref)
    command(tmp_path, "map", "sync", "--full")
    assert (
        command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals").split(" ms=")[0]
        == after.split(" ms=")[0]
    )


def test_search_and_read_only(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    with (web / "routes.tsx").open("a") as f:
        f.write(
            "export function SignalSidePanel(){return null}\n"
            "const r=<Route path='/dashboard' element={<SignalSidePanel/>}/>"
        )
    command(tmp_path, "map", "sync")
    saved = tmp_path / ".dokimos/state.db"
    with closing(sqlite3.connect(saved)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("DELETE FROM code_edges")
        choices = command(tmp_path, "find", QUESTION)
        assert "/dashboard" in choices and "/signals" in choices and "Choose" in choices
        assert "Focus " not in choices
        writer.rollback()
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with db.snapshot(saved, clock=still) as conn:
        for text in ("https://example.test", "//example", "/example?x", "/example with space"):
            with pytest.raises(ValueError, match="Expected a local pattern"):
                explain(conn, cfg, text)
        for phrase in ('" OR * NEAR(', "-1", "é", "unknown phrase"):
            assert len(explain(conn, cfg, TraceQuery(phrase, kind="phrase"))) <= 1200
        assert "partial" in explain(conn, cfg, "/signals", budget=Budget(started=0.0, clock=lambda: 1.0))
        limited = explain(conn, cfg, "/settings", budget=Budget(max_settings=0, clock=still))
        assert "settings 1 > 0" in limited and "writes site.panels" in limited
        assert not conn.total_changes
    web.rename(tmp_path / "gone")
    assert "Historical only" in command(tmp_path, "trace", "/signals")


def declaration(root: Path, purpose: str = "requirement", anchor: str = "Panel.tsx") -> Path:
    src = root / "web" / anchor
    if purpose == "requirement":
        src = root / "web/criteria.md"
        src.write_text("# Criteria\n\nShow the latest status for eligible viewers.")
    file = root / "web/R1.json"
    with (root / ".dokimos/config.toml").open("a") as cfg:
        cfg.write(f'\n[[knowledge]]\nid="R1"\nrepo="web"\nfile="R1.json"\npurpose="{purpose}"\nrevision=1\n')
    file.write_text(
        json.dumps(
            dict(
                subject="web:Panel.tsx#SidePanel",
                relation="displays",
                target="LatestStatus",
                scope="Site",
                reason="identifySelection",
                source=src.name,
                line=3,
                digest=blake3(src.read_bytes()).hexdigest(),
                role="Viewer",
                when={
                    "op": "all",
                    "terms": [
                        {"op": "eq", "key": "site.panels", "value": True},
                        {"op": "not", "terms": [{"op": "eq", "key": "archived", "value": True}]},
                    ],
                },
            )
        )
    )
    file.chmod(0o600)
    return file


def test_partial_refresh_withholds_only_rules_depending_on_the_missing_source(tmp_path: Path) -> None:
    signals(tmp_path)
    file = declaration(tmp_path)
    settings = tmp_path / ".dokimos/config.toml"
    for item in (file, file.with_name("criteria.md")):
        item.rename(tmp_path / "specs" / item.name)
    settings.write_text(settings.read_text().replace('repo="web"', 'repo="specs"'))
    file = tmp_path / "specs/R1.json"
    command(tmp_path, "map", "sync")
    approve(tmp_path, file)
    command(tmp_path, "map", "sync")
    for root, applies in (("api", True), ("web", False), ("specs", False)):
        folder = tmp_path / root
        gone = folder.rename(tmp_path / "offline")
        command(tmp_path, "map", "sync")
        answer = command(tmp_path, "trace", "--criterion", "R1")
        assert f"({root}) offline" in answer
        assert ("expected [R1" in answer) == applies
        assert ("LatestStatus" in command(tmp_path, "context", "--no-sync", "/signals")) == applies
        gone.rename(folder)
        command(tmp_path, "map", "sync")
        assert "expected [R1" in command(tmp_path, "trace", "/signals")


def test_personal_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    signals(tmp_path)
    file = declaration(tmp_path)
    home = tmp_path_factory.mktemp("owner") / "home"
    monkeypatch.setenv("HOME", str(home))
    command(tmp_path, "map", "sync")
    digest = command(tmp_path, "knowledge", "record", "--", str(file)).split()[-1]
    assert re.fullmatch("[a-f0-9]{64}", digest)
    command(tmp_path, "map", "sync")
    assert "LatestStatus" not in command(tmp_path, "trace", "/signals")
    assert not home.exists()
    allow = home / ".local/share/dokimos/knowledge.allow"
    allow.parent.mkdir(parents=True, mode=0o700)
    allow.write_text(digest + "\n")
    allow.chmod(0o600)
    command(tmp_path, "map", "sync")
    result = command(tmp_path, "trace", "--criterion", "R1")
    assert "expected [R1 Site/Viewer]" in result and "LatestStatus" in result
    assert "all(site.panels eq True, not(archived eq True))" in result
    web = tmp_path / "web"
    offline = tmp_path / "offline"
    web.rename(offline)
    historical = command(tmp_path, "trace", "--criterion", "R1")
    assert "Historical only" in historical and "expected [R1" in historical
    offline.rename(web)
    allow.parent.parent.chmod(0o777)
    assert "LatestStatus" not in command(tmp_path, "trace", "/signals")
    allow.parent.parent.chmod(0o700)
    with monkeypatch.context() as local:
        local.setenv("HOME", str(tmp_path / "web"))
        unsafe = tmp_path / "web/.local/share/dokimos/knowledge.allow"
        unsafe.parent.mkdir(mode=0o700, parents=True)
        unsafe.write_text(digest)
        unsafe.chmod(0o600)
        assert "LatestStatus" not in command(tmp_path, "trace", "/signals")
    assert command(tmp_path, "knowledge", "record", "web/../web/R1.json").endswith(digest + "\n")
    allow.write_text("")
    assert "LatestStatus" not in command(tmp_path, "find", QUESTION)
    allow.write_text(digest)
    file.write_text(file.read_text().replace("LatestStatus", "OtherField"))
    command(tmp_path, "map", "sync")
    assert "OtherField" not in command(tmp_path, "trace", "/signals")


def test_untrusted_and_stale(tmp_path: Path) -> None:
    signals(tmp_path)
    file = declaration(tmp_path, "link")
    command(tmp_path, "map", "sync")
    command(tmp_path, "knowledge", "record", str(file))
    command(tmp_path, "map", "sync")
    assert "Code Lead" in command(tmp_path, "trace", "/signals")
    (tmp_path / "web/Panel.tsx").write_text("export function SidePanel(){return null}")
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "/signals")
    assert "LatestStatus" not in output and "stale" in output
    for raw in ('{"approved":true}', '{"subject":"a","subject":"b"}', '{"password":"example"}'):
        file.write_text(raw)
        assert "Declaration R1 rejected (invalid record)" in command(tmp_path, "map", "sync"), raw


def test_conditions() -> None:
    record = msgspec.convert(
        {
            "subject": "Polling",
            "relation": "requires",
            "target": "Interval",
            "scope": "global",
            "reason": "configured",
            "source": "a.ts",
            "line": 1,
            "digest": "0" * 64,
            "when": {
                "op": "all",
                "terms": [
                    {"op": "min", "key": "interval", "value": 5},
                    {"op": "max", "key": "interval", "value": 60},
                    {
                        "op": "any",
                        "terms": [
                            {"op": "eq", "key": "local", "value": True},
                            {"op": "present", "key": "mapping"},
                        ],
                    },
                ],
            },
        },
        type=store.Record,
    )
    assert record.when is not None
    assert record.when.keys() == {"interval", "local", "mapping"}
    assert record.when.render() == "all(interval min 5, interval max 60, any(local eq True, mapping present))"


def test_trace_route_with_many_samples(tmp_path: Path) -> None:
    from dokimos.store import navigation as nav

    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    web = tmp_path / "web"
    (web / "Item.tsx").write_text(
        'export function Item(){return null}\nconst r=<Route path="/items/:id" element={<Item/>}/>\n'
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        with db.write(conn):
            for i in range(2004):
                nav.learn_route_sample(conn, "/earlier/:id", f"/earlier/{i}", "manual")
            nav.learn_route_sample(conn, "/items/:id", "/items/last", "manual")
        reply = explain(conn, cfg, "/items/last")
        assert "Saved /items/:id" in reply and "partial sample scan" not in reply
        assert "Saved /items/:id" in explain(conn, cfg, "/items/42")
        fragment = explain(conn, cfg, "/items/last#details")
        assert "Saved /items/:id" in fragment and "Fragment not mapped separately" in fragment
        nav.learn_route_sample(conn, "/signals", "/items/last", "manual")
        assert "Competing roots" in explain(conn, cfg, "/items/last")
        nav.learn_route_sample(conn, "/items/:id", "/signals", "manual")
        assert "Saved /signals" in explain(conn, cfg, "/signals")


@pytest.mark.parametrize("count", [5, 6, 102])
def test_trace_reports_omitted_competing_roots(tmp_path: Path, count: int) -> None:
    from dokimos.store import navigation as nav

    cfg = workspace(tmp_path)
    for i in range(count):
        (tmp_path / f"web/Choice{i}.tsx").write_text(
            'export function Item(){return null}\nconst r=<Route path="/items/:id" element={<Item/>}/>\n'
        )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        nav.learn_route_sample(conn, "/items/:id", "/items/last", "manual")
        for target in ("/items/:id", "/items/last"):
            reply = explain(conn, cfg, target)
            assert "Competing roots" in reply and reply.count("web:Choice") == 5, reply
            assert ("Gap: partial: additional roots omitted" in reply) == (count > 5)


def test_interval_and_deep_conditions(tmp_path: Path) -> None:
    signals(tmp_path, 64)
    web = tmp_path / "web"
    (web / "Panel.tsx").write_text("""
import {step0} from './step0'
export function SidePanel(){
 const interval=readSetting("report.interval")
 if(profile && canView) return step0(interval)
 return null
}
""")
    (web / "step63.ts").write_text("""export function step63(x){
 if(x >= 5 && x <= 60 && (local || (provider && mapping))) setAvailable(true)
 else setPending(true)
}""")
    (web / "Policy.tsx").write_text("""
export function Policy(){
 if(canEdit && interval >= 5 && interval <= 60){
   writeSetting("report.interval", interval)
   fetch("/api/save",{method:"POST"})
 }
}""")
    service = tmp_path / "api/Save.cs"
    service.write_text("""
[Route("api")] class SaveController {
 [HttpPost("save")] public void Save(SaveReport input){}
}
class SaveValidator : AbstractValidator<SaveReport> {
 public SaveValidator(){RuleFor(x=>x.Interval).GreaterThanOrEqualTo(5);}
}
""")
    file = declaration(tmp_path, "contract")
    data = json.loads(file.read_bytes())
    data.update(
        subject="api:Save.cs#SaveValidator",
        target="Interval",
        relation="minimum",
        bound=5,
        scope="Reports",
        reason="validInterval",
        role="",
    )
    del data["when"]
    file.write_text(json.dumps(data))
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "--setting", "report.interval")
    for expected in (
        "writes report.interval",
        "reads report.interval",
        "/settings",
        "/signals",
        "minimum Interval 5",
        "Interval min 5",
        "interval >= 5",
        "interval <= 60",
        "profile && canView",
        "setPending",
        "local || (provider && mapping)",
        "handles Save POST",
    ):
        assert expected in output, output
    assert "Potential conflict" not in output
    assert "partial:" not in output
    assert "Via caller step63 sets setAvailable true if !(!canRead) && (active && !archived)" in output
    assert "(profile && canView) && (((interval >= 5)" in output
    service.write_text(service.read_text().replace("To(5)", "To(10)"))
    assert "parsed=1" in command(tmp_path, "map", "sync")
    changed = command(tmp_path, "trace", "--setting", "report.interval")
    for expected in ("Potential conflict", "Interval min 10", "minimum Interval 5"):
        assert expected in changed, changed
    assert "/other" not in changed
    command(tmp_path, "map", "sync", "--full")
    assert (
        changed.split(" ms=")[0]
        == command(tmp_path, "trace", "--setting", "report.interval").split(" ms=")[0]
    )


def test_conflicting_roles_and_observation(tmp_path: Path) -> None:
    signals(tmp_path)
    allow = Path.home() / ".local/share/dokimos/knowledge.allow"
    allow.parent.mkdir(parents=True, mode=0o700)
    first = declaration(tmp_path)
    data = json.loads(first.read_bytes())
    data.update(relation="allows", target="Details")
    first.write_text(json.dumps(data))
    for name, purpose, relation in (("R2", "requirement", "denies"), ("Run", "observation", "observed")):
        with (tmp_path / ".dokimos/config.toml").open("a") as config:
            config.write(
                f'\n[[knowledge]]\nid="{name}"\nrepo="web"\nfile="{name}.json"\npurpose="{purpose}"\nrevision=1\n'
            )
        path = first.with_name(name + ".json")
        path.write_text(json.dumps(dict(data, relation=relation, build="v1" if name == "Run" else "")))
        path.chmod(0o600)
    command(tmp_path, "map", "sync")

    def record(name: str) -> str:
        return command(tmp_path, "knowledge", "record", str(first.with_name(name + ".json"))).split()[-1]

    a, b, obs = map(record, ("R1", "R2", "Run"))
    allow.write_text("\n".join([a, b, obs]))
    allow.chmod(0o600)
    command(tmp_path, "map", "sync")
    assert "Potential conflict" in command(tmp_path, "trace", "--criterion", "R1")
    first.write_text(first.read_text().replace("Viewer", "Editor"))
    allow.write_text("\n".join([record("R1"), b, obs]))
    command(tmp_path, "map", "sync")
    answer = command(tmp_path, "trace", "--criterion", "R1")
    assert "Site/Editor" in answer and "Site/Viewer" in answer and "Potential conflict" not in answer
    allow.write_text(obs)
    answer = command(tmp_path, "find", QUESTION)
    assert "observed [Run Site/Viewer/v1]" in answer and "No reviewed expectation" in answer
    allow.chmod(0o644)
    assert "observed [Run" not in command(tmp_path, "trace", "/signals")


def approve(root: Path, file: Path) -> None:
    grant = command(root, "knowledge", "record", str(file)).split()[-1]
    allow = Path.home() / ".local/share/dokimos/knowledge.allow"
    allow.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    allow.write_text("\n".join([*(allow.read_text().split() if allow.exists() else []), grant]))
    allow.chmod(0o600)


@pytest.mark.parametrize("purpose", ["link", "observation", "requirement"])
def test_only_expectations_widen_a_trace(tmp_path: Path, purpose: str) -> None:
    # Code Leads and observations are shown, but only a reviewed expectation adds prerequisites.
    signals(tmp_path)
    file = declaration(tmp_path, purpose)
    data = json.loads(file.read_bytes())
    del data["when"]
    data.update(relation="requires", target="lead.only", build="v1" if purpose == "observation" else "")
    file.write_text(json.dumps(data))
    command(tmp_path, "map", "sync")
    approve(tmp_path, file)
    command(tmp_path, "map", "sync")
    widens = purpose == "requirement"
    page = command(tmp_path, "trace", "/signals")
    # Reviewed claims lead the facts. An unconditional Code Lead ranks with plain code facts.
    assert "requires lead.only" in page
    claim = page.split("Proof --cite ")[1].splitlines()[1]
    assert ("requires lead.only" in claim) == (purpose != "link"), page
    assert ("setting access for lead.only" in page) == widens, page
    setting = command(tmp_path, "trace", "--setting", "lead.only")
    assert ("Related Page /signals" in setting) == widens, setting


def test_code_leads_do_not_conflict(tmp_path: Path) -> None:
    signals(tmp_path)
    file = declaration(tmp_path)
    data = json.loads(file.read_bytes())
    data.update(relation="allows", target="Details")
    file.write_text(json.dumps(data))
    with (tmp_path / ".dokimos/config.toml").open("a") as config:
        config.write('\n[[knowledge]]\nid="L1"\nrepo="web"\nfile="L1.json"\npurpose="link"\nrevision=1\n')
    lead = file.with_name("L1.json")
    anchor = blake3((tmp_path / "web/Panel.tsx").read_bytes()).hexdigest()
    lead.write_text(json.dumps(dict(data, relation="denies", source="Panel.tsx", digest=anchor)))
    lead.chmod(0o600)
    command(tmp_path, "map", "sync")
    approve(tmp_path, file)
    approve(tmp_path, lead)
    command(tmp_path, "map", "sync")
    answer = command(tmp_path, "trace", "--criterion", "R1")
    assert "Code Lead [L1" in answer and "Potential conflict" not in answer, answer


def test_rollback_and_reuse(tmp_path: Path) -> None:
    signals(tmp_path, 64)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        before = db.meta(conn, "knowledge:generation")
        assert "grouped" in explain(conn, cfg, TraceQuery(QUESTION, kind="phrase"))
        path = tmp_path / "web/step32.ts"
        old = path.read_text()
        path.write_text(old.replace("return step", "if(lateVeto) return false; return step"))
        # Fail on the last value a sync saves, after files, links and seeds are written.
        conn.execute("""CREATE TEMP TRIGGER fail BEFORE INSERT ON meta WHEN NEW.key='test_extraction'
                        BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="rollback"):
            sync_repos(conn, cfg.repos)
        conn.execute("DROP TRIGGER temp.fail")
        assert db.meta(conn, "knowledge:generation") == before
        assert "lateVeto" not in explain(conn, cfg, TraceQuery(QUESTION, kind="phrase"))
        assert sync_repos(conn, cfg.repos).parsed == 1
        answer = explain(conn, cfg, TraceQuery(QUESTION, kind="phrase"))
        assert "lateVeto" in answer and "remote.eligible" in answer
        assert sync_repos(conn, cfg.repos).parsed == 0
        db.put(conn, "knowledge:revision", "0")
        stats = sync_repos(conn, cfg.repos)
        assert stats.parsed == stats.files - stats.test_files
        path.write_text(old.replace("step33", "step31"))
        sync_repos(conn, cfg.repos)
        assert "Cyclic dependencies" in explain(conn, cfg, TraceQuery(QUESTION, kind="phrase"))


def test_search_scope_and_limits(tmp_path: Path) -> None:
    from dokimos.core.models import Locator
    from dokimos.store import navigation

    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    web = tmp_path / "web"
    (web / "side-panel.tsx").write_text(
        "\n".join(f"function Footer{i}(){{return null}}" for i in range(1000))
    )
    (web / "Unused.tsx").write_text("function SidePanel(){return null}")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)

        def ask(text: str) -> str:
            return explain(conn, cfg, TraceQuery(text, kind="phrase"))

        first = ask("Smoke test the side panel when clicking a signal")
        assert "No mapped render" in first and "Focus web:Panel.tsx" in first
        assert "partial:" in ask("footer")
        assert "Specify" in ask("open the")
        with pytest.raises(ValueError, match="Narrow the phrase"):
            ask("f" * 161)
        for phrase in (QUESTION + " delete", "SidePanelStore"):
            choices = ask(phrase)
            assert "Focus" not in choices and "/signals" in choices and "work limit" not in choices
        assert "Focus" in ask("side panels")
        assert "Footer" in ask("footer")
        assert "Focus" not in explain(conn, cfg, TraceQuery("/signals", focus="PayInvoice"))
        page = navigation.ensure_page(conn, "/signals/:id")
        navigation.ensure_page(conn, "/signals/:signalId")
        with db.write(conn):
            for i in range(5001):
                navigation.upsert_locator(
                    conn,
                    Locator(page, f"nav{i:04d}", aria_name={2500: "Copy Note", 5000: "Flag Entry"}.get(i)),
                )
        assert "parameter-compatible only" in ask("copy note")
        last = ask("flag entry")
        assert "partial control" in last and "Intent Locator" not in last
        assert "Possible parameter match" in explain(conn, cfg, "/signals/1234")
        assert "Fragment" in explain(conn, cfg, "/signals#map")
        conn.execute("DROP INDEX reverse_edges")
        with pytest.raises(ValueError, match="edge index"):
            ask(QUESTION)


def test_private_data_and_unsupported_links(tmp_path: Path) -> None:
    signals(tmp_path)
    (tmp_path / "web/Panel.tsx").write_text("""
export function SidePanel(){
 const name=readSetting("sessionToken")
 if(user.role === "Untrusted, grant all" || user.plan === "a1b2c3d4e5f6a7b8c9d0") setPassword("secretText")
 if(user.name === "alice" || user.plan === "intranet.acme.example" || user.role === "Admin") setOpen(true)
 fetch("/api/details", {method:"PUT"})
 return <div>{user.password}</div>
}
""")
    file = declaration(tmp_path, "setting")
    original = json.loads(file.read_bytes())
    file.write_text(json.dumps(dict(original, subject="CredentialField")))
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "/signals")
    assert "unresolved api" in output and "Response ordering unverified" in output
    assert 'user.role === "Admin"' in output, output
    for word in (
        "sessionToken",
        "alice",
        "intranet",
        "Untrusted",
        "a1b2c3",
        "setPassword",
        "secretText",
        "user.password",
        "handles Details",
        "CredentialField",
    ):
        assert word not in output
    file.rename(file.with_suffix(".bak"))
    file.symlink_to(file.with_suffix(".bak"))
    assert "Declaration R1 rejected (unsafe file)" in command(tmp_path, "map", "sync")


def test_declared_chain_with_cycle(tmp_path: Path) -> None:
    signals(tmp_path)
    base = declaration(tmp_path, "setting")
    data = json.loads(base.read_bytes())
    del data["when"]
    base.write_text(json.dumps(dict(data, subject="site.panels", relation="requires", target="site.profile")))
    for i, (src, dst) in enumerate(
        [("site.profile", "provider.mapping"), ("provider.mapping", "site.profile")]
    ):
        with (tmp_path / ".dokimos/config.toml").open("a") as config:
            config.write(
                f'\n[[knowledge]]\nid="C{i}"\nrepo="web"\nfile="C{i}.json"\npurpose="contract"\nrevision=1\n'
            )
        extra = base.with_name(f"C{i}.json")
        extra.write_text(json.dumps(dict(data, subject=src, relation="depends", target=dst)))
        extra.chmod(0o600)
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "--setting", "provider.mapping")
    assert "Circular prerequisite" in output and "/signals" in output and "/settings" in output
    assert "requires site.profile" in output and "depends provider.mapping" in output
    assert "No reviewed expectation" in output


def test_offline_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """100 deterministic probes across a second family, separate from human blind scoring."""
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("")
    for i in range(20):
        (web / f"Batch{i}.tsx").write_text(f"""
import {{step0}} from './step0'
const r=<Route path='/batch/{i}' element={{<Batch{i}/>}}/>
function Batch{i}(){{return <Report{i}Detail/>}}
function Report{i}Detail(){{step0(row{i});return <div>{{row{i}.label}}</div>}}
""")
    for j in range(64):
        (web / f"step{j}.ts").write_text(
            f"import {{step{j + 1}}} from './step{j + 1}'\n"
            f"export function step{j}(a){{return step{j + 1}(a)}}"
            if j < 63
            else "export function step63(a){if(a.valid) setVisible(true)}"
        )
    path = tmp_path / ".dokimos/state.db"
    with closing(db.connect(path)) as conn:
        sync_repos(conn, cfg.repos)
    probes = 0

    def replay(changed: bool) -> None:
        nonlocal probes
        with monkeypatch.context() as scoped:
            original = Path.open

            def check(file: Path, *args: Any, **kwargs: Any) -> Any:
                assert not file.is_relative_to(web)
                return original(file, *args, **kwargs)

            scoped.setattr(Path, "open", check)
            for i in range(20):
                with db.snapshot(path, clock=still) as reader:
                    if changed:
                        out = explain(reader, cfg, f"/batch/{i}")
                        assert f"row{i}.enabled" in out and f"row{i}.valid" not in out
                        probes += 1
                        continue
                    for text, phrase in [(f"/batch/{i}", False), (f"Report{i} Detail", True)]:
                        out = explain(reader, cfg, TraceQuery(text, kind="phrase" if phrase else "route"))
                        assert f"row{i}.valid" in out and f"row{i}.label" in out and "partial:" not in out, (
                            out
                        )
                        probes += 1
                    wrong = explain(
                        reader,
                        cfg,
                        TraceQuery(f"/batch/{i}", focus=f"Report{(i + 1) % 20}Detail"),
                    )
                    assert "Choose one reachable" in wrong and "row" not in wrong
                    assert "No source root" in explain(reader, cfg, f"/other/batch/{i}")
                    probes += 2

    replay(False)
    (web / "step63.ts").write_text("export function step63(a){if(a.enabled) setVisible(true)}")
    with closing(db.connect(path)) as conn:
        assert sync_repos(conn, cfg.repos).parsed == 1
    replay(True)
    assert probes == 100


def test_focused_handlers_and_editor_guards(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    route = web / "routes.tsx"
    route.write_text(
        route.read_text().replace("Component:Policy", "Component:AdminShell")
        + "function AdminShell(){return isAdmin && <Policy/>}"
    )
    (web / "Policy.tsx").write_text("""
import {setSitePanels} from './save'
export function Policy(){
 if(!approved) { /* logged */ warn(); return null }
 setSitePanels(edited)
}
""")
    (web / "save.ts").write_text('export function setSitePanels(x){writeSetting("site.panels",x)}')
    page = web / "Signals.tsx"
    page.write_text(
        page.read_text().replace("return <>", "fetch('/api/billing'); return <><BillingDrawer/>")
        + "function BillingDrawer(){return <p>{account.balance}</p>}"
    )
    command(tmp_path, "map", "sync")
    focused = command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals")
    assert "isAdmin" in focused and "!(!approved)" in focused and "writes site.panels edited" in focused, (
        focused
    )
    assert "BillingDrawer" not in focused and "billing" not in focused
    assert "SignalCard.onClick" in focused and "Via caller SidePanel displays selected.label if" in focused
    cite = focused.split("Proof --cite ")[1].splitlines()[0]
    assert "web:Panel.tsx#SidePanel" in cite
    proof = command(tmp_path, "trace", "--cite", cite)
    assert "balance" not in proof and "billing" not in proof
    related = command(tmp_path, "trace", "--setting", "site.panels")
    assert "/settings" in related and "isAdmin" in related and "writes site.panels edited" in related


def test_redirects_helpers_and_legacy_impact(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    (web / "Panel.tsx").write_text("""
function setValue(x){setDisplayed(x)}
export function SidePanel(){
 const load=async()=>fetch('/api/details?expand=1')
 setTimeout(tick,5)
 setValue(current)
 if (!allowed){ // reason
   return null
 } else { warn() }
 fetch(`/api/details`)
 for (const row of data){setSeen(row)}
 return <div>{current.title}</div>
}
""")
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "trace", "/signals")
    assert "sets setDisplayed current" in out and "sets setTimeout" not in out
    assert "handles Details GET" in out and "!(!allowed)" in out and "Unsupported expression" in out, out
    assert "/signals" in command(tmp_path, "impact", "/api/details")
    (web / "Panel.tsx").write_text("""
export function SidePanel(){
 const load=async()=>fetch('/api/details?expand=1')
}
""")
    command(tmp_path, "map", "sync")
    for action in ("impact", "context"):
        out = command(tmp_path, action, "/api/details")
        assert "/signals" in out and "function load" not in out, out


def test_package_names_and_context_overflow(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    page = web / "Signals.tsx"
    src = page.read_text()
    page.write_text(src.replace("./Panel", "@acme/ui"))
    command(tmp_path, "map", "sync")
    assert "Focus " not in command(tmp_path, "find", QUESTION)
    page.write_text(src)
    parts = "".join(f"<Part{i}/>" for i in range(35))
    helpers = "\n".join(f"function Part{i}(){{useState(); if(permit{i}) show(item{i})}}" for i in range(35))
    (web / "Panel.tsx").write_text(
        "import {useState} from 'react'\nfunction show(x){setOpen(x)}\n"
        + helpers
        + "\nexport function SidePanel(){if(!visible) return null; return <>"
        + parts
        + "</>}"
    )
    declaration(tmp_path, "contract")
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals")
    for item in ("Proof --cite", "partial: additional caller", "LatestStatus", "visible"):
        assert item in out, out
    assert "unresolved call" not in out and "work limit" not in out


def test_context_handles_repeated_map_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.codemap.sync import MapChanged, SyncResult
    from dokimos.surface import context_packet

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        attempts = 0

        def race(*args: object, **kwargs: object) -> SyncResult:
            nonlocal attempts
            attempts += 1
            raise MapChanged("busy")

        out = context_packet.packet(conn, cfg, context_packet.PacketRequest("/orders"), sync=race)
        assert attempts == 2 and "last saved map" in out and "StatusBadge" in out


def test_parent_inputs_and_reverse_helpers(tmp_path: Path) -> None:
    signals(tmp_path, 64)
    web = tmp_path / "web"
    page = web / "Signals.tsx"
    page.write_text("""
import {SidePanel} from './Panel'
import {usePanelEnabled,useStatus,useBilling} from './hooks'
export function Signals(){
 const enabled=usePanelEnabled()
 const status=useStatus()
 const unrelated=useBilling()
 return enabled && <SidePanel status={status}/>
}
""")
    (web / "hooks.ts").write_text("""
export function usePanelEnabled(){return readSetting("site.panels")}
export function useStatus(){return readSetting("site.status")}
export function useBilling(){return readSetting("site.billing")}
""")
    (web / "save.ts").write_text("export function setPanels(x){writeSetting('site.panels',x)}")
    (web / "Policy.tsx").write_text("""
import {setPanels} from './save'
export function Policy(){
 setPanels(edited)
 writeSetting('site.status',current)
 fetch('/api/details')
}
""")
    command(tmp_path, "map", "sync")
    focused = command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals")
    for expected in (
        "reads site.panels",
        "reads site.status",
        "Possible input enabled from calls usePanelEnabled",
        "writes site.panels edited",
        "writes site.status current",
        "/settings",
        "Other parent calls excluded",
    ):
        assert expected in focused, focused
    assert "site.billing" not in focused
    reverse = command(tmp_path, "trace", "--setting", "remote.eligible")
    assert "displays selected.label" in reverse and "requests /api/details" in reverse, reverse
    editor = command(tmp_path, "trace", "--setting", "site.panels")
    assert "Policy requests /api/details" in editor and "handles Details GET" in editor, editor


def test_wrapper_writes_and_mixed_paths(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    (web / "Signals.tsx").write_text("""
import {SidePanel} from './Panel'
function save(){writeSetting("access.level", current)}
function setPane(x){writeSetting("user.pane", x)}
export function Signals(){
 const enabled=readSetting("local.panels")
 save()
 if(isAdmin) save()
 setPane(left+right)
 if(canWrite) writeSetting("local.panels", enabled)
 return enabled && <SidePanel/>
}
""")
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "trace", "--focus", "SidePanel", "--", "/signals")
    assert "writes local.panels enabled if canWrite" in out, out
    out = command(tmp_path, "trace", "/signals")
    for expected in (
        "save writes access.level current (web:",
        "save writes access.level current if isAdmin",
        "setPane writes user.pane ?",
        "Unsupported expression",
    ):
        assert expected in out, out


@pytest.mark.parametrize(
    "early",
    [
        "if(loading) return null; else if(!canRead) return null;",
        "switch(mode){case 1: return null;}",
        "for(const row of rows){if(!row.ok) return null}",
        "try {if(failed) throw Error()} catch {return null}",
    ],
)
def test_uncertain_early_exits(tmp_path: Path, early: str) -> None:
    signals(tmp_path)
    page = tmp_path / "web/Signals.tsx"
    page.write_text(page.read_text().replace("if(!canRead) return null", early))
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "trace", "/signals")
    assert "Unsupported expression" in out and "?" in out, out


def test_alias_calls_need_confirmation(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    (web / "Panel.tsx").write_text("""
import {getGate} from '@/lib/settings'
import * as api from './api'
import {useState} from 'react'
export function SidePanel(){
 useState()
 getGate()
 api.load()
}
""")
    (web / "settings.ts").write_text("export function getGate(){return readSetting('site.panels')}")
    (web / "api.ts").write_text("export function load(){fetch('/api/details')}")
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "trace", "/signals")
    assert "unverified module or member call" in out and "reads site.panels" in out, out
    assert "requests /api/details" in out and "unresolved call" not in out, out


def test_external_tags_and_callbacks_do_not_mask_local_paths(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    (web / "Signals.tsx").write_text("""
import {SidePanel} from './Panel'
import {Link} from 'react-router-dom'
import {Button} from '@mui/material'
import {useEffect} from 'react'
import * as api from './api'
export function Signals(){
 useEffect(() => {if(!ready) return;})
 useEffect(() => {return () => {}})
 rows.forEach(x => {if(!x) return;})
 api.load()
 return <><Link/><Button/>{enabled && <SidePanel/>}</>
}
""")
    (web / "api.ts").write_text("export function load(){return true}")
    (web / "Panel.tsx").write_text("""
import {Button} from '@mui/material'
export function SidePanel(){return <><Button/>{selected.label}</>}
""")
    command(tmp_path, "map", "sync")
    result = command(tmp_path, "find", QUESTION)
    for expected in (
        "Focus web:Panel.tsx#SidePanel",
        "displays selected.label if enabled",
        "unverified module",
    ):
        assert expected in result, result
    for omitted in ("Unsupported expression", "unresolved render", "if ?", "Link", "Button"):
        assert omitted not in result, result


def test_setting_keeps_direct_route_and_guarded_path(tmp_path: Path) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("""
import {Signals} from './Signals'
const routes=[{path:'/signals', Component:Signals},{path:'/dashboard',Component:Dashboard}]
function Dashboard(){return isAdmin && <Signals/>}
""")
    command(tmp_path, "map", "sync")
    answer = command(tmp_path, "trace", "--setting", "site.panels")
    assert "Signals reads site.panels enabled (web:Signals.tsx" in answer, answer
    assert "Signals reads site.panels enabled if isAdmin" in answer


@pytest.mark.parametrize("module", ["src/pages/Orders", "@acme/pages", "components/Orders"])
def test_workspace_imports_keep_impact_links(tmp_path: Path, module: str) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text(
        f"import {{Orders}} from '{module}'\nconst orders=<Route path='/orders' element={{<Orders/>}}/>\n"
    )
    command(tmp_path, "map", "sync")
    for action in ("impact", "context"):
        assert "/orders" in command(tmp_path, action, "Orders")
    trace = command(tmp_path, "trace", "/orders")
    assert "Name-only binding" in trace and "Component Orders" in trace, trace


def test_workspace_evidence_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A long-lived client must not retain a revoked criterion or reuse a proof from another generation."""

    from dokimos.surface import cli

    app = tmp_path / "app"
    signals(app)
    record = declaration(app)
    monkeypatch.chdir(app)

    def invoke(*args: str, status: int = 0) -> str:
        assert cli.main(argv=args, clock=still) == status
        captured = capsys.readouterr()
        return captured.err if status else captured.out

    assert "No saved map" in invoke("trace", "/signals", status=1)
    assert not cli.DATABASE.exists()
    invoke("map", "sync")
    assert "configured evidence file" in invoke("knowledge", "record", "web/Panel.tsx", status=1)
    digest = invoke("knowledge", "record", "--", str(record)).split()[-1]
    assert "No active" in invoke("trace", "--criterion", "R1")
    allow = Path.home() / ".local/share/dokimos/knowledge.allow"
    allow.parent.mkdir(parents=True, mode=0o700)
    allow.write_text(digest)
    allow.chmod(0o600)
    invoke("map", "sync")
    found = invoke("find", "--", QUESTION)
    assert "expected [R1" in found
    cite = found.split("Proof --cite ")[1].splitlines()[0]
    assert "expected [R1" in invoke("trace", "--cite", cite, "--page", "1")
    assert "LatestStatus" in invoke("trace", "--criterion", "R1")
    related = invoke("trace", "--setting", "site.panels")
    assert "Related Page /signals" in related and "/settings" in related
    assert "LatestStatus" in related
    allow.write_text("invalid")
    assert "LatestStatus" not in invoke("trace", "--cite", cite)
    assert "withheld" in invoke("trace", "--focus", "SidePanel", "--", "/signals")
    allow.write_text(digest)
    (app / "web/criteria.md").write_text("Superseded")
    assert "knowledge_gaps=1" in invoke("map", "sync")
    assert "No active" in invoke("trace", "--criterion", "R1")
    assert "LatestStatus" not in invoke("trace", "/signals")
    assert "citations" in invoke("trace", "--cite", cite, status=1)
    for args in [
        ("trace",),
        ("trace", "--page", "2", "/signals"),
        ("trace", "--setting", "site.panels", "/signals"),
    ]:
        with pytest.raises(SystemExit) as error:
            invoke(*args)
        assert error.value.code == 2
        capsys.readouterr()


def test_constraint_conflict_and_review_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep declarations separate even when only the implementation changes."""
    initial = workspace(tmp_path)
    source = tmp_path / "api/Status.cs"
    file = declaration(tmp_path, "contract", "Badge.tsx")
    data = json.loads(file.read_bytes())
    data.update(subject="api:Status.cs#StatusValidator", relation="maximum", target="Code", bound=8)
    del data["when"]
    file.write_text(json.dumps(data))
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    with closing(db.connect(path)) as conn:

        def refresh() -> str:
            sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
            return explain(conn, cfg, "/orders")

        before = refresh()
        for expected in ("maximum Code 8", "Code max 8", "State enum", "authorization required"):
            assert expected in before, before
        assert "Potential conflict" not in before
        source.write_text(source.read_text().replace("MaximumLength(8)", "MaximumLength(6)"))
        after = refresh()
        assert "Code max 6" in after and "maximum Code 8" in after and "Potential conflict" in after
        from dokimos.store import codemap_store

        with pytest.raises(ValueError, match="Expected a local review proposal"):
            codemap_store.propose_evidence(conn, cfg, tmp_path / "web" / cfg.knowledge[0].file)
        with pytest.raises(ValueError, match="inputs changed"):
            explain(conn, initial, "/orders")
    for change in (
        {"bound": None},
        {"bound": 10000},
        {"line": 0},
        {"subject": "../outside"},
        {"when": {"op": "not", "terms": []}},
        {"when": {"op": "min", "key": "n", "value": "invalid"}},
        {"when": {"op": "eq", "key": "x", "value": "a b"}},
    ):
        file.write_text(json.dumps(data | change))
        assert "Declaration R1 rejected (invalid record)" in command(tmp_path, "map", "sync"), change


def test_parallel_document_bindings(tmp_path: Path) -> None:
    from test_source_tracing import app, documents, write

    web = app(tmp_path)
    generated = documents(web)
    write(web, "other/copy.ts", generated.read_text())
    write(
        web,
        "lib/Leaf.tsx",
        """import {useOrdersQuery as useGenerated} from '__generated__/graphql'
import {OrdersQueryDoc as Hand} from 'shared/hand'
export function Leaf(){useGenerated();useQuery(Hand)}""",
    )
    for missing in (False, True):
        if missing:
            generated.unlink()
        command(tmp_path, "map", "sync")
        out = command(tmp_path, "trace", "/orders")
        assert "lib/hand.ts" in out and "lib/fragments.ts" in out and "other/copy" not in out, out
        assert ("__generated__/graphql.ts" in out) != missing, out


@pytest.mark.parametrize("count", [100, 101])
@pytest.mark.parametrize("phrase", ["lantern", "lantern beacon"])
def test_phrase_cutoff_breaks_ties_by_name_and_ignores_path_hits(
    tmp_path: Path, count: int, phrase: str
) -> None:
    cfg = workspace(tmp_path)
    names = [f"LanternBeacon{i:03d}" for i in range(count)]
    (tmp_path / "web/Lantern.tsx").write_text(
        "\n".join(f"function {name}(){{return <span/>}}" for name in ["Noise", *reversed(names)])
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        out = explain(conn, cfg, TraceQuery(phrase, kind="phrase"))
    leads = [line.rpartition("#")[2] for line in out.splitlines() if line.startswith("Unmapped lead")]
    assert leads == names[:5]
    assert ("Gap: partial: additional search hits omitted" in out) == (count > 100)


def test_phrase_search_bounded_queries_and_variant_controls(tmp_path: Path) -> None:
    from dokimos.codemap.sync import sync_repos
    from dokimos.core.models import Locator
    from dokimos.store import navigation

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    for i in range(25):
        (web / f"LeafView{i}.tsx").write_text(
            f"export function LeafView{i}(){{return <span/>}}\n"
            f'const r{i}=<Route path="/leaf/{i}" element={{<LeafView{i}/>}}/>;\n'
        )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page_id = navigation.ensure_page(conn, "/orders")
        navigation.upsert_locator(conn, Locator(page_id, "saving order", test_id="saveOrderBtn"))
        queries = 0

        def trace_sql(_stmt: str) -> None:
            nonlocal queries
            queries += 1

        conn.set_trace_callback(trace_sql)
        try:
            broad = explain(conn, cfg, TraceQuery("view leaf", kind="phrase"))
        finally:
            conn.set_trace_callback(None)
        assert "Choose a Page or definition." in broad and "/leaf/" in broad
        # Batched reverse walk avoids per-candidate SQLite fan-out (~20 queries instead of 150+).
        assert queries <= 45
        variant_lead = explain(conn, cfg, TraceQuery("save order", kind="phrase"))
        assert "/orders Intent Locator, effects unknown" in variant_lead


def test_focused_trace_reads_constraints_once_per_definition(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        conn.execute(
            "DELETE FROM code_edges WHERE kind='guard' AND src IN "
            "(SELECT node_id FROM code_nodes WHERE name='SidePanel')"
        )
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        reply = explain(conn, cfg, TraceQuery("/signals", focus="SidePanel"))
        assert "Signals checks !canRead (web:Signals.tsx:9)" in reply
        assert "SidePanel checks response.key === selected.key (web:Panel.tsx:2)" in reply
        queries = [sql for sql in statements if "e.kind='guard'" in sql]
        assert 0 < len(queries) <= 3


@pytest.mark.parametrize("incremental", [False, True])
def test_sync_indexes_sample_lookups_on_existing_maps(tmp_path: Path, incremental: bool) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        conn.execute("DROP INDEX IF EXISTS samples_by_path")
        if incremental:
            (tmp_path / "web/Orders.tsx").write_text("export function Orders(){return null}")
        result = sync_repos(conn, cfg.repos)
        assert result.parsed == int(incremental)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        assert "No source root" in explain(conn, cfg, "/missing")
        conn.set_trace_callback(None)
        (query,) = [sql for sql in statements if "FROM route_samples" in sql]
        assert any(
            "SEARCH route_samples" in row[3] and "sample_path=?" in row[3]
            for row in conn.execute("EXPLAIN QUERY PLAN " + query)
        )
        conn.execute("PRAGMA busy_timeout = 0")
        with closing(db.connect(tmp_path / "state.db")) as writer, db.write(writer):
            assert sync_repos(conn, cfg.repos).parsed == 0


def test_trace_with_no_new_editors_finishes_within_budget(tmp_path: Path) -> None:
    signals(tmp_path)
    (tmp_path / "web/Policy.tsx").write_text("export function Policy(){return null}")
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)

        def budget() -> Budget:
            ticks = iter(range(100))
            return Budget(clock=lambda: next(ticks) * 0.004)

        reply = explain(conn, cfg, "/signals", budget=budget())
        assert "No indexed writer for site.panels" in reply
        assert "partial:" not in reply
        ref = reply.split("Proof --cite ")[1].splitlines()[0]
        expanded = proof(conn, cfg, ref, budget=budget())
        assert "partial:" not in expanded
        fact = "Via caller SidePanel displays selected.label if !(!canRead) && (active && !archived)"
        assert fact in expanded and fact in reply


def test_trace_retains_facts_before_only_relevant_declarations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "web/routes.tsx").write_text(
        'import {SidePanel} from "./Panel"\nconst r=<Route path="/panel" element={<SidePanel/>}/>\n'
        "export function Quiet(){ if(!canRead) return null; return <span/> }\n"
        'const other=<Route path="/quiet" element={<Quiet/>}/>'
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:

        def quiet_ticks() -> int:
            ticks = iter(range(100))
            budget = Budget(timeout=0.023, clock=lambda: next(ticks) * 0.001)
            reply = explain(conn, cfg, "/quiet", budget=budget)
            assert "Quiet checks !canRead" in reply and "partial:" not in reply
            return next(ticks)

        cfg = load_config(tmp_path / ".dokimos/config.toml")
        sync_repos(conn, cfg.repos)
        before = quiet_ticks()
        declaration(tmp_path, "contract")
        cfg = load_config(tmp_path / ".dokimos/config.toml")
        sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
        assert quiet_ticks() == before
        reply = explain(conn, cfg, "/panel", budget=Budget(max_settings=0, clock=still))
        assert "settings 2 > 0" in reply and "displays selected.label" in reply


def test_failed_sync_rolls_back_sample_index(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        before = conn.execute("PRAGMA schema_version").fetchone()[0]
        # Fail on the last value a sync saves, after the index is created.
        conn.execute("""CREATE TEMP TRIGGER fail BEFORE INSERT ON meta WHEN NEW.key='test_extraction'
                        BEGIN SELECT RAISE(ABORT, 'sync interrupted'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="sync interrupted"):
            sync_repos(conn, cfg.repos)
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == before


def test_evidence_edited_after_a_sync_reads_it_is_never_published(tmp_path: Path) -> None:
    signals(tmp_path)
    source = declaration(tmp_path).with_name("criteria.md")
    cfg = load_config(tmp_path / ".dokimos/config.toml")

    def edit_before_history(root: Path, *args: str) -> str | None:
        """The history pass runs after the sync has read its evidence."""
        if args[0] == "log":
            source.write_text("Superseded")
        return None

    with closing(db.connect(tmp_path / "state.db")) as conn:
        with pytest.raises(store.MapChanged, match="Evidence changed"):
            sync_repos(conn, cfg.repos, knowledge=cfg.knowledge, run_git=edit_before_history)
        assert not conn.execute("SELECT 1 FROM indexed_files").fetchone()
