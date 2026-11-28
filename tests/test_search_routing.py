import asyncio

import pytest

from study_room import booking, ems, libcal
from study_room.booking import BookingError, SessionExpiredError
from study_room.models import Room, SearchResult

PC_ROOM = Room(name="Price Center Study Room 2", available=True, capacity=4)
GEISEL_BIG = Room(
    name="Geisel 2072: 2nd Floor East",
    available=True,
    location="geisel",
    category="Geisel Floors 1 & 2 Study Rooms",
    capacity=8,
)
GEISEL_SMALL = Room(
    name="Geisel 518: 5th Floor",
    available=True,
    location="geisel",
    category="Geisel Tower Study Rooms (Floors 5-7)",
    capacity=4,
)


def _backends(monkeypatch, ems_outcome, libcal_outcome):
    """Replace both backends; an Exception outcome is raised. Returns the call log."""
    calls = {}

    async def fake_ems(date, start, end):
        calls["ems"] = True
        if isinstance(ems_outcome, Exception):
            raise ems_outcome
        return ems_outcome

    async def fake_libcal(date, start, end, locations):
        calls["libcal"] = locations
        if isinstance(libcal_outcome, Exception):
            raise libcal_outcome
        return libcal_outcome

    monkeypatch.setattr(ems, "search_rooms", fake_ems)
    monkeypatch.setattr(libcal, "search", fake_libcal)
    return calls


def _search(**kwargs):
    return asyncio.run(booking.search_rooms("2026-12-01", "14:00", "15:00", **kwargs))


def test_searches_every_location_by_default(monkeypatch):
    calls = _backends(
        monkeypatch,
        SearchResult(rooms=[PC_ROOM], my_bookings=["mine"]),
        SearchResult(rooms=[GEISEL_BIG], notes=["library note"]),
    )

    result = _search()

    assert calls == {"ems": True, "libcal": ["geisel", "wongavery"]}
    assert result.rooms == [PC_ROOM, GEISEL_BIG]
    assert result.my_bookings == ["mine"]
    assert result.notes == ["library note"]


def test_library_location_skips_price_center(monkeypatch):
    calls = _backends(monkeypatch, None, SearchResult(rooms=[GEISEL_BIG]))

    result = _search(location="geisel")

    assert calls == {"libcal": ["geisel"]}
    assert result.rooms == [GEISEL_BIG]


def test_price_center_location_skips_libraries(monkeypatch):
    calls = _backends(monkeypatch, SearchResult(rooms=[PC_ROOM]), None)

    assert _search(location="price_center").rooms == [PC_ROOM]
    assert calls == {"ems": True}


def test_people_filters_by_capacity_but_keeps_unknown(monkeypatch):
    unknown = Room(name="Custom Room", available=True)
    _backends(
        monkeypatch,
        SearchResult(rooms=[PC_ROOM, unknown]),
        SearchResult(rooms=[GEISEL_BIG, GEISEL_SMALL]),
    )

    assert _search(people=5).rooms == [unknown, GEISEL_BIG]


def test_expired_session_still_returns_library_rooms(monkeypatch):
    _backends(
        monkeypatch,
        SessionExpiredError("Session expired."),
        SearchResult(rooms=[GEISEL_BIG]),
    )

    result = _search()

    assert result.rooms == [GEISEL_BIG]
    assert result.notes == [
        "Price Center rooms were not searched: login required (session expired)."
    ]


def test_library_failure_still_returns_price_center_rooms(monkeypatch):
    _backends(
        monkeypatch,
        SearchResult(rooms=[PC_ROOM]),
        BookingError("Library room lookup failed: boom"),
    )

    result = _search()

    assert result.rooms == [PC_ROOM]
    assert result.notes == [
        "Library rooms were not searched: Library room lookup failed: boom"
    ]


def test_expired_session_raises_when_only_price_center_asked(monkeypatch):
    _backends(monkeypatch, SessionExpiredError("Session expired."), None)

    with pytest.raises(SessionExpiredError):
        _search(location="price_center")


def test_both_backends_failing_raises_with_both_reasons(monkeypatch):
    _backends(
        monkeypatch, SessionExpiredError("Session expired."), BookingError("boom")
    )

    with pytest.raises(BookingError, match="login required.*boom"):
        _search()


def test_unknown_location_is_rejected(monkeypatch):
    calls = _backends(monkeypatch, None, None)

    with pytest.raises(BookingError, match="Unknown location 'library'"):
        _search(location="library")
    assert calls == {}


def test_fallback_search_marks_merged_result_undetailed(monkeypatch):
    _backends(
        monkeypatch,
        SearchResult(rooms=[PC_ROOM], detailed=False),
        SearchResult(rooms=[GEISEL_BIG]),
    )

    assert not _search().detailed


def _book(monkeypatch, room_name):
    async def fake_ems(date, start, end, name):
        return f"ems:{name}"

    async def fake_libcal(date, start, end, name):
        return f"libcal:{name}"

    monkeypatch.setattr(ems, "book_room", fake_ems)
    monkeypatch.setattr(libcal, "book_room", fake_libcal)
    return asyncio.run(booking.book_room("2026-12-01", "14:00", "15:00", room_name))


def test_library_rooms_are_booked_through_libcal(monkeypatch):
    assert _book(monkeypatch, "Geisel 518: 5th Floor") == "libcal:Geisel 518: 5th Floor"
    assert _book(monkeypatch, "WongAvery 230: 2nd Floor").startswith("libcal:")


def test_other_rooms_are_booked_through_ems(monkeypatch):
    assert _book(monkeypatch, "Price Center Study Room 2").startswith("ems:")
