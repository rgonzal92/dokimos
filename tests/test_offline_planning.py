"""Regression cases for focused questions, bounded replies and declarations."""

import json
from contextlib import AbstractContextManager, closing
from pathlib import Path
from typing import Literal

import msgspec
import pytest
from blake3 import blake3

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import Budget, TraceQuery
from dokimos.core import files
from dokimos.core.config import load_config
from dokimos.core.models import Effect, Symbol
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.surface import build_info, cli
from sample_code import explain, proof, still
from test_knowledge import QUESTION, declaration, signals

PANEL = "web:Panel.tsx#SidePanel"


def shelf(root: Path, body: str) -> None:
    web = root / "web"
    page = web / "Signals.tsx"
    page.write_text("import {Shelf} from './Shelf'\n" + page.read_text().replace("</>", "<Shelf/></>"))
    (web / "Shelf.tsx").write_text(body)


@pytest.mark.parametrize(
    ("kind", "focus"), [("phrase", PANEL), ("setting", PANEL), ("criterion", PANEL), ("route", "")]
)
def test_only_a_route_takes_a_named_focus(
    kind: Literal["route", "phrase", "setting", "criterion"], focus: str
) -> None:
    """A dropped focus would answer for the whole target as if it were the chosen definition."""
    with pytest.raises(ValueError, match="Use --focus with a route"):
        TraceQuery("/signals", kind=kind, focus=focus)


def huge(name: str, prefix: str = "") -> str:
    return f"export function {name}(){{{prefix}return <div>\n" + "{price.total}\n" * 2800 + "</div>}"


def test_large_sibling_and_late_failure(tmp_path: Path) -> None:
    signals(tmp_path)
    shelf(tmp_path, huge("Shelf"))
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)

        def focus() -> str:
            return explain(c, cfg, TraceQuery("/signals", focus=PANEL))

        for a in [focus(), explain(c, cfg, TraceQuery(QUESTION, kind="phrase"))]:
            assert "partial:" not in a and "selected.label" in a and "SignalCard.onClick" in a, a
        page = explain(c, cfg, "/signals")
        assert "partial:" in page and "oversized" in page and "Shelf.tsx" in page and "65536" in page
        (tmp_path / "web/Policy.tsx").write_text(huge("Policy", 'writeSetting("site.panels",enabled);'))
        sync_repos(c, cfg.repos)
        a = focus()
        assert "partial:" in a and "Policy.tsx" in a and "conflict" in a and "selected.label" in a, a
        assert "SignalCard.onClick" in a and "active && !archived" in a
        (tmp_path / "web/Signals.tsx").write_text(
            "import {SidePanel} from './Panel'\n" + huge("Signals").replace("</div>", "<SidePanel/></div>")
        )
        sync_repos(c, cfg.repos)
        a = focus()
        assert "selected.label" in a and "unverified" in a and "oversized" in a, a
        assert "Via caller SidePanel" not in a
        (tmp_path / "web/Panel.tsx").write_text(huge("SidePanel"))
        sync_repos(c, cfg.repos)
        assert "Panel.tsx" in focus() and "oversized" in focus()


def test_connected_shelf(tmp_path: Path) -> None:
    signals(tmp_path)
    shelf(tmp_path, "export function Shelf(){return null}")
    page_file = tmp_path / "web/Signals.tsx"
    page_file.write_text(
        "import {usePanel} from './usePanel'\n"
        + page_file.read_text()
        .replace('readSetting("site.panels")', "usePanel()")
        .replace("<SignalCard", "<button onClick={toolbar}/><SignalCard")
        .replace("function select", "function toolbar(){setMenu(true)}\n function select")
    )
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(
        "import {AdminShell} from './AdminShell'\n"
        + routes.read_text().replace("Component:Policy", "Component:AdminShell")
    )
    (tmp_path / "web/AdminShell.tsx").write_text(
        "import {Policy} from './Policy'\nexport function AdminShell(){return <>"
        + "".join(f"<button onClick={{tab{i}}}/>" for i in range(4))
        + "{isAdmin && <Policy/>}</>}"
    )
    panel_file = tmp_path / "web/Panel.tsx"
    panel_file.write_text(
        panel_file.read_text().replace(
            "return <div>", "function close(){setOpen(false)}\n return <div><button onClick={close}/>"
        )
    )
    (tmp_path / "web/usePanel.ts").write_text("export function usePanel(){return readSetting('site.panels')}")
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)
        source = c.execute("SELECT node_id FROM code_nodes WHERE name='Shelf'").fetchone()[0]
        # A chain of candidate links is enough to force the old pre-binding page walk over budget.
        c.executemany(
            """INSERT INTO code_nodes(node_id,repo_id,rel_path,kind,name,terms,attrs)
        VALUES(?, 'web','Shelf.tsx','component',?,'',?)""",
            (
                (10000 + i, f"Row{i}", '{"kind":"component","name":"Row' + str(i) + '","line":1}')
                for i in range(9000)
            ),
        )
        c.executemany(
            "INSERT INTO code_edges VALUES(?,?,'render')",
            ((source if i == 0 else 9999 + i, 10000 + i) for i in range(9000)),
        )
        c.execute("""INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms)
            VALUES('web','Unrelated.tsx','x','tsx',0)""")
        c.execute("""INSERT INTO code_nodes(repo_id,rel_path,kind,name,terms,attrs)
            VALUES('web','Unrelated.tsx','component','SidePanel','Side Panel',printf('%70000s',''))""")
        for name in (PANEL, "SidePanel", "component:" + PANEL):
            a = explain(c, cfg, TraceQuery("/signals", focus=name))
            assert "selected.label" in a and "partial:" not in a, a
        c.execute("DELETE FROM indexed_files WHERE rel_path='Unrelated.tsx'")
        assert "selected.label" in explain(c, cfg, TraceQuery(QUESTION, kind="phrase"))
        # Put the same 9,000 candidates behind each dependency after the route is verified.
        panel, attrs = c.execute("SELECT node_id,attrs FROM code_nodes WHERE name='SidePanel'").fetchone()
        for fields in (2, 15, 45):
            item = msgspec.json.decode(attrs, type=Symbol)
            item.effects.extend(Effect(5, "displays", f"selected.value{i}") for i in range(fields - 2))
            c.execute(
                "UPDATE code_nodes SET attrs=? WHERE node_id=?", (msgspec.json.encode(item).decode(), panel)
            )
            if fields == 45:
                clipped = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
                assert "lines omitted" in clipped and "SignalCard.onClick select" in clipped
                assert "AdminShell event" not in clipped.split("SignalCard.onClick select")[0]
                assert "renders SidePanel if" in clipped and "selected.label" in clipped
            for name in ("select", "SidePanel", "usePanel"):
                branch = c.execute("SELECT node_id FROM code_nodes WHERE name=?", (name,)).fetchone()[0]
                c.execute("INSERT INTO code_edges VALUES(?, ?, 'call')", (branch, source))
                for a in [
                    explain(c, cfg, TraceQuery("/signals", focus=PANEL)),
                    explain(c, cfg, TraceQuery(QUESTION, kind="phrase")),
                ]:
                    assert "partial:" in a and "8000" in a and "conflict checks incomplete" in a, (name, a)
                    assert (
                        "SignalCard.onClick select" in a
                        and "renders SidePanel if" in a
                        and "active && !archived" in a
                    ), (name, a)
                    assert "selected.label" in a and "web:Panel.tsx:" in a, (name, a)
                    if fields > 12:
                        assert "local facts omitted" in a
                c.execute("DELETE FROM code_edges WHERE src=? AND dst=?", (branch, source))
        c.execute("UPDATE code_nodes SET attrs=? WHERE node_id=?", (attrs, panel))
        miss = explain(c, cfg, TraceQuery("/signals", focus="Wrong"))
        assert "Choose one reachable" in miss and "Signals" in miss
        page = explain(c, cfg, "/signals")
        assert "partial:" in page and "8000" in page and "/signals" in page
        assert Budget().max_nodes == 8000
        expanded = explain(c, cfg, "/signals", budget=Budget(max_nodes=12000, timeout=3, clock=still))
        assert "8000" not in expanded and "/signals" in expanded and "deadline" not in expanded
        assert all("lines omitted" in line for line in expanded.splitlines() if line.startswith("partial:"))
        # Exercise exact node-limit boundary through the public Budget seam.
        for cap, expect_stop in ((5, True), (25, False)):
            res = explain(
                c, cfg, TraceQuery("/signals", focus=PANEL), budget=Budget(max_nodes=cap, clock=still)
            )
            assert (f"> {cap}" in res) == expect_stop, (cap, res)
        c.executemany(
            "INSERT INTO code_edges VALUES(?,?,'render')", ((10000 + i, panel) for i in range(9000))
        )
        assert "both directions exceed" in explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        c.execute("DELETE FROM code_edges WHERE src=?", (source,))
        assert "selected.label" in explain(c, cfg, TraceQuery("/signals", focus="SidePanel"))
        assert "selected.label" in explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        a = explain(c, cfg, TraceQuery(QUESTION, kind="phrase"))
        assert "partial:" in a and "Possible match" in a and "Focus " not in a
        c.executemany(
            """INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms)
            VALUES('web',?,'x','tsx',0)""",
            ((f"Other{i}.tsx",) for i in range(9000)),
        )
        c.execute("""UPDATE code_nodes SET rel_path='Other'||(node_id-10000)||'.tsx',name='SidePanel',
            attrs=json_set(attrs,'$.name','SidePanel') WHERE node_id>=10000""")
        assert "selected.label" in explain(c, cfg, TraceQuery("/signals", focus="SidePanel"))
        c.execute("INSERT INTO code_edges VALUES(?,10000,'render')", (source,))
        assert "more than 100" in explain(c, cfg, TraceQuery("/signals", focus="SidePanel"))


def test_guard_leads(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    page = tmp_path / "web/Signals.tsx"
    body = """import {SidePanel} from './Panel'
export function Signals({row}){
 const columns=[{field:'enabled'}]
 return <><input value={row.enabled}/>{CHECK}</>
}"""
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:

        def setting(key: str) -> str:
            return explain(conn, cfg, TraceQuery(key, kind="setting"))

        for check in [
            "null",
            "row?.enabled && <SidePanel/>",
            "row[key] && <SidePanel/>",
            'readSetting("row.enabled") && <SidePanel/>',
        ]:
            page.write_text(body.replace("CHECK", check))
            sync_repos(conn, cfg.repos)
            assert "Possible guard" not in setting("row.enabled")
            assert "dotted name" in setting("enabled")
            assert "No indexed writer" not in setting("enabled")
        assert "reads row.enabled" in setting("row.enabled")
        page.write_text(body.replace("CHECK", "!row.enabled && other.active && <SidePanel/>"))
        assert sync_repos(conn, cfg.repos).parsed == 1
        for key in ["row.enabled", "other.active"]:
            a = setting(key)
            assert "No recognized setting" in a and "Possible guard Signals" in a and "Signals.tsx:4" in a, a
            assert "!row.enabled && other.active" in a and "reads " not in a
        assert "Possible guard" not in setting("other.enabled")
        more = page.with_name("More.tsx")
        more.write_text("function Card({row}){return row.enabled ? <Chip/> : null}")
        sync_repos(conn, cfg.repos)
        a = setting("row.enabled")
        assert "Multiple possible guards" in a and a.count("Possible guard ") == 2
        conn.execute("UPDATE code_nodes SET attrs=attrs || printf('%70000s','') WHERE name='Card'")
        a = setting("row.enabled")
        assert "oversized summary" in a and "Possible guard Signals" in a and "Possible guard Card" not in a
        more.write_text(
            "\n".join("function Card" + str(i) + "({row}){return row.enabled && <Chip/>}" for i in range(300))
            + "\nfunction Panel({row}){return row.password && <Chip/>}"
        )
        sync_repos(conn, cfg.repos)
        a = setting("row.enabled")
        assert (
            a.count("Possible guard ") == 5 and "additional possible guards" in a and "work limit" not in a
        ), a
        assert len(db.meta(conn, "knowledge:guard:row.enabled")) < 100
        assert not db.meta(conn, "knowledge:guard:row.password")
        more.rename(tmp_path / "removed.tsx")
        page.write_text(body.replace("CHECK", "row.allowed && <SidePanel/>"))
        sync_repos(conn, cfg.repos)
        assert "Possible guard" not in setting("row.enabled")
        assert "Possible guard" in setting("row.allowed")
        page.write_text(
            body.replace("CHECK", "enabled && <SidePanel/>").replace(
                "const columns", "const {enabled}=row; const columns"
            )
        )
        sync_repos(conn, cfg.repos)
        assert "Possible guard" not in setting("row.enabled")
        page.write_text(
            body.replace("CHECK", "ready && <SidePanel/>").replace(
                "const columns", "const ready=row.enabled; const columns"
            )
        )
        sync_repos(conn, cfg.repos)
        assert "Possible guard" not in setting("row.enabled")
        assert "No indexed reader" in setting("site.panels")
        assert sync_repos(conn, cfg.repos).parsed == 0


def test_old_grants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Serialized on 0.1.11 before the source repository option existed.
    old = (
        b'{"spec":{"id":"R1","repo":"web","file":"R1.json","purpose":"requirement","revision":1},'
        b'"fact":{"subject":"site.menu","relation":"requires","target":"site.access","scope":"Site",'
        b'"reason":"view","source":"R1.md","line":1,"digest":"' + b"a" * 64 + b'"},'
        b'"grant":"69ca3b5b1eb0498c626e68162d90c1ddcde5156d4e7815a611b756499ea6e534"}'
    )
    entry = msgspec.json.decode(old, type=store.Entry)
    assert msgspec.json.encode(entry) == old
    assert db.fingerprint((entry.spec,)) == "152bb7ec4df6ac354edc47418654d6732674fbe604acc45f816bfc21785cfe71"
    # The saved grant is the four-part fingerprint of Workspace, repository, declaration and record.
    assert db.fingerprint("/project", "/project/web", entry.spec, entry.fact) == entry.grant
    signals(tmp_path)
    file = declaration(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    fact = msgspec.json.decode(file.read_bytes(), type=store.Record)
    web = (tmp_path / "web").resolve()
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
        # A new proposal must keep that shape so existing approvals still match.
        workspace = tmp_path / "elsewhere"
        moved = store.propose_evidence(conn, cfg, file, env=store.WorkspaceEnv(workspace))
        assert moved == db.fingerprint(str(workspace), str(web), cfg.knowledge[0], fact)
        key = store.propose_evidence(conn, cfg, file)
        assert key == db.fingerprint(str(Path.cwd()), str(web), cfg.knowledge[0], fact)
        allow = Path.home() / ".local/share/dokimos/knowledge.allow"
        allow.parent.mkdir(mode=0o700, parents=True)
        allow.write_text(key)
        allow.chmod(0o600)
        sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
        db.put(conn, "knowledge:revision", "1")
        with pytest.raises(ValueError, match="Refresh"):
            explain(conn, cfg, TraceQuery("R1", kind="criterion"))
        sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
        assert "expected [R1" in explain(conn, cfg, TraceQuery("R1", kind="criterion"))
        assert allow.read_text() == key


@pytest.mark.parametrize("purpose", ["setting", "contract"])
def test_cross_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    purpose: str,
) -> None:
    signals(tmp_path)
    monkeypatch.chdir(tmp_path)
    source = Path("api/Policy.cs")
    source.write_text("public class Policy { public bool Allow {get; set;} }")
    source.chmod(0o400)
    record = Path("specs/Panel.json")
    spec = Path(".dokimos/config.toml")
    base = spec.read_text()
    config = (
        base
        + '\n[[knowledge]]\nid="C1"\nrepo="specs"\nfile="Panel.json"\n'
        + f'purpose="{purpose}"\nrevision=1\nsource_repo="api"\n'
    )
    spec.write_text(config)
    Path("specs/Policy.cs").write_text("decoy")
    data = dict(
        subject=PANEL,
        relation="requires",
        target="license.panel",
        reason="visibility",
        scope="Site",
        source="Policy.cs",
        line=1,
        digest=blake3(source.read_bytes()).hexdigest(),
    )
    record.write_text(json.dumps(data))
    record.chmod(0o600)

    def invoke(*args: str, status: int = 0) -> str:
        assert cli.main(argv=args, clock=still) == status
        captured = capsys.readouterr()
        return captured.err if status else captured.out

    assert "knowledge_gaps" not in invoke("map", "sync")
    with closing(db.connect(Path(".dokimos/state.db"))) as conn:
        assert not conn.execute("SELECT 1 FROM code_nodes WHERE rel_path='Policy.cs'").fetchone()
        original = db.meta(conn, "knowledge:generation")
        entry = msgspec.json.decode(db.meta(conn, "knowledge:published"), type=list[store.Entry])[0]
        # A cross-repository grant also names the citation repository.
        roots = [str(Path(name).resolve()) for name in ("specs", "api")]
        assert entry.grant == db.fingerprint(str(Path.cwd()), *roots, entry.spec, entry.fact)
        db.put(conn, "knowledge:revision", "1")
    assert "Map extraction changed" in invoke("trace", "/signals", status=1)
    assert "knowledge_gaps" not in invoke("map", "sync")
    build = build_info().split()[2]
    with monkeypatch.context() as patch:
        guarded = files.regular_file

        def opened(path: Path) -> AbstractContextManager[int]:
            if path.absolute().is_relative_to(tmp_path):
                pytest.fail("Saved lookup opened a source")
            return guarded(path)

        def unexpected(*args: object, **kwargs: object) -> bytes:
            pytest.fail("Saved lookup opened a source")

        patch.setattr(files, "regular_file", opened)
        patch.setattr(Path, "read_bytes", unexpected)
        answer = invoke("trace", "--setting", "license.panel")
        assert "api:Policy.cs:1" in answer and build in answer

    def changing(_root: Path, *args: str) -> None:
        # Sync reads the history after it reads the record and before it saves the map.
        if args[0] == "log":
            record.write_text(json.dumps(dict(data, reason="changed")))

    cfg = load_config(spec)
    with closing(db.connect(Path(".dokimos/state.db"))) as conn:
        with pytest.raises(store.MapChanged, match="Map inputs changed"):
            sync_repos(conn, cfg.repos, full=True, knowledge=cfg.knowledge, run_git=changing)
    record.write_text(json.dumps(data))
    with db.snapshot(Path(".dokimos/state.db")) as reader:
        assert db.meta(reader, "knowledge:generation") == original
    answer = invoke("trace", "--setting", "license.panel")
    assert "declared," in answer and "api:Policy.cs:1" in answer and "/signals" in answer, answer
    ref = answer.split("Proof --cite ")[1].splitlines()[0]
    assert "api:Policy.cs:1" in invoke("trace", "--cite", ref)
    assert "Cannot complete" in invoke("knowledge", "record", str(record), status=1)
    assert "knowledge_gaps" not in invoke("map", "sync", "--full")
    assert invoke("trace", "--setting", "license.panel").split(" ms=")[0] == answer.split(" ms=")[0]
    for value in ["specs", "missing"]:
        spec.write_text(config.replace('source_repo="api"', f'source_repo="{value}"'))
        assert "invalid record" in invoke("map", "sync")
    for invalid in ["link", "observation", "requirement"]:
        spec.write_text(config.replace(f'purpose="{purpose}"', f'purpose="{invalid}"'))
        assert "invalid record" in invoke("map", "sync")
    spec.write_text(config)
    for name in ["../api/Policy.cs", "api:Policy.cs", "Notes.md"]:
        record.write_text(json.dumps(dict(data, source=name)))
        assert "invalid record" in invoke("map", "sync")
    record.write_text(json.dumps(dict(data, line=2)))
    assert "stale line or digest" in invoke("map", "sync")
    record.write_text(json.dumps(data))
    record.chmod(0o644)
    assert "unsafe file" in invoke("map", "sync")
    record.chmod(0o600)
    alias = tmp_path / "linked"
    alias.symlink_to(tmp_path / "api", target_is_directory=True)
    spec.write_text(config.replace(str(tmp_path / "api"), str(alias)))
    assert "unsafe file" in invoke("map", "sync")
    assert "selected.label" in invoke("trace", "/signals")
    spec.write_text(config)
    link = Path("api/Linked.cs")
    link.symlink_to(source.name)
    record.write_text(json.dumps(dict(data, source=link.name)))
    assert "unsafe file" in invoke("map", "sync")
    record.write_text(json.dumps(data))
    source.chmod(0o620)
    assert "unsafe file" in invoke("map", "sync")
    source.chmod(0o400)
    other = Path("api/build")
    other.mkdir()
    (other / "Policy.cs").write_bytes(source.read_bytes())
    record.write_text(json.dumps(dict(data, source="build/Policy.cs")))
    assert "unindexed source" in invoke("map", "sync")
    record.write_text(json.dumps(data))
    assert "knowledge_gaps" not in invoke("map", "sync")
    source.chmod(0o600)
    source.write_text("class Changed {}")
    assert "stale line or digest" in invoke("map", "sync")
    assert "citations" in invoke("trace", "--cite", ref, status=1)
    assert "declared," not in invoke("trace", "--setting", "license.panel")
    source.rename(tmp_path / "gone.cs")
    spec.write_text(config.replace("C1", "Password1"))
    out = invoke("map", "sync")
    assert "missing file" in out and "Password1" not in out and "knowledge_gaps=1" in out
    assert "Source 2" in out and str(tmp_path) not in out
    spec.write_text(base + "".join(config[len(base) :].replace("C1", f"C{i}") for i in range(7)))
    out = invoke("map", "sync")
    assert "knowledge_gaps=7" in out and out.count("rejected") == 5 and "2 additional" in out


def test_stops_and_retained_facts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)

        def ask(**limits: int) -> str:
            budget = msgspec.structs.replace(Budget(clock=still), **limits)
            return explain(c, cfg, TraceQuery("/signals", focus=PANEL), budget=budget)

        assert "250 ms deadline" in explain(c, cfg, "/signals", budget=Budget(started=0.0, clock=lambda: 1.0))
        c.set_progress_handler(lambda: 1, 1)
        a = ask()
        assert "database time limit" in a and "state unknown" in a
        c.set_progress_handler(None, 0)
        # Stopping during setting prerequisites after local checkpoint retains focused facts.
        a = ask(max_settings=0)
        assert "settings 2 > 0" in a and "conflict checks incomplete" in a
        assert "selected.label" in a and "SignalCard.onClick" in a and "active && !archived" in a, a
        for length in (65535, 65536, 65537, 0):
            raw = c.execute("SELECT attrs FROM code_nodes WHERE name='SidePanel'").fetchone()[0].strip()
            c.execute(
                "UPDATE code_nodes SET attrs=? WHERE name='SidePanel'", (raw.ljust(length) if length else "",)
            )
            a = ask()
            if 0 < length <= 65536:
                assert "selected.label" in a and "partial:" not in a
            else:
                assert ("oversized summary" if length else "missing summary") in a and "Panel.tsx" in a
        assert "missing summary" in explain(c, cfg, TraceQuery(QUESTION, kind="phrase"))
        assert "No source root" in explain(c, cfg, "/unknown")
        c.execute("UPDATE code_nodes SET attrs=NULL WHERE kind='route'")
        assert "missing summary" in ask()
        # Filename words like Historical/Stale must never trigger Status flags through the interface.
        web = tmp_path / "web"
        (web / "HistoricalTrend.tsx").write_text(
            "export function HistoricalTrend(){switch(x){default:return y}}"
        )
        (web / "StaleBanner.tsx").write_text("export function StaleBanner(){switch(x){default:return z}}")
        (web / "routes.tsx").write_text(
            "import {HistoricalTrend} from './HistoricalTrend'\n"
            "import {StaleBanner} from './StaleBanner'\n"
            "function Main(){return <><HistoricalTrend/><StaleBanner/></>}\n"
            "const r=<Route path='/clean' element={<Main/>}/>"
        )
        sync_repos(c, cfg.repos, full=True)
        online = explain(c, cfg, "/clean")
        assert "Unsupported expression" in online and "Status" not in online
        body, footer = online.rsplit("\n", 1)
        assert f"bytes={len(body.encode())}" in footer
        # Exercise Status flags (offline, stale, withheld, conflict) and secret redaction via explain().
        (web / "Conflict.tsx").write_text(
            "function Dup(){return <input name='password' required/>}\n"
            "function Dup(){return <div>{secretValue}</div>}\n"
            "function Main(){if(x >= 5) return <Dup/>}\n"
            "const r=<Route path='/status' element={<Main/>}/>"
        )
        note = declaration(tmp_path, "contract")
        payload = json.loads(note.read_text())
        payload.update(subject="web:Conflict.tsx#Main", relation="minimum", target="x", bound=9)
        payload.pop("when", None)
        note.write_text(json.dumps(payload))
        cfg_path = tmp_path / ".dokimos/config.toml"
        cfg_path.write_text(
            cfg_path.read_text()
            + '\n[[knowledge]]\nid="BAD"\nfile="missing.json"\nrepo="web"\npurpose="contract"\nrevision=1\n'
        )
        cfg2 = load_config(cfg_path)
        sync_repos(c, cfg2.repos, knowledge=cfg2.knowledge)
        (tmp_path / "api").rename(tmp_path / "api_offline")
        status_reply = explain(c, cfg2, "/status")
        assert "Status offline, stale, withheld, conflict" in status_reply, status_reply
        assert "secretValue" not in status_reply and "password" not in status_reply
        body, footer = status_reply.rsplit("\n", 1)
        assert f"bytes={len(body.encode())}" in footer


def test_setting_and_link_bounds(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        for limit in (255, 256, 257):
            (tmp_path / "web/Policy.tsx").write_text(
                "export function Policy(){" + "".join(f'readSetting("k{i}");' for i in range(limit)) + "}"
            )
            sync_repos(c, cfg.repos)
            a = explain(c, cfg, "/settings")
            assert ("settings 257 > 256" in a) == (limit == 257), a
            assert "partial:" in a
        assert Budget().max_links == 32000
        # Exercise exact link budget boundary on /signals through the public Budget seam.
        (tmp_path / "web/Policy.tsx").write_text('export function Policy(){writeSetting("site.panels",true)}')
        sync_repos(c, cfg.repos)
        link_total = sum(
            1
            for _ in c.execute(
                "SELECT 1 FROM code_edges "
                "WHERE kind NOT IN ('guard','flag','query_param','storage_key','import','inner')"
            )
        )
        assert link_total >= 3
        stopped = explain(c, cfg, "/signals", budget=Budget(max_links=2, clock=still))
        assert "links 3 > 2" in stopped, stopped
        ok = explain(c, cfg, "/signals", budget=Budget(max_links=link_total + 10, clock=still))
        assert "(links " not in ok and "partial:" not in ok, ok


def test_forwarding_preserves_evidence(tmp_path: Path) -> None:
    signals(tmp_path, 64)
    note = declaration(tmp_path, "contract")
    note.write_text(json.dumps(dict(json.loads(note.read_text()), subject="web:step30.ts#step30")))
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos, knowledge=cfg.knowledge)
        for focus in [PANEL, "step0", "step30"]:
            a = explain(conn, cfg, TraceQuery("/signals", focus=focus))
            assert "Forwarding calls grouped" in a and "remote.eligible" in a, a
            assert "declared," in a and "step30.ts#step30" in a, a
        ref = a.split("Proof --cite ")[1].splitlines()[0]
        assert "step31" in proof(conn, cfg, ref)


def test_linked_local_declaration_and_saved_root(tmp_path: Path) -> None:
    signals(tmp_path)
    note = declaration(tmp_path, "contract")
    cfg_path = tmp_path / ".dokimos/config.toml"
    alias = tmp_path / "link"
    alias.symlink_to(tmp_path / "web", target_is_directory=True)
    cfg_path.write_text(cfg_path.read_text().replace(str(tmp_path / "web"), str(alias)))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        for cross in (False, True):
            if cross:
                cfg_path.write_text(
                    cfg_path.read_text() + '\n[[knowledge]]\nid="C2"\nfile="R1.json"\n'
                    'repo="web"\nsource_repo="api"\npurpose="setting"\nrevision=1\n'
                )
            cfg = load_config(cfg_path)
            stats = sync_repos(c, cfg.repos, knowledge=cfg.knowledge)
            assert stats.knowledge_gaps == int(cross)
            a = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
            assert "LatestStatus" in a and "selected.label" in a
            assert ("stale" in a) == cross
        assert note.stat().st_mode & 0o777 == 0o600
        c.execute("UPDATE code_nodes SET attrs='' WHERE kind='api'")
        a = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        assert "missing summary" in a and "handles Details" not in a and "selected.label" in a


def test_unavailable_siblings_do_not_hide_inputs(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    web = tmp_path / "web"
    page = web / "Signals.tsx"
    page.write_text(
        "import {usePanelEnabled} from './Hooks'\nimport {useHugeBilling} from './Billing'\n"
        + page.read_text().replace('readSetting("site.panels")', "usePanelEnabled(); useHugeBilling()")
    )
    (web / "Hooks.ts").write_text("export function usePanelEnabled(){return readSetting('site.panels')}")
    (web / "Billing.tsx").write_text(huge("useHugeBilling"))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)
        for a in [
            explain(c, cfg, TraceQuery("/signals", focus=PANEL)),
            explain(c, cfg, TraceQuery(QUESTION, kind="phrase")),
        ]:
            assert "reads site.panels" in a and "/settings" in a and "partial:" not in a, a
            assert "Billing.tsx" not in a
        assert "Billing.tsx" in explain(c, cfg, "/signals")
        # The two hooks can also share a module.
        page.write_text(page.read_text().replace("./Billing", "./Hooks"))
        (web / "Hooks.ts").write_text((web / "Hooks.ts").read_text() + "\n" + huge("useHugeBilling"))
        panel = web / "Panel.tsx"
        panel.write_text(panel.read_text().replace("fetch(", "fetch('/api/huge'); fetch("))
        (tmp_path / "api/Large.cs").write_text(
            '[Route("api")] class HugeController { [HttpGet("huge")] public string Huge() => "ok"; }'
        )
        sync_repos(c, cfg.repos)
        c.execute("UPDATE code_nodes SET attrs=attrs||printf('%70000s','') WHERE name='/api/huge'")
        a = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        assert "reads site.panels" in a and "handles Details GET" in a and "oversized summary" in a, a
        assert "api:Large.cs" in a and "handles Huge" not in a


def test_click_handler_alternate_path(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    web = tmp_path / "web"
    page = web / "Signals.tsx"
    page.write_text(
        "import {refresh} from './Refresh'\nimport {audit} from '@/audit'\n"
        + page.read_text().replace(
            "setSelected(item)", "if(item.active)refresh(item);audit(item);setSelected(item)"
        )
    )
    (web / "Refresh.ts").write_text("export function refresh(x){setData(x)}")
    (web / "Panel.tsx").write_text(
        "import {refresh} from './Refresh'\n"
        "export function SidePanel(){if(ready)refresh(x);return <div>{selected.label}</div>}"
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)
        for a in [
            explain(c, cfg, TraceQuery("/signals", focus=PANEL)),
            explain(c, cfg, TraceQuery(QUESTION, kind="phrase")),
        ]:
            lines = [line for line in a.splitlines() if "Via caller refresh sets" in line]
            assert any("ready" in line for line in lines)
            assert any("item.active" in line and "onClick" in line for line in lines), a
            assert "unverified module" in a


def test_guard_slots_count_owners(tmp_path: Path) -> None:
    signals(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    web = tmp_path / "web"
    (web / "Panel.tsx").write_text(
        "export function SidePanel(){if(!flags.showPanel)return null; return <div>"
        + "{item.value}" * 7
        + "<Chip/></div>}"
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)
        a = explain(c, cfg, TraceQuery("flags.showPanel", kind="setting"))
        assert a.count("Possible guard ") == 1 and "Multiple" not in a and "partial:" not in a, a
        assert "renders Chip" in a
        (web / "ZCard.tsx").write_text("function Other(){return flags.showPanel && <Chip/>}")
        sync_repos(c, cfg.repos)
        a = explain(c, cfg, TraceQuery("flags.showPanel", kind="setting"))
        assert (
            "Multiple possible guards" in a and "ZCard.tsx" in a and "Panel.tsx" in a and "partial:" not in a
        )


@pytest.mark.parametrize("child", [False, True])
def test_remote_editor_cannot_displace_focused_evidence(tmp_path: Path, child: bool) -> None:
    signals(tmp_path)
    web = tmp_path / "web"
    routes = web / "routes.tsx"
    routes.write_text(
        routes.read_text()
        .replace("import {Policy} from './Policy'", "import {Admin} from './Admin'")
        .replace("Component:Policy", "Component:Admin")
    )
    (web / "Admin.tsx").write_text("""import {SidePanel} from './Panel'
import {Editor} from './AEditor'
export function Admin(){return <>{adminMode && <SidePanel/>}<Editor/></>}""")
    (web / "AEditor.tsx").write_text(
        """export function Editor(){
        if (!canEdit) return null
        setAdmin(tab)
        writeSetting("site.panels", enabled)
        return <div>"""
        + "".join("{policy.value" + str(i) + "}" for i in range(30))
        + "</div>}"
    )
    panel = web / "Panel.tsx"
    panel.write_text(
        "export function SidePanel(){return <div>{selected.label}"
        + "".join("{selected.value" + str(i) + "}" for i in range(44))
        + "</div>}"
    )
    if child:
        (web / "PanelBody.tsx").write_text(panel.read_text().replace("SidePanel", "PanelBody"))
        panel.write_text(
            "import {PanelBody} from './PanelBody'\n"
            "export function SidePanel(){return <PanelBody item={selected}/>}"
        )
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as c:
        sync_repos(c, cfg.repos)
        a = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        assert "lines omitted" in a
        editor = web / "AEditor.tsx"
        editor.write_text(
            editor.read_text().replace(
                "setAdmin(tab)", "".join(f'readSetting("extra{i}");' for i in range(257))
            )
        )
        sync_repos(c, cfg.repos)
        stopped = explain(c, cfg, TraceQuery("/signals", focus=PANEL))
        assert "settings" in stopped and "> 256" in stopped
        for expected in [
            "SignalCard.onClick select",
            "selected.label",
            "Signals renders SidePanel if",
            "active && !archived",
            "sets setSelected item",
        ]:
            assert expected in a, a
            assert expected in stopped, stopped
        assert "adminMode" not in a.split("selected.label")[0]


def test_focus_limits(tmp_path: Path) -> None:
    from sample_code import workspace

    cfg = workspace(tmp_path)
    source = tmp_path / "web/routes.tsx"
    with closing(db.connect(tmp_path / "state.db")) as conn:

        def check(body: str, focus: str = "Side") -> str:
            source.write_text("const r=<Route path='/one' element={<Main/>}/>\n" + body)
            sync_repos(conn, cfg.repos)
            return explain(conn, cfg, TraceQuery("/one", focus=focus))

        assert "no supported link found" in check(
            "function Main(){return React.createElement(Side)} function Side(){}"
        )
        assert "unresolved render" in check("import Lost from './lost';function Main(){return <Lost/>}")
        many = "".join(f"function V{i}(){{return <V{i + 1}/>}}" for i in range(68))
        assert "reachability unverified" in check("function Main(){return <V0/>}" + many)
        for path in ("first", "second"):
            (source.parent / f"{path}.tsx").write_text("export function Side(){}")
        imports = "import {Side as A} from './first';import {Side as B} from './second';"
        assert "multiple reachable matches" in check(imports + "function Main(){return <><A/><B/></>}")
        assert "reachability unverified" in check(
            imports + "function Main(){return <><A/><B/><V0/></>}" + many
        )
        conn.execute("UPDATE code_nodes SET attrs=? WHERE name='Side'", ("x" * 65537,))
        assert "reachability unverified" in explain(conn, cfg, TraceQuery("/one", focus="Side"))


def test_unavailable_resolver_and_citation(tmp_path: Path) -> None:
    from test_source_tracing import app, documents, write

    web = app(tmp_path)
    documents(web)
    write(
        web,
        "lib/Leaf.tsx",
        "import {useOrdersQuery} from '__generated__/graphql';export function Leaf(){useOrdersQuery()}",
    )
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        key = db.meta(conn, "knowledge:generation")[:12] + ".component:web:lib/Leaf.tsx#Leaf"
        assert "Parent conditions and permissions unverified" in proof(conn, cfg, key)
        for attrs in ("", "x" * 65537):
            conn.execute("UPDATE code_nodes SET attrs=? WHERE rel_path='Queries.cs'", (attrs,))
            out = explain(conn, cfg, "/orders")
            assert "resolver binding unverified" in out and "Candidate resolver GetOrders" not in out, out


def test_gap_cli_combinations() -> None:
    for args in (["--cite", "key"], ["--page", "1", "/route"]):
        with pytest.raises(SystemExit, match="2"):
            cli.main(argv=["trace", "--gaps", "cursor", *args])
