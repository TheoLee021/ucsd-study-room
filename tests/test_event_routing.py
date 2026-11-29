"""Listing and cancelling across the Price Center and library backends."""

import asyncio

import pytest

from study_room import booking, ems, libcal, library_record
from study_room.booking import BookingError, SessionExpiredError
from study_room.library_record import Booking
from study_room.models import CancelResult, Reservation

PC = Reservation(
    "Wed Dec 9, 2026", "1:00 PM - 2:00 PM", "Study Room 2", "Confirmed", "77"
)
LIBRARY = Reservation(
    "2026-12-09", "13:00 - 14:00", "Geisel 518: 5th Floor", "Confirmed", "", "geisel"
)
PAST = Reservation(
    "2026-11-01", "13:00 - 14:00", "Geisel 518: 5th Floor", "Past", "", "geisel"
)
LINK = "https://ucsd.libcal.com/equipment/cancel?id=bbbbbbbbbbbb"


def _events(monkeypatch, ems_outcome, coming, past=(), notes=()):
    seen = {}

    async def fake_ems():
        if isinstance(ems_outcome, Exception):
            raise ems_outcome
        return ems_outcome

    async def fake_libcal(cancel_links=None):
        seen["links"] = cancel_links
        return list(coming), list(past), list(notes)

    monkeypatch.setattr(ems, "my_events", fake_ems)
    monkeypatch.setattr(libcal, "my_bookings", fake_libcal)
    return seen


def test_events_list_price_center_then_library(monkeypatch):
    seen = _events(monkeypatch, [PC], [LIBRARY], [PAST], [libcal.STALE_NOTE])

    listing = asyncio.run(booking.my_events([LINK]))

    assert listing.reservations == [PC, LIBRARY]
    assert listing.past == [PAST]
    assert listing.notes == [libcal.STALE_NOTE]
    assert seen["links"] == [LINK]


def test_expired_session_still_lists_library_bookings(monkeypatch):
    _events(monkeypatch, SessionExpiredError("expired"), [LIBRARY])

    listing = asyncio.run(booking.my_events())

    assert listing.reservations == [LIBRARY]
    assert listing.notes == [
        "Price Center reservations were not listed: login required (session expired)."
    ]


def test_expired_session_raises_without_library_bookings(monkeypatch):
    _events(monkeypatch, SessionExpiredError("expired"), [], [PAST])

    with pytest.raises(SessionExpiredError):
        asyncio.run(booking.my_events())


def _cancel(monkeypatch, **kwargs):
    """Replace both backends' cancel; returns what the routed call got."""
    seen = {}

    async def fake_ems(date, room_name, reason, reservation_id=None):
        seen["ems"] = (date, room_name, reason, reservation_id)
        return CancelResult("cancelled", "ems")

    async def fake_libcal(link, booking_id=None, room_name=None):
        seen["libcal"] = (link, booking_id, room_name)
        return CancelResult("cancelled", "libcal")

    monkeypatch.setattr(ems, "cancel_reservation", fake_ems)
    monkeypatch.setattr(libcal, "cancel_by_link", fake_libcal)
    return asyncio.run(booking.cancel_reservation(**kwargs)), seen


def test_cancel_link_goes_to_libcal_without_a_reason(monkeypatch):
    result, seen = _cancel(monkeypatch, cancel_link=LINK, reservation_id="100000002")

    assert result.message == "libcal"
    assert seen == {"libcal": (LINK, "100000002", None)}


def test_reservation_id_goes_to_ems(monkeypatch):
    result, seen = _cancel(monkeypatch, reservation_id="77", reason="Other")

    assert result.message == "ems"
    assert seen == {"ems": ("", None, "Other", "77")}


def test_date_without_library_bookings_goes_to_ems(monkeypatch):
    _, seen = _cancel(monkeypatch, date="2026-12-09", reason="Other")

    assert seen == {"ems": ("2026-12-09", None, "Other", None)}


def test_date_with_a_recorded_library_booking_asks_for_the_link(monkeypatch):
    library_record.record(
        Booking("Geisel 518: 5th Floor", "2099-12-09", "13:00", "14:00")
    )

    result, seen = _cancel(monkeypatch, date="2099-12-09", reason="Other")

    assert result.status == "needs_link"
    assert "alerts@mail.libcal.com" in result.message
    assert [r.room for r in result.reservations] == ["Geisel 518: 5th Floor"]
    assert seen == {}


def test_library_room_without_a_link_asks_for_the_link(monkeypatch):
    result, seen = _cancel(
        monkeypatch, date="2099-12-09", room_name="WongAvery 131: 1st Floor"
    )

    assert result.status == "needs_link"
    assert result.reservations is None
    assert seen == {}


def test_price_center_cancel_without_a_reason_is_refused_before_any_browser():
    result = asyncio.run(booking.cancel_reservation(reservation_id="77"))

    assert result.status == "error"
    assert "Invalid cancel reason" in result.message


def test_bad_cancel_link_is_reported():
    with pytest.raises(BookingError, match="Not a library cancel link"):
        asyncio.run(booking.cancel_reservation(cancel_link="https://example.com"))
