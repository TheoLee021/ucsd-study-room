"""Public booking API: routes each request to the EMS or LibCal backend."""

import asyncio

from study_room import ems, libcal
from study_room.auth import SessionExpiredError
from study_room.ems import CANCEL_REASONS, cancel_reservation, my_events
from study_room.models import (
    LOCATIONS,
    BookingError,
    CancelResult,
    DateUnavailableError,
    Reservation,
    Room,
    SearchResult,
)

__all__ = [
    "CANCEL_REASONS",
    "LOCATIONS",
    "BookingError",
    "CancelResult",
    "DateUnavailableError",
    "Reservation",
    "Room",
    "SearchResult",
    "SessionExpiredError",
    "book_room",
    "cancel_reservation",
    "my_events",
    "search_and_book",
    "search_rooms",
]


def _fits(room: Room, people: int | None) -> bool:
    """Rooms of unknown capacity are kept rather than hidden."""
    return people is None or room.capacity is None or room.capacity >= people


def _not_searched(label: str, error: Exception) -> str:
    if isinstance(error, SessionExpiredError):
        return f"{label} rooms were not searched: login required (session expired)."
    # First line only: Playwright appends a call log that can echo filled values.
    detail = str(error).splitlines()[0] if str(error) else type(error).__name__
    return f"{label} rooms were not searched: {detail}"


async def search_rooms(
    date: str,
    start_time: str,
    end_time: str,
    location: str | None = None,
    people: int | None = None,
) -> SearchResult:
    """Search for free rooms at one location, or at all of them when omitted.

    Args: date as YYYY-MM-DD, times as HH:MM (24h), location as a key of
    LOCATIONS, people as the group size the room must hold.

    When several backends are searched and one fails, the others' rooms are
    still returned and the failure is reported in `notes`.
    """
    if location is not None and location not in LOCATIONS:
        raise BookingError(
            f"Unknown location '{location}'. Choose one of: {', '.join(LOCATIONS)}."
        )
    if people is not None and people < 1:
        raise BookingError("people must be at least 1.")

    searches = {}
    if location in (None, "price_center"):
        searches["Price Center"] = ems.search_rooms(date, start_time, end_time)
    libraries = [loc for loc in libcal.LOCATION_IDS if location in (None, loc)]
    if libraries:
        searches["Library"] = libcal.search(date, start_time, end_time, libraries)

    outcomes = await asyncio.gather(*searches.values(), return_exceptions=True)
    failures = [o for o in outcomes if isinstance(o, BaseException)]
    for failure in failures:
        if not isinstance(failure, Exception):
            raise failure
    if len(failures) == len(outcomes):
        if len(failures) == 1:
            raise failures[0]
        raise BookingError(
            " ".join(
                _not_searched(*pair) for pair in zip(searches, failures, strict=True)
            )
        )

    merged = SearchResult(rooms=[])
    for label, outcome in zip(searches, outcomes, strict=True):
        if isinstance(outcome, Exception):
            merged.notes.append(_not_searched(label, outcome))
            continue
        merged.rooms += [room for room in outcome.rooms if _fits(room, people)]
        merged.my_bookings += outcome.my_bookings
        merged.notes += outcome.notes
        merged.detailed = merged.detailed and outcome.detailed
    return merged


async def book_room(date: str, start_time: str, end_time: str, room_name: str) -> str:
    """Book one room by name."""
    if libcal.is_library_room(room_name):
        return await libcal.book_room(date, start_time, end_time, room_name)
    return await ems.book_room(date, start_time, end_time, room_name)


async def search_and_book(
    date: str,
    start_time: str,
    end_time: str,
    room_selector=None,
    people: int | None = None,
) -> str:
    """Search Price Center, let the user pick a room, and book it.

    Args:
        room_selector: async callable(rooms) -> Room or None. If None, the
            first room is booked.
        people: group size the room must hold.
    """

    async def pick(rooms: list[Room]) -> Room | None:
        fitting = [room for room in rooms if _fits(room, people)]
        if not fitting:
            raise BookingError(f"No Price Center rooms hold {people} people.")
        return await room_selector(fitting) if room_selector else fitting[0]

    return await ems.search_and_book(date, start_time, end_time, room_selector=pick)
