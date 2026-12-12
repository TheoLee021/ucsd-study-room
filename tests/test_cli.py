import pytest
from rich.console import Console
from typer.testing import CliRunner

from study_room import cli
from study_room.models import (
    BookingError,
    CancelResult,
    EventList,
    Reservation,
    Room,
    SearchResult,
)

ROOMS = [
    Room(name="Geisel 518: 5th Floor", available=True, location="geisel", capacity=4),
    Room(name="Geisel 519: 5th Floor", available=True, location="geisel", capacity=4),
]
ARGS = ["search", "--date", "2026-12-09", "--start", "13:00", "--end", "14:00"]


@pytest.fixture
def booked(monkeypatch):
    """Runs `search --book` against fake backends; lists what got booked."""
    monkeypatch.setenv("STUDY_ROOM_NO_UPDATE_CHECK", "1")
    calls = []

    async def fake_search(date, start, end, location=None, people=None):
        return SearchResult(rooms=ROOMS if location != "wongavery" else [])

    async def fake_book(date, start, end, room_name):
        calls.append((date, start, end, room_name))
        if room_name == ROOMS[1].name:
            raise BookingError("LibCal refused the booking: over the daily limit.")
        return f"Booking Confirmed: {room_name}"

    monkeypatch.setattr(cli, "search_rooms", fake_search)
    monkeypatch.setattr(cli, "book_room", fake_book)
    return calls


def _run(*extra, answer="n"):
    return CliRunner().invoke(cli.app, [*ARGS, *extra], input=f"{answer}\n")


def test_search_book_books_the_chosen_library_room(booked):
    result = _run("--location", "geisel", "--book", answer="1")

    assert result.exit_code == 0
    assert booked == [("2026-12-09", "13:00", "14:00", "Geisel 518: 5th Floor")]
    assert "Booking Confirmed: Geisel 518: 5th Floor" in result.output


def test_search_book_without_location_offers_every_location(booked):
    result = _run("--book", answer="1")

    assert result.exit_code == 0
    assert [call[3] for call in booked] == ["Geisel 518: 5th Floor"]


def test_search_book_declined_books_nothing(booked):
    result = _run("--location", "geisel", "--book", answer="n")

    assert result.exit_code == 0
    assert booked == []
    assert "Booking cancelled." in result.output


@pytest.mark.parametrize("answer", ["0", "3", "x"])
def test_search_book_rejects_a_choice_outside_the_list(booked, answer):
    result = _run("--location", "geisel", "--book", answer=answer)

    assert booked == []
    assert "Invalid selection." in result.output


def test_search_book_reports_a_refused_booking(booked):
    result = _run("--location", "geisel", "--book", answer="2")

    assert result.exit_code == 1
    assert "LibCal refused the booking" in result.output


def test_search_book_with_no_rooms_asks_nothing(booked):
    result = _run("--location", "wongavery", "--book")

    assert result.exit_code == 1
    assert booked == []
    assert "Book a room?" not in result.output


def test_search_without_book_only_lists_rooms(booked):
    result = _run("--location", "geisel")

    assert result.exit_code == 0
    assert booked == []
    assert "Geisel 518: 5th Floor" in result.output
    assert "Book a room?" not in result.output


# === events / cancel ===

PC = Reservation(
    "Wed Dec 9, 2026", "1:00 PM - 2:00 PM", "Study Room 2", "Confirmed", "77"
)
GEISEL_619 = Reservation(
    "2026-12-09", "15:00 - 16:30", "Geisel 619: 6th Floor", "Confirmed", "3", "geisel"
)
GEISEL_620 = Reservation(
    "2026-12-09", "17:30 - 18:30", "Geisel 620: 6th Floor", "Confirmed", "4", "geisel"
)
RECORDED = Reservation(
    "2026-12-09", "15:00 - 16:30", "Geisel 619: 6th Floor", "Confirmed", "", "geisel"
)
PAST = Reservation(
    "2026-11-01", "09:00 - 10:00", "WongAvery 131: 1st Floor", "Past", "", "wongavery"
)
LINK = "https://ucsd.libcal.com/equipment/cancel?id=cccccccccccc"


@pytest.fixture
def site(monkeypatch):
    """Fake backends for `events` and `cancel`; `site.cancelled` logs cancel calls."""
    monkeypatch.setenv("STUDY_ROOM_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(cli, "console", Console(width=200))

    class Site:
        listing = EventList([PC, RECORDED], past=[PAST], notes=["Stale."])
        on_link = [GEISEL_619]
        on_date = []

    site = Site()
    site.cancelled = []

    async def fake_events():
        return site.listing

    async def fake_link_bookings(link):
        if "libcal.com" not in link:
            raise BookingError("Not a library cancel link.")
        return site.on_link

    async def fake_cancel(*args, **kwargs):
        site.cancelled.append((args, kwargs))
        if kwargs.get("cancel_link") and not site.on_link:
            return CancelResult("error", "Nothing to cancel: already cancelled.")
        return CancelResult("cancelled", "Cancelled: it.")

    monkeypatch.setattr(cli, "my_events", fake_events)
    monkeypatch.setattr(cli, "cancel_link_bookings", fake_link_bookings)
    monkeypatch.setattr(cli, "library_bookings_on", lambda date: site.on_date)
    monkeypatch.setattr(cli, "cancel_reservation", fake_cancel)
    return site


def _cli(*args, answers=()):
    return CliRunner().invoke(cli.app, args, input="".join(f"{a}\n" for a in answers))


def test_events_lists_both_locations_with_notes(site):
    result = _cli("events")

    assert result.exit_code == 0
    assert "Study Room 2" in result.output and "Price Center" in result.output
    assert "Geisel 619: 6th Floor" in result.output
    assert "Geisel Library" in result.output
    assert "Note: Stale." in result.output
    assert "WongAvery 131" not in result.output


def test_events_past_adds_the_library_history(site):
    result = _cli("events", "--past")

    assert "Past Library Bookings" in result.output
    assert "WongAvery 131: 1st Floor" in result.output


def test_events_without_reservations_says_so(site):
    site.listing = EventList([])

    result = _cli("events")

    assert result.exit_code == 0
    assert "No current reservations." in result.output


def test_cancel_link_asks_before_cancelling(site):
    result = _cli("cancel", "--link", LINK, answers=["y"])

    assert result.exit_code == 0
    assert "Cancel Geisel 619: 6th Floor (2026-12-09 15:00 - 16:30)?" in result.output
    assert site.cancelled == [((), {"cancel_link": LINK, "reservation_id": None})]
    assert "Cancelled: it." in result.output


def test_cancel_link_declined_cancels_nothing(site):
    result = _cli("cancel", "--link", LINK, answers=["n"])

    assert result.exit_code == 0
    assert site.cancelled == []
    assert "Nothing was cancelled." in result.output


def test_cancel_link_with_two_bookings_cancels_the_chosen_one(site):
    site.on_link = [GEISEL_619, GEISEL_620]

    result = _cli("cancel", "--link", LINK, answers=["2"])

    assert result.exit_code == 0
    assert "Geisel 619: 6th Floor" in result.output
    assert site.cancelled == [((), {"cancel_link": LINK, "reservation_id": "4"})]


@pytest.mark.parametrize(("answer", "code"), [("n", 0), ("3", 1), ("x", 1)])
def test_cancel_link_with_two_bookings_and_no_valid_choice(site, answer, code):
    site.on_link = [GEISEL_619, GEISEL_620]

    result = _cli("cancel", "--link", LINK, answers=[answer])

    assert result.exit_code == code
    assert site.cancelled == []


def test_cancel_link_with_nothing_left_reports_it(site):
    site.on_link = []

    result = _cli("cancel", "--link", LINK)

    assert result.exit_code == 1
    assert "Nothing to cancel" in result.output


def test_cancel_rejects_text_that_is_not_a_cancel_link(site):
    result = _cli("cancel", "--link", "https://example.com")

    assert result.exit_code == 1
    assert "Not a library cancel link." in result.output
    assert site.cancelled == []


def test_cancel_picking_a_library_booking_asks_for_its_link(site):
    result = _cli("cancel", answers=["2", LINK, "y"])

    assert result.exit_code == 0
    assert "Paste the cancel link" in result.output
    assert "Cancel Reason" not in result.output
    assert site.cancelled == [((), {"cancel_link": LINK, "reservation_id": None})]


def test_cancel_picking_a_price_center_reservation_asks_for_a_reason(site):
    result = _cli("cancel", answers=["1", "2"])

    assert result.exit_code == 0
    assert site.cancelled == [
        (("Wed Dec 9, 2026", "Study Room 2", "Changed Date"), {"reservation_id": "77"})
    ]


def test_cancel_by_date_with_a_recorded_library_booking_asks_for_its_link(site):
    site.on_date = [RECORDED]

    result = _cli("cancel", "--date", "2026-12-09", answers=[LINK, "y"])

    assert result.exit_code == 0
    assert "Cancel Reason" not in result.output
    assert site.cancelled == [((), {"cancel_link": LINK, "reservation_id": None})]


def test_cancel_by_date_without_library_bookings_goes_to_price_center(site):
    result = _cli("cancel", "--date", "2026-12-09", "--reason", "Other")

    assert result.exit_code == 0
    assert site.cancelled == [(("2026-12-09", None, "Other"), {"reservation_id": None})]


# --- login ---


@pytest.fixture
def logins(monkeypatch):
    """Runs `login` against a fake SSO; lists the credentials it was given."""
    monkeypatch.setenv("STUDY_ROOM_NO_UPDATE_CHECK", "1")
    calls = []

    async def fake_login(username, password, headless=None):
        calls.append((username, password))

    monkeypatch.setattr(cli, "auth_login", fake_login)
    return calls


def test_login_asks_for_the_password_at_a_terminal(logins, monkeypatch):
    monkeypatch.setattr(cli, "_at_terminal", lambda: True)

    result = _cli("login", answers=["user", "DUMMY-SECRET-7f3a"])

    assert result.exit_code == 0
    assert logins == [("user", "DUMMY-SECRET-7f3a")]
    assert "DUMMY-SECRET-7f3a" not in result.output


def test_login_has_no_password_option(logins, monkeypatch):
    monkeypatch.setattr(cli, "_at_terminal", lambda: True)

    result = _cli("login", "--username", "user", "--password", "DUMMY-SECRET-7f3a")

    assert result.exit_code == 2
    assert logins == []


def test_login_refuses_a_password_that_is_not_typed_at_a_terminal(logins):
    result = _cli("login", "--username", "user", answers=["DUMMY-SECRET-7f3a"])

    assert result.exit_code == 1
    assert "reads your password from the keyboard" in result.output
    assert "try a different terminal app" in result.output
    assert logins == []
