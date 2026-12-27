"""Lay out the Pages of a Context Packet from data in memory. Nothing here opens a database."""

import pytest

from dokimos.store import codemap_store as store
from dokimos.store.navigation import Spec
from dokimos.surface.packet_pages import PAGE_BUDGET, choose_pages, packet_pages


def lead(route: str, key: int = 0, git: str | None = None, reason: str = "") -> store.PageLead:
    return store.PageLead(store.ImpactedPage(key, route, 0, "", reason or route), git_reason=git)


def ranked(*routes: str, git: str | None = None) -> store.PageRanking:
    return store.PageRanking(tuple(lead(route, key, git) for key, route in enumerate(routes)))


def routes(leads: tuple[store.PageLead, ...]) -> list[str]:
    return [found.page.route_pattern for found in leads]


@pytest.mark.parametrize("room", [1, 10])
def test_named_page_is_promoted_only_when_the_keyword_pages_leave_no_room(room: int) -> None:
    pad = "x" * (PAGE_BUDGET * 2 // 3 if room == 1 else 20)
    pages = ranked("/orders/" + pad, "/invoices/" + pad, "/other")
    shown = choose_pages(store.PacketRanking(pages, named={"/other": ""}, keyword=True))
    if room == 1:
        assert routes(shown) == ["/other", "/orders/" + pad]
        assert shown[0].reason == "ticket name"
    else:
        assert shown == pages.leads and all(page.ticket_site is None for page in shown)


def test_promoting_one_named_page_never_drops_another() -> None:
    long = ["/" + letter * 300 for letter in "abcd"]
    pages = ranked(*long)
    named = {long[2]: "web:C.tsx:1", long[3]: "web:D.tsx:1"}
    shown = choose_pages(store.PacketRanking(pages, named=named, keyword=True))
    assert routes(shown) == long[2:]
    assert [page.reason for page in shown] == ["phrase lead (web:C.tsx:1)", "phrase lead (web:D.tsx:1)"]


def test_named_page_that_a_later_search_ranked_too_low_is_still_shown() -> None:
    first = ranked(*("/" + letter * 200 for letter in "abcdefg"))
    lost = first.leads[-1].page.route_pattern
    later = store.PageRanking((lead("/first", 9), *first.leads[:-1]), (lost,))
    shown = choose_pages(store.PacketRanking(later, first, {lost: ""}, keyword=True))
    assert routes(shown)[:2] == [lost, "/first"]


def test_only_a_page_that_fitted_before_the_names_keeps_its_git_lead() -> None:
    first = ranked(*("/" + letter * 400 for letter in "abc"))
    top, _, last = routes(first.leads)
    named = store.PageRanking((lead(last, 2, "", "Panel"), lead(top, 0, "", "Panel")))
    shown = choose_pages(store.PacketRanking(named, first))
    assert [page.reason for page in shown] == ["Panel", "Git lead · Panel"]


def test_pages_left_out_keep_their_details_out() -> None:
    pages = ranked("/kept", *("/" + letter * 400 for letter in "abc"))
    details = {
        key: store.PageDetails(
            tests=1, specs=[Spec("a.spec.ts", f"checks {key}")], controls=[f"control_{key}"], regressed=1
        )
        for key in range(4)
    }
    shown = packet_pages(store.Dossier(ranking=store.PacketRanking(pages), details=details), None, False)
    assert "checks 0" in shown.lines[0] and shown.lines[-1].startswith("Gaps: affected Pages not shown (")
    kept = len(shown.lines) - 1
    assert 1 <= kept < 4 and shown.controls[0].startswith(f"Warning: a11y_regressed={kept} ")
    assert f"control_{kept - 1}" in shown.controls and f"control_{kept}" not in shown.controls
