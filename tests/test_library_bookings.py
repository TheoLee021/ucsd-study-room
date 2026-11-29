"""Listing library bookings and cancelling them through a cancel link."""

import asyncio
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from study_room import libcal, library_record
from study_room.library_record import BOOKED, CANCELLED, Booking
from study_room.models import BookingError

FIXTURES = Path(__file__).parent / "fixtures"
PAGE = (FIXTURES / "libcal_allspaces.html").read_text()
GRID = json.loads((FIXTURES / "libcal_grid_wongavery.json").read_text())
# Cancel pages saved from the live site (no login), tokens and ids replaced:
# a cancelled booking, a live one, and one link covering two live bookings.
PAGES = {
    "aaaaaaaaaaaa": (FIXTURES / "libcal_cancel_cancelled.html").read_text(),
    "bbbbbbbbbbbb": (FIXTURES / "libcal_cancel_live.html").read_text(),
    "cccccccccccc": (FIXTURES / "libcal_cancel_two.html").read_text(),
}
CANCELLED_LINK, LIVE_LINK, TWO_LINK = (
    f"https://ucsd.libcal.com/equipment/cancel?id={token}" for token in PAGES
)
GEISEL_2070 = Booking("Geisel 2070: 2nd Floor East", "2026-12-09", "13:00", "14:00")
WONGAVERY_131 = Booking("WongAvery 131: 1st Floor", "2026-12-09", "13:00", "14:00")
GEISEL_619 = Booking("Geisel 619: 6th Floor", "2026-12-09", "15:00", "16:30")
GEISEL_620 = Booking("Geisel 620: 6th Floor", "2026-12-09", "17:30", "18:30")
# In the saved availability for 2026-11-30, 14:00-15:00 is open in one and taken
# in the other.
OPEN_AGAIN = Booking("WongAvery 106: 1st Floor", "2026-11-30", "14:00", "15:00")
STILL_TAKEN = Booking("WongAvery 230: 2nd Floor", "2026-11-30", "14:00", "15:00")
NOW = datetime(2026, 11, 29, 12, 0)


def _site(seen, answer=None, grid=GRID):
    """LibCal: cancel pages by token, `answer` to a cancel, and availability."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/equipment/cancel":
            html = PAGES.get(request.url.params["id"])
            return httpx.Response(200 if html else 404, text=html or "Whoops!")
        if path.startswith("/ajax/equipment/cancel/"):
            if isinstance(answer, int):
                return httpx.Response(answer, text="Server Error")
            return httpx.Response(200, json=answer)
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        if isinstance(grid, int):
            return httpx.Response(grid, text="Forbidden")
        return httpx.Response(200, json=grid)

    return httpx.MockTransport(handler)


def _cancels(seen):
    return [r.url.path for r in seen if r.method == "POST"]


def _statuses():
    return {b.room: b.status for b in library_record.load()}


# === cancel links ===


def test_cancel_token_reads_a_bare_link():
    assert libcal.cancel_token(LIVE_LINK) == "bbbbbbbbbbbb"


def test_cancel_token_reads_a_link_wrapped_by_a_mail_gateway():
    wrapped = (
        "https://urldefense.com/v3/__https://ucsd.libcal.com/equipment/cancel"
        "?id=bbbbbbbbbbbb__;!!Mih3wA!AUuO-X2A4ardoN_QzBFM$"
    )

    assert libcal.cancel_token(wrapped) == "bbbbbbbbbbbb"


@pytest.mark.parametrize(
    "link",
    [
        "https://example.com/equipment/cancel?id=bbbbbbbbbbbb",
        "https://ucsd.libcal.com/space/103864",
        "bbbbbbbbbbbb",
    ],
)
def test_cancel_token_rejects_other_text(link):
    with pytest.raises(BookingError, match="Not a library cancel link"):
        libcal.cancel_token(link)


def test_parse_cancel_page_reads_a_live_booking():
    assert libcal.parse_cancel_page(PAGES["bbbbbbbbbbbb"]) == [
        libcal.LinkedBooking("100000002", WONGAVERY_131, live=True)
    ]


def test_parse_cancel_page_tells_a_cancelled_booking():
    assert libcal.parse_cancel_page(PAGES["aaaaaaaaaaaa"]) == [
        libcal.LinkedBooking("100000001", GEISEL_2070, live=False)
    ]


def test_parse_cancel_page_reads_every_booking_on_the_link():
    assert libcal.parse_cancel_page(PAGES["cccccccccccc"]) == [
        libcal.LinkedBooking("100000003", GEISEL_619, live=True),
        libcal.LinkedBooking("100000004", GEISEL_620, live=True),
    ]


def test_parse_cancel_page_rejects_a_page_without_bookings():
    with pytest.raises(ValueError, match="no bookings"):
        libcal.parse_cancel_page("<html><body>Whoops!</body></html>")


# === cancel_by_link ===


def _cancel(link, answer=None, seen=None, **kwargs):
    transport = _site([] if seen is None else seen, answer)
    return asyncio.run(
        libcal.cancel_by_link(link, transport=transport, now=NOW, **kwargs)
    )


def test_cancel_posts_the_booking_and_marks_the_record():
    library_record.record(WONGAVERY_131)
    seen = []

    result = _cancel(LIVE_LINK, {"success": True, "moreRemaining": False}, seen)

    assert result.status == "cancelled"
    assert result.message == (
        "Cancelled: WongAvery 131: 1st Floor (2026-12-09 13:00-14:00)."
    )
    assert _cancels(seen) == ["/ajax/equipment/cancel/bbbbbbbbbbbb/100000002"]
    assert seen[-1].headers["referer"] == LIVE_LINK
    assert _statuses() == {WONGAVERY_131.room: CANCELLED}


def test_cancel_of_a_booking_not_on_record_leaves_the_record_alone():
    result = _cancel(LIVE_LINK, {"success": True})

    assert result.status == "cancelled"
    assert library_record.load() == []


def test_cancel_of_an_already_cancelled_booking_only_updates_the_record():
    library_record.record(GEISEL_2070)
    seen = []

    result = _cancel(CANCELLED_LINK, {"success": True}, seen)

    assert result.status == "error"
    assert "already cancelled or over" in result.message
    assert _cancels(seen) == []
    assert _statuses() == {GEISEL_2070.room: CANCELLED}


def test_cancel_of_a_link_with_two_bookings_asks_which():
    seen = []

    result = _cancel(TWO_LINK, {"success": True}, seen)

    assert result.status == "needs_selection"
    assert [(r.room, r.time, r.reservation_id) for r in result.reservations] == [
        ("Geisel 619: 6th Floor", "15:00 - 16:30", "100000003"),
        ("Geisel 620: 6th Floor", "17:30 - 18:30", "100000004"),
    ]
    assert _cancels(seen) == []


def test_cancel_of_one_of_two_bookings_by_id():
    library_record.record(GEISEL_619)
    library_record.record(GEISEL_620)
    seen = []

    result = _cancel(
        TWO_LINK,
        {"success": True, "moreRemaining": True},
        seen,
        booking_id="100000004",
    )

    assert result.message == (
        "Cancelled: Geisel 620: 6th Floor (2026-12-09 17:30-18:30). "
        "1 other booking(s) on this link remain."
    )
    assert _cancels(seen) == ["/ajax/equipment/cancel/cccccccccccc/100000004"]
    assert _statuses() == {GEISEL_619.room: BOOKED, GEISEL_620.room: CANCELLED}


def test_cancel_of_one_of_two_bookings_by_room():
    seen = []

    result = _cancel(
        TWO_LINK, {"success": True}, seen, room_name="Geisel 619: 6th Floor"
    )

    assert result.status == "cancelled"
    assert _cancels(seen) == ["/ajax/equipment/cancel/cccccccccccc/100000003"]


def test_cancel_with_a_choice_the_link_does_not_cover_cancels_nothing():
    seen = []

    result = _cancel(LIVE_LINK, {"success": True}, seen, booking_id="999")

    assert result.status == "error"
    assert "no such booking" in result.message
    assert [r.room for r in result.reservations] == [WONGAVERY_131.room]
    assert _cancels(seen) == []


def test_cancel_reports_libcals_refusal():
    library_record.record(WONGAVERY_131)

    with pytest.raises(BookingError, match="refused the cancellation: Too late"):
        _cancel(LIVE_LINK, {"success": False, "error": "<b>Too late</b>"})

    assert _statuses() == {WONGAVERY_131.room: BOOKED}


def test_cancel_reports_an_unconfirmed_cancellation():
    with pytest.raises(BookingError, match="did not confirm the cancellation"):
        _cancel(LIVE_LINK, 500)


def test_cancel_rejects_a_link_libcal_does_not_know():
    with pytest.raises(BookingError, match="does not know this cancel link"):
        _cancel("https://ucsd.libcal.com/equipment/cancel?id=dddddddddddd")


# === my_bookings ===


def _list(links=None, grid=GRID, seen=None, now=NOW):
    transport = _site([] if seen is None else seen, grid=grid)
    return asyncio.run(libcal.my_bookings(links, transport=transport, now=now))


def test_empty_record_lists_nothing_without_network():
    seen = []

    assert _list(seen=seen) == ([], [], [])
    assert seen == []


def test_recorded_booking_is_listed_with_a_staleness_note():
    library_record.record(STILL_TAKEN)

    coming, past, notes = _list()

    assert [(r.date, r.time, r.room, r.status, r.reservation_id) for r in coming] == [
        ("2026-11-30", "14:00 - 15:00", STILL_TAKEN.room, "Confirmed", "")
    ]
    assert coming[0].location == "wongavery"
    assert past == []
    assert notes == [libcal.STALE_NOTE]


def test_booking_whose_time_is_open_again_becomes_cancelled():
    library_record.record(OPEN_AGAIN)
    library_record.record(STILL_TAKEN)

    coming, past, _ = _list()

    assert [r.room for r in coming] == [STILL_TAKEN.room]
    assert [(r.room, r.status) for r in past] == [(OPEN_AGAIN.room, "Cancelled")]
    assert _statuses() == {OPEN_AGAIN.room: CANCELLED, STILL_TAKEN.room: BOOKED}


def test_failed_availability_lookup_keeps_the_booking_and_says_so():
    library_record.record(OPEN_AGAIN)

    coming, _, notes = _list(grid=403)

    assert [r.room for r in coming] == [OPEN_AGAIN.room]
    assert "2026-11-30 were not checked against LibCal" in notes[0]
    assert _statuses() == {OPEN_AGAIN.room: BOOKED}


def test_booking_under_way_is_not_checked_against_availability():
    library_record.record(OPEN_AGAIN)
    seen = []

    coming, _, _ = _list(seen=seen, now=datetime(2026, 11, 30, 14, 30))

    assert [r.room for r in coming] == [OPEN_AGAIN.room]
    assert seen == []


def test_booking_that_is_over_moves_to_the_past():
    library_record.record(STILL_TAKEN)

    coming, past, notes = _list(now=datetime(2026, 11, 30, 15, 0))

    assert coming == []
    assert [(r.room, r.status) for r in past] == [(STILL_TAKEN.room, "Past")]
    assert notes == []
    assert _statuses() == {STILL_TAKEN.room: BOOKED}


def test_past_bookings_are_listed_newest_first():
    library_record.record(STILL_TAKEN)
    library_record.record(GEISEL_620)
    library_record.record(GEISEL_619)

    _, past, _ = _list(now=datetime(2027, 1, 1))

    assert [r.room for r in past] == [
        GEISEL_620.room,
        GEISEL_619.room,
        STILL_TAKEN.room,
    ]


def test_cancel_links_add_live_bookings_the_record_lacks():
    seen = []

    coming, _, notes = _list([LIVE_LINK, TWO_LINK], seen=seen)

    assert [r.room for r in coming] == [
        WONGAVERY_131.room,
        GEISEL_619.room,
        GEISEL_620.room,
    ]
    assert notes == []
    assert _cancels(seen) == []
    assert set(_statuses().values()) == {BOOKED}


def test_cancel_link_settles_a_recorded_booking_as_cancelled():
    library_record.record(GEISEL_2070)

    coming, past, notes = _list([CANCELLED_LINK])

    assert coming == []
    assert [(r.room, r.status) for r in past] == [(GEISEL_2070.room, "Cancelled")]
    assert notes == []


def test_cancelled_link_for_a_booking_not_on_record_adds_nothing():
    assert _list([CANCELLED_LINK]) == ([], [], [])
    assert library_record.load() == []


def test_unreadable_cancel_link_is_noted_and_the_rest_still_listed():
    coming, _, notes = _list(["not a link", LIVE_LINK])

    assert [r.room for r in coming] == [WONGAVERY_131.room]
    assert len(notes) == 1
    assert notes[0].startswith("A cancel link was not checked: Not a library")


def test_recorded_bookings_on_a_date():
    library_record.record(WONGAVERY_131)
    library_record.record(GEISEL_619)
    library_record.record(
        Booking("Geisel 518: 5th Floor", "2026-12-09", "09:00", "09:30")
    )
    library_record.mark_cancelled(GEISEL_619.key)

    def rooms(*args):
        return [r.room for r in libcal.recorded_bookings(*args, now=NOW)]

    assert rooms("2026-12-09") == [WONGAVERY_131.room, "Geisel 518: 5th Floor"]
    assert rooms("2026-12-09", WONGAVERY_131.room) == [WONGAVERY_131.room]
    assert rooms("2026-12-10") == []
