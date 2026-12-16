"""Public, synthetic behavior and evidence checks. Nothing connects to a real service."""

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from blake3 import blake3

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import query
from dokimos.core.config import load_config
from dokimos.store import db, evidence
from sample_code import command, workspace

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
    with db.snapshot(tmp_path / ".dokimos/state.db") as conn, pytest.raises(ValueError, match="Expired"):
        query(conn, cfg, time.monotonic(), cite=ref)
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
    with db.snapshot(saved) as conn:
        for text in ("https://example.test", "//example", "/example?x", "/example with space"):
            with pytest.raises(ValueError):
                query(conn, cfg, time.monotonic(), text)
        for phrase in ('" OR * NEAR(', "-1", "é", "unknown phrase"):
            assert len(query(conn, cfg, time.monotonic(), phrase, phrase=True)) <= 1200
        assert "partial" in query(conn, cfg, time.monotonic() - 1, "/signals")
        assert not conn.total_changes
    web.rename(tmp_path / "gone")
    assert "Historical only" in command(tmp_path, "trace", "/signals")


def declaration(root: Path, purpose: str = "requirement") -> Path:
    src = root / "web/Panel.tsx"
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


def test_personal_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    signals(tmp_path)
    file = declaration(tmp_path)
    home = tmp_path / "home"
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
    assert "unverified lead" in command(tmp_path, "trace", "/signals")
    (tmp_path / "web/Panel.tsx").write_text("export function SidePanel(){return null}")
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "/signals")
    assert "LatestStatus" not in output and "stale" in output
    spec = load_config(tmp_path / ".dokimos/config.toml").knowledge[0]
    for raw in ('{"approved":true}', '{"subject":"a","subject":"b"}', '{"password":"example"}'):
        file.write_text(raw)
        with pytest.raises(ValueError):
            evidence.load_entry(spec, tmp_path / "web")


def test_conditions() -> None:
    c = evidence.Condition
    guard = c(
        "all",
        terms=(
            c("min", "interval", 5),
            c("max", "interval", 60),
            c("any", terms=(c("eq", "local", True), c("present", "mapping"))),
        ),
    )
    assert guard.evaluate({"interval": 4}) is False
    assert guard.evaluate({"interval": 5}) is None
    assert guard.evaluate({"interval": 5, "local": True}) is True
    assert guard.evaluate({"interval": 60, "mapping": None, "local": False}) is False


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
    assert "Via caller step63 sets setAvailable true if (profile && canView) && (((interval >= 5)" in output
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


def test_conflicting_roles_and_observation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    signals(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    allow = home / ".local/share/dokimos/knowledge.allow"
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


def test_rollback_and_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.store import codemap_store

    signals(tmp_path, 64)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        before = evidence.meta(conn, evidence.GENERATION)
        assert "grouped" in query(conn, cfg, time.monotonic(), QUESTION, phrase=True)
        path = tmp_path / "web/step32.ts"
        old = path.read_text()
        path.write_text(old.replace("return step", "if(lateVeto) return false; return step"))
        with monkeypatch.context() as scoped:

            def fail(_: sqlite3.Connection) -> int:
                raise ValueError("rollback")

            scoped.setattr(codemap_store, "seed_navigation", fail)
            with pytest.raises(ValueError, match="rollback"):
                sync_repos(conn, cfg.repos)
        assert evidence.meta(conn, evidence.GENERATION) == before
        assert "lateVeto" not in query(conn, cfg, time.monotonic(), QUESTION, phrase=True)
        assert sync_repos(conn, cfg.repos)["parsed"] == 1
        answer = query(conn, cfg, time.monotonic(), QUESTION, phrase=True)
        assert "lateVeto" in answer and "remote.eligible" in answer
        assert sync_repos(conn, cfg.repos)["parsed"] == 0
        evidence.put(conn, "knowledge:revision", "0")
        stats = sync_repos(conn, cfg.repos)
        assert stats["parsed"] == stats["files"] - stats["test_files"]
        path.write_text(old.replace("step33", "step31"))
        sync_repos(conn, cfg.repos)
        assert "Cyclic dependencies" in query(conn, cfg, time.monotonic(), QUESTION, phrase=True)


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
            return query(conn, cfg, time.monotonic(), text, phrase=True)

        first = ask("Smoke test the side panel when clicking a signal")
        assert "No mapped render" in first and "Focus web:Panel.tsx" in first
        assert "partial:" in ask("footer")
        assert "Specify" in ask("open the")
        with pytest.raises(ValueError):
            ask("f" * 161)
        assert "Focus" not in ask(QUESTION + " delete")
        assert "Focus" not in query(conn, cfg, time.monotonic(), "/signals", focus="PayInvoice")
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
        assert "partial control" in last and "saved control" not in last
        assert "Possible parameter match" in query(conn, cfg, time.monotonic(), "/signals/1234")
        assert "Fragment" in query(conn, cfg, time.monotonic(), "/signals#map")
        conn.execute("DROP INDEX reverse_edges")
        with pytest.raises(ValueError, match="edge index"):
            ask(QUESTION)


def test_private_data_and_unsupported_links(tmp_path: Path) -> None:
    signals(tmp_path)
    (tmp_path / "web/Panel.tsx").write_text("""
export function SidePanel(){
 const name=readSetting("sessionToken")
 if(user.role === "UntrustedRoleName") setPassword("secretText")
 fetch("/api/details", {method:"PUT"})
 return <div>{user.password}</div>
}
""")
    file = declaration(tmp_path, "setting")
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    original = json.loads(file.read_bytes())
    file.write_text(json.dumps(dict(original, subject="CredentialField")))
    command(tmp_path, "map", "sync")
    output = command(tmp_path, "trace", "/signals")
    assert "unresolved api" in output and "Response ordering unverified" in output
    for word in (
        "sessionToken",
        "UntrustedRoleName",
        "setPassword",
        "secretText",
        "user.password",
        "handles Details",
        "CredentialField",
    ):
        assert word not in output
    file.rename(file.with_suffix(".bak"))
    file.symlink_to(file.with_suffix(".bak"))
    with pytest.raises(OSError):
        evidence.load_entry(cfg.knowledge[0], tmp_path / "web")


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
                with db.snapshot(path) as reader:
                    if changed:
                        out = query(reader, cfg, time.monotonic(), f"/batch/{i}")
                        assert f"row{i}.enabled" in out and f"row{i}.valid" not in out
                        probes += 1
                        continue
                    for text, phrase in [(f"/batch/{i}", False), (f"Report{i} Detail", True)]:
                        out = query(reader, cfg, time.monotonic(), text, phrase=phrase)
                        assert f"row{i}.valid" in out and f"row{i}.label" in out and "partial:" not in out, (
                            out
                        )
                        probes += 1
                    wrong = query(
                        reader, cfg, time.monotonic(), f"/batch/{i}", focus=f"Report{(i + 1) % 20}Detail"
                    )
                    assert "Choose one reachable" in wrong and "row" not in wrong
                    assert "No source root" in query(reader, cfg, time.monotonic(), f"/other/batch/{i}")
                    probes += 2

    replay(False)
    (web / "step63.ts").write_text("export function step63(a){if(a.enabled) setVisible(true)}")
    with closing(db.connect(path)) as conn:
        assert sync_repos(conn, cfg.repos)["parsed"] == 1
    replay(True)
    assert probes == 100
