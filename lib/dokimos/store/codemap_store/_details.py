"""Read the Existing Tests, Route Samples, Intent Locators and Findings of ranked Pages once."""

import sqlite3
from collections.abc import Iterable

import msgspec

from dokimos.core.obligations import InventoryLimits
from dokimos.store.codemap_store._pages import ImpactedPage
from dokimos.store.codemap_store._specs import AssertionSummary, read_assertions
from dokimos.store.findings import SavedFinding, finding_route, open_findings_for_page, page_findings
from dokimos.store.navigation import Spec, existing_tests, page_hints, unlisted_tests

_PACKET_FINDINGS = 5


class PageDetails(msgspec.Struct, frozen=True):
    """What is saved about one Page.

    `specs` is the preview kept for a Context Packet. `linked` and `fixed` are read for an inventory only.
    `finding_route` adds the #fragment a lookup named. `open` holds the Findings filed there that a
    Context Packet lists, and `more_open` says that it leaves some out.
    """

    tests: int = 0
    specs: list[Spec] = []
    linked: list[Spec] = []
    checks: dict[Spec, AssertionSummary] = {}
    samples: list[str] = []
    controls: list[str] = []
    regressed: int = 0
    finding_route: str = ""
    open: list[SavedFinding] = []
    more_open: bool = False
    active: list[SavedFinding] = []
    fixed: list[SavedFinding] = []


class DetailReader:
    """Read each Page once. A Context Packet needs less of it than an Obligation Inventory."""

    def __init__(self, conn: sqlite3.Connection, base_url: str, target: str) -> None:
        self._conn, self._base_url = conn, base_url
        fragment = target.startswith("/") and "#" in target
        self._selected = (finding_route(conn, target) if fragment else None) or ""

    def read(
        self,
        packet: Iterable[ImpactedPage],
        inventory: Iterable[ImpactedPage] = (),
        limits: InventoryLimits | None = None,
    ) -> dict[int, PageDetails]:
        previewed = {page.page_id: page for page in packet}
        listed = {page.page_id: page for page in inventory}
        found = {
            key: self._page(page, key in previewed, limits if key in listed else None)
            for key, page in (previewed | listed).items()
        }
        kept = limits.tests if limits else 0
        specs = {spec for page in found.values() for spec in (*page.specs, *page.linked[:kept])}
        checks = read_assertions(self._conn, sorted(specs))
        return {key: msgspec.structs.replace(page, checks=checks) for key, page in found.items()}

    def _page(self, page: ImpactedPage, packet: bool, limits: InventoryLimits | None) -> PageDetails:
        conn, key, route = self._conn, page.page_id, page.route_pattern
        count, specs = existing_tests(conn, key)
        samples, controls, regressed = list[str](), list[str](), 0
        if packet:
            samples, controls, regressed = page_hints(conn, key, route, page.frame_chain, self._base_url)
        elif limits and limits.details:
            samples, controls, regressed = page_hints(conn, key, route, "", limit=101)
        selected = self._selected if self._selected.partition("#")[0] == route else ""
        active, fixed = page_findings(conn, route) if limits else ([], [])
        listed = active
        if packet and (selected or not limits):
            listed = open_findings_for_page(conn, selected or route, _PACKET_FINDINGS + 1)
        return PageDetails(
            tests=count,
            specs=specs if packet else [],
            linked=sorted([*specs, *unlisted_tests(conn, key)]) if limits else [],
            samples=samples,
            controls=controls,
            regressed=regressed,
            finding_route=selected or route,
            open=listed[:_PACKET_FINDINGS],
            more_open=len(listed) > _PACKET_FINDINGS,
            active=active,
            fixed=fixed,
        )
