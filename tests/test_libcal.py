import asyncio
import json
from collections import Counter
from datetime import date, time
from pathlib import Path

import httpx
import pytest

from study_room import libcal
from study_room.libcal import Space, free_rooms, parse_spaces
from study_room.models import BookingError

FIXTURES = Path(__file__).parent / "fixtures"
# Saved from the live site (no login): the all-spaces page, and WongAvery's
# availability for 2026-11-30.
PAGE = (FIXTURES / "libcal_allspaces.html").read_text()
GRID = json.loads((FIXTURES / "libcal_grid_wongavery.json").read_text())
DAY = date(2026, 11, 30)
EMPTY_GRID = {"slots": [], "bookings": [], "windowEnd": False}


def _slot(item_id, start, end, class_name=None):
    slot = {
        "itemId": item_id,
        "start": f"2026-11-30 {start}:00",
        "end": f"2026-11-30 {end}:00",
    }
    if class_name:
        slot["className"] = class_name
    return slot


ROOM = Space(
    eid=1, name="WongAvery 1", capacity=4, location="wongavery", category="Rooms"
)


# === parse_spaces ===


def test_parse_spaces_reads_study_rooms_from_real_page():
    spaces = parse_spaces(PAGE)

    assert Counter(s.location for s in spaces) == {"geisel": 35, "wongavery": 24}
    assert spaces[0] == Space(
        eid=102827,
        name="Geisel 1040: 1st Floor West",
        capacity=5,
        location="geisel",
        category="Geisel Floors 1 & 2 Study Rooms",
    )


def test_parse_spaces_skips_special_purpose_spaces():
    names = " ".join(s.name for s in parse_spaces(PAGE))

    assert "Sensory" not in names
    assert "Video Conferencing" not in names
    assert "Student Community" not in names


def test_parse_spaces_rejects_page_without_rooms():
    with pytest.raises(ValueError, match="no rooms found"):
        parse_spaces("<html><body>Maintenance</body></html>")


# === free_rooms ===


def test_free_rooms_on_real_availability():
    spaces = parse_spaces(PAGE)

    names = [r.name for r in free_rooms(spaces, GRID["slots"], DAY, time(14), time(15))]

    assert len(names) == 16
    assert names[0] == "WongAvery 106: 1st Floor"  # page order; 105 is booked
    assert "WongAvery 230: 2nd Floor" not in names  # booked 14:00-17:00


def test_free_rooms_carry_location_category_and_capacity():
    spaces = parse_spaces(PAGE)

    room = free_rooms(spaces, GRID["slots"], DAY, time(14), time(15))[0]

    assert (room.location, room.category, room.capacity) == (
        "wongavery",
        "WongAvery Study Rooms",
        6,
    )
    assert room.bookable


def test_free_rooms_needs_every_slot_in_the_range():
    slots = [_slot(1, "10:00", "10:30"), _slot(1, "10:30", "11:00", "s-lc-eq-checkout")]

    assert free_rooms([ROOM], slots, DAY, time(10), time(10, 30))
    assert not free_rooms([ROOM], slots, DAY, time(10), time(11))


def test_free_rooms_rejects_closing_padding_slot():
    # The day's last slot is a 15-minute one the site never lets you book.
    assert not free_rooms(parse_spaces(PAGE), GRID["slots"], DAY, time(19), time(20))
    assert not free_rooms(
        [ROOM], [_slot(1, "19:30", "19:45")], DAY, time(19, 30), time(20)
    )


def test_free_rooms_ignores_rooms_missing_from_the_page():
    slots = [_slot(1, "10:00", "10:30"), _slot(999, "10:00", "10:30")]

    assert [r.name for r in free_rooms([ROOM], slots, DAY, time(10), time(10, 30))] == [
        "WongAvery 1"
    ]


# === search ===


def _transport(grids, seen=None):
    """Serve the saved page, plus `grids` (payload or status code) by location id."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        form = dict(httpx.QueryParams(request.content.decode()))
        answer = grids[int(form["lid"])]
        if isinstance(answer, int):
            return httpx.Response(answer, text="Forbidden")
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handler)


def _search(start, end, locations, grids, seen=None, day="2026-11-30"):
    return asyncio.run(
        libcal.search(day, start, end, locations, transport=_transport(grids, seen))
    )


def test_search_returns_free_rooms_per_location():
    seen = []
    result = _search(
        "14:00",
        "15:00",
        ["geisel", "wongavery"],
        {11273: EMPTY_GRID, 11274: GRID},
        seen,
    )

    assert len(result.rooms) == 16
    assert {r.location for r in result.rooms} == {"wongavery"}
    assert result.notes == []
    posts = [r for r in seen if r.method == "POST"]
    assert len(posts) == 2
    assert all(
        r.headers["referer"] == "https://ucsd.libcal.com/allspaces" for r in posts
    )
    assert b"start=2026-11-30&end=2026-12-01" in posts[0].content


def test_search_only_asks_for_requested_locations():
    seen = []
    _search("14:00", "15:00", ["wongavery"], {11274: GRID}, seen)

    assert len([r for r in seen if r.method == "POST"]) == 1


def test_search_skips_times_off_the_half_hour_without_network():
    seen = []
    result = _search("14:10", "15:00", ["wongavery"], {}, seen)

    assert result.rooms == []
    assert result.notes == [libcal.UNALIGNED_NOTE]
    assert seen == []


def test_search_rejects_end_before_start():
    with pytest.raises(BookingError, match="End time must be after start time"):
        _search("15:00", "14:00", ["wongavery"], {})


def test_search_notes_date_past_booking_window():
    past = {"slots": [], "bookings": [], "windowEnd": True}
    result = _search("14:00", "15:00", ["wongavery"], {11274: past})

    assert result.rooms == []
    assert result.notes == [libcal.WINDOW_NOTE]


def test_search_closed_day_has_no_rooms_and_no_note():
    result = _search("14:00", "15:00", ["wongavery"], {11274: EMPTY_GRID})

    assert result.rooms == []
    assert result.notes == []


def test_search_reports_http_failure():
    with pytest.raises(BookingError, match="Library room search failed"):
        _search("14:00", "15:00", ["wongavery"], {11274: 403})


def test_search_reports_unreadable_availability():
    with pytest.raises(BookingError, match="Library room search failed"):
        _search("14:00", "15:00", ["wongavery"], {11274: {"error": "nope"}})


def test_is_library_room():
    assert libcal.is_library_room("Geisel 518: 5th Floor")
    assert libcal.is_library_room("WongAvery 230: 2nd Floor")
    assert not libcal.is_library_room("Price Center Study Room 2")
