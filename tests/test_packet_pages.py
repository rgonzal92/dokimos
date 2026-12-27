"""Lay out the Pages of a Context Packet from data in memory. Nothing here opens a database."""

import msgspec
import pytest

from dokimos.store import codemap_store as store
from dokimos.store.navigation import Spec
from dokimos.surface.packet_pages import PAGE_BUDGET, choose_pages, packet_pages


def lead(
    route: str, key: int = 0, git: str | None = None, reason: str = "", *, site: str | None = None
) -> store.PageLead:
    page = {
        "page_id": key,
        "route_pattern": route,
        "churn_30d": 0,
        "frame_chain": "",
        "reason": reason or route,
    }
    return msgspec.convert({"page": page, "ticket_site": site, "git_reason": git}, store.PageLead)


def leads(*routes: str) -> tuple[store.PageLead, ...]:
    return tuple(lead(route, key) for key, route in enumerate(routes))


def ranking(
    pages: tuple[store.PageLead, ...],
    first: tuple[store.PageLead, ...] | None = None,
    *,
    more: tuple[str, ...] = (),
    named: dict[str, str] | None = None,
) -> store.PacketRanking:
    """Rank these Pages. Names from the ticket only matter to a keyword ranking."""
    return msgspec.convert(
        {
            "pages": {"leads": pages, "more": more},
            "first": None if first is None else {"leads": first},
            "named": named or {},
            "keyword": named is not None,
        },
        store.PacketRanking,
    )


def routes(found: tuple[store.PageLead, ...]) -> list[str]:
    return [lead.page.route_pattern for lead in found]


@pytest.mark.parametrize("room", [1, 10])
def test_named_page_is_promoted_only_when_the_keyword_pages_leave_no_room(room: int) -> None:
    pad = "x" * (PAGE_BUDGET * 2 // 3 if room == 1 else 20)
    pages = leads("/orders/" + pad, "/invoices/" + pad, "/other")
    shown = choose_pages(ranking(pages, named={"/other": ""}))
    if room == 1:
        assert routes(shown) == ["/other", "/orders/" + pad]
        assert shown[0].reason == "ticket name"
    else:
        assert shown == pages and all(page.ticket_site is None for page in shown)


def test_promoting_one_named_page_never_drops_another() -> None:
    long = ["/" + letter * 300 for letter in "abcd"]
    pages = leads(*long)
    named = {long[2]: "web:C.tsx:1", long[3]: "web:D.tsx:1"}
    shown = choose_pages(ranking(pages, named=named))
    assert routes(shown) == [long[3], long[2], long[0]]
    assert [page.reason for page in shown[:2]] == ["phrase lead (web:D.tsx:1)", long[2]], "labels take room"


def test_named_keyword_pages_never_push_out_a_page_that_only_the_ticket_led_to() -> None:
    kept, _, cut = first = leads("/" + "a" * 320, "/" + "b" * 400, "/" + "c" * 320)
    only_named = lead("/" + "z" * 320, 9, reason="exact route", site="")
    named = {page.page.route_pattern: "web:A.tsx:1" for page in (kept, cut)}
    shown = choose_pages(ranking((only_named, *first), first, named=named))
    assert routes(shown) == routes((only_named, cut))


def test_named_page_that_a_later_search_ranked_too_low_is_still_shown() -> None:
    first = leads(*("/" + letter * 200 for letter in "abcdefg"))
    lost = first[-1].page.route_pattern
    later = (lead("/first", 9), *first[:-1])
    shown = choose_pages(ranking(later, first, more=(lost,), named={lost: ""}))
    assert routes(shown)[:2] == [lost, "/first"]


def test_only_a_page_that_fitted_before_the_names_keeps_its_git_lead() -> None:
    first = leads(*("/" + letter * 400 for letter in "abc"))
    top, _, last = routes(first)
    named = (lead(last, 2, "", "Panel"), lead(top, 0, "", "Panel"))
    shown = choose_pages(ranking(named, first))
    assert [page.reason for page in shown] == ["Panel", "Git lead · Panel"]


def test_pages_left_out_keep_their_details_out() -> None:
    pages = leads("/kept", *("/" + letter * 400 for letter in "abc"))
    details = {
        key: store.PageDetails(
            tests=1, specs=[Spec("a.spec.ts", f"checks {key}")], controls=[f"control_{key}"], regressed=1
        )
        for key in range(4)
    }
    shown = packet_pages(store.Dossier(ranking=ranking(pages), details=details), None, False)
    assert "checks 0" in shown.lines[0] and shown.lines[-1].startswith("Gaps: affected Pages not shown (")
    kept = len(shown.lines) - 1
    assert 1 <= kept < 4 and shown.controls[0].startswith(f"Warning: a11y_regressed={kept} ")
    assert f"control_{kept - 1}" in shown.controls and f"control_{kept}" not in shown.controls
