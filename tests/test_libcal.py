import asyncio
import json
from collections import Counter
from datetime import date, time
from pathlib import Path

import httpx
import pytest

from study_room import libcal, library_record
from study_room.libcal import Space, free_rooms, parse_spaces
from study_room.library_record import Booking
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
    eid=1,
    name="WongAvery 1",
    capacity=4,
    location="wongavery",
    category="Rooms",
    gid=35690,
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
        gid=35688,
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
    with pytest.raises(BookingError, match="Library room lookup failed"):
        _search("14:00", "15:00", ["wongavery"], {11274: 403})


def test_search_reports_unreadable_availability():
    with pytest.raises(BookingError, match="Library room lookup failed"):
        _search("14:00", "15:00", ["wongavery"], {11274: {"error": "nope"}})


def test_is_library_room():
    assert libcal.is_library_room("Geisel 518: 5th Floor")
    assert libcal.is_library_room("WongAvery 230: 2nd Floor")
    assert not libcal.is_library_room("Price Center Study Room 2")


# === booking ===


class _FakeResponse:
    def __init__(self, data, status=200):
        self._data = data
        self.status = status
        self.ok = status < 400

    async def json(self):
        return self._data

    async def text(self):
        return self._data if isinstance(self._data, str) else ""


class _FakeApi:
    """Stands in for the browser context's request API; answers posts in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.posts = []

    async def post(self, url, form, headers):
        self.posts.append((url, form, headers))
        answer = self.answers.pop(0)
        return answer if isinstance(answer, _FakeResponse) else _FakeResponse(answer)


def _pending(end, options=("10:30", "11:00", "11:30")):
    """LibCal's answer after selecting a 10:00 start."""
    return {
        "bookings": [
            {
                "id": 1,
                "eid": 1,
                "seat_id": 0,
                "gid": 35690,
                "lid": 11274,
                "start": "2026-11-30 10:00:00",
                "end": f"2026-11-30 {end}:00",
                "checksum": f"sum-{end}",
                "options": [f"2026-11-30 {o}:00" for o in options],
                "optionChecksums": [f"option-{o}" for o in options],
            }
        ],
        "limitIssues": None,
    }


START_SLOT = {**_slot(1, "10:00", "10:30"), "checksum": "slot-sum"}
REDIRECT = {"redirect": "/spaces/auth?returnUrl=%2Fspace%2F1"}


def _hold(api, end):
    return asyncio.run(libcal._hold_times(api, ROOM, START_SLOT, DAY, end))


def test_hold_times_keeps_default_end_when_it_matches():
    api = _FakeApi(_pending("11:00"), REDIRECT)

    url = _hold(api, time(11))

    assert url == "https://ucsd.libcal.com/spaces/auth?returnUrl=%2Fspace%2F1"
    (add_url, add_form, add_headers), (times_url, times_form, _) = api.posts
    assert add_url.endswith("/spaces/availability/booking/add")
    assert add_form["add[start]"] == "2026-11-30 10:00"
    assert add_form["add[checksum]"] == "slot-sum"
    assert add_headers == {"Referer": "https://ucsd.libcal.com/space/1"}
    assert times_url.endswith("/ajax/space/times")
    assert times_form["bookings[0][end]"] == "2026-11-30 11:00:00"
    assert times_form["bookings[0][checksum]"] == "sum-11:00"


def test_hold_times_moves_end_to_the_requested_time():
    api = _FakeApi(_pending("11:00"), _pending("10:30"), REDIRECT)

    _hold(api, time(10, 30))

    _, update_form, _ = api.posts[1]
    assert update_form["update[end]"] == "2026-11-30 10:30:00"
    assert update_form["update[checksum]"] == "option-10:30"
    assert api.posts[2][1]["bookings[0][checksum]"] == "sum-10:30"


def test_hold_times_rejects_end_libcal_does_not_offer():
    api = _FakeApi(_pending("11:00"))

    with pytest.raises(BookingError, match=r"latest end: 11:30"):
        _hold(api, time(13))
    assert len(api.posts) == 1


def test_hold_times_reports_libcal_error_as_text():
    api = _FakeApi({"error": "<p>Sorry, this <b>exceeds</b> the daily limit.</p>"})

    with pytest.raises(BookingError, match="Sorry, this exceeds the daily limit."):
        _hold(api, time(11))


def test_hold_times_stops_on_limit_issues():
    api = _FakeApi({**_pending("11:00"), "limitIssues": [{"type": "duration"}]})

    with pytest.raises(BookingError, match="booking limit reached"):
        _hold(api, time(11))
    assert len(api.posts) == 1


def test_hold_times_reports_http_failure():
    api = _FakeApi(_FakeResponse({}, status=403))

    with pytest.raises(BookingError, match=r"answered 403 to \S+add\.$"):
        _hold(api, time(11))


def test_hold_times_reports_libcals_reason_for_an_http_failure():
    # As the live site answered an end time it had not offered.
    api = _FakeApi(_FakeResponse("Invalid Checksum.", status=400))

    with pytest.raises(
        BookingError, match=r"answered 400 to \S+add: Invalid Checksum\.$"
    ):
        _hold(api, time(11))


def test_hold_times_words_limit_issues_like_libcal_does():
    # As the live site answered a selection of 300 minutes in one day.
    issue = {
        "type": "duration",
        "frequency": "d",
        "group": "WongAvery Study Rooms",
        "allowed": 240,
        "used": 300,
    }
    api = _FakeApi({**_pending("11:00"), "limitIssues": [issue]})

    with pytest.raises(BookingError) as limited:
        _hold(api, time(11))
    assert str(limited.value) == (
        "LibCal booking limit reached: WongAvery Study Rooms: you can only "
        "reserve 240 minutes per day, and this selection has 300 minutes."
    )


def test_hold_times_reports_limit_when_no_booking_is_made():
    api = _FakeApi({"bookings": [], "limitIssues": [{"type": "daily"}]})

    with pytest.raises(BookingError, match="booking limit reached"):
        _hold(api, time(11))


def test_hold_times_reports_refused_time():
    api = _FakeApi({"bookings": [], "limitIssues": None})

    with pytest.raises(BookingError, match="did not accept the selected time"):
        _hold(api, time(11))


def test_hold_times_reports_unreadable_answer():
    api = _FakeApi(_FakeResponse("<html>Maintenance</html>"))

    with pytest.raises(BookingError, match="unreadable answer"):
        _hold(api, time(11))


# Saved from the live site: the answer to a submitted booking form, with the
# patron's name and email replaced.
CHECKOUT_SUCCESS = (FIXTURES / "libcal_checkout_success.html").read_text()
BOOKED = "Geisel 2070: 2nd Floor East (2026-12-09 13:00-14:00)"


def test_confirmation_reports_libcals_title_and_status_message():
    result = libcal._confirmation(200, json.dumps(CHECKOUT_SUCCESS), BOOKED)

    assert result == (
        f"Booking Confirmed: {BOOKED}. Your booking has been submitted. "
        "You will receive an email confirmation at student@ucsd.edu. "
        "Please check your spam folder if email not received. "
        "Email will also include a link to cancel reservation."
    )


def test_confirmation_without_status_message_is_unconfirmed():
    body = json.dumps("<h1>Booking Details</h1>")

    with pytest.raises(BookingError, match="did not confirm the booking"):
        libcal._confirmation(200, body, BOOKED)


def test_confirmation_reports_libcals_reason_for_refusing():
    # As the live site answered a booking past the daily limit.
    body = (
        "<p>WongAvery 105: 1st Floor: Sorry, this exceeds the 240 minute per day "
        "limit across all locations.</p>"
    )

    with pytest.raises(BookingError) as refused:
        libcal._confirmation(500, body, BOOKED)
    assert str(refused.value) == (
        "LibCal refused the booking: WongAvery 105: 1st Floor: Sorry, this "
        "exceeds the 240 minute per day limit across all locations."
    )


def test_confirmation_reports_refusal_without_a_reason():
    with pytest.raises(BookingError, match="status 502, no reason given"):
        libcal._confirmation(502, "", BOOKED)


def _book(start, end, room):
    grids = {11273: EMPTY_GRID, 11274: GRID}
    return asyncio.run(
        libcal.book_room("2026-11-30", start, end, room, transport=_transport(grids))
    )


# These fail before a browser is opened.


def test_book_room_rejects_times_off_the_half_hour():
    with pytest.raises(BookingError, match="30-minute steps"):
        _book("14:10", "15:00", "WongAvery 106: 1st Floor")


def test_book_room_rejects_unknown_room():
    with pytest.raises(BookingError, match="is not a library study room"):
        _book("14:00", "15:00", "WongAvery 999")


def test_book_room_rejects_taken_time():
    with pytest.raises(BookingError, match="is not available for the selected time"):
        _book("14:00", "15:00", "WongAvery 230: 2nd Floor")


class _FakeBrowser:
    async def close(self):
        pass


class _FakeContext:
    request = None
    browser = _FakeBrowser()

    async def new_page(self):
        return _FakePage()


class _FakePage:
    async def goto(self, url):
        pass


class _FakePlaywright:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


def _book_in_fake_browser(monkeypatch, status, body):
    """Run book_room with the browser steps replaced; LibCal answers the form."""

    async def context(playwright):
        return _FakeContext()

    async def hold(api, space, slot, day, end):
        return "https://ucsd.libcal.com/spaces/auth"

    async def nothing(*args):
        pass

    async def submit(page):
        return status, body

    monkeypatch.setattr(libcal, "async_playwright", _FakePlaywright)
    monkeypatch.setattr(libcal, "get_authenticated_context", context)
    monkeypatch.setattr(libcal, "_hold_times", hold)
    monkeypatch.setattr(libcal, "complete_sso", nothing)
    monkeypatch.setattr(libcal, "_open_form", nothing)
    monkeypatch.setattr(libcal, "_release", nothing)
    monkeypatch.setattr(libcal, "_submit", submit)
    return _book("14:00", "15:00", "WongAvery 106: 1st Floor")


def test_confirmed_booking_is_written_to_the_record(monkeypatch):
    message = _book_in_fake_browser(monkeypatch, 200, json.dumps(CHECKOUT_SUCCESS))

    assert message.startswith("Booking Confirmed: WongAvery 106: 1st Floor")
    assert library_record.load() == [
        Booking("WongAvery 106: 1st Floor", "2026-11-30", "14:00", "15:00")
    ]


def test_refused_booking_is_not_written_to_the_record(monkeypatch):
    with pytest.raises(BookingError, match="LibCal refused the booking"):
        _book_in_fake_browser(monkeypatch, 500, "<p>Over the daily limit.</p>")

    assert library_record.load() == []
