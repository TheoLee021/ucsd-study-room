import pytest
from typer.testing import CliRunner

from study_room import cli
from study_room.models import BookingError, Room, SearchResult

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
