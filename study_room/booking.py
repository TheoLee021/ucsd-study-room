"""Public booking API: routes each request to the EMS or LibCal backend."""

import asyncio

from study_room import ems, libcal
from study_room.auth import SessionExpiredError
from study_room.ems import CANCEL_REASONS
from study_room.models import (
    LOCATIONS,
    BookingError,
    CancelResult,
    DateUnavailableError,
    EventList,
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
    "EventList",
    "Reservation",
    "Room",
    "SearchResult",
    "SessionExpiredError",
    "book_room",
    "cancel_link_bookings",
    "cancel_reservation",
    "library_bookings_on",
    "my_events",
    "search_and_book",
    "search_rooms",
]


def _fits(room: Room, people: int | None) -> bool:
    """Rooms of unknown capacity are kept rather than hidden."""
    return people is None or room.capacity is None or room.capacity >= people


def _skipped(what: str, error: Exception) -> str:
    """`what` names the part left out, e.g. "Library rooms were not searched"."""
    if isinstance(error, SessionExpiredError):
        return f"{what}: login required (session expired)."
    # First line only: Playwright appends a call log that can echo filled values.
    detail = str(error).splitlines()[0] if str(error) else type(error).__name__
    return f"{what}: {detail}"


def _not_searched(label: str, error: Exception) -> str:
    return _skipped(f"{label} rooms were not searched", error)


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


async def my_events(cancel_links: list[str] | None = None) -> EventList:
    """List reservations at Price Center and the libraries.

    Library bookings come from this computer's record (see `libcal.my_bookings`);
    `cancel_links` are links from the library's confirmation emails, read to
    settle those bookings exactly.

    A Price Center failure is reported in `notes` when there are library
    bookings to show, and raised otherwise.
    """
    price_center, library = await asyncio.gather(
        ems.my_events(), libcal.my_bookings(cancel_links), return_exceptions=True
    )
    if isinstance(library, BaseException):
        raise library
    coming, past, notes = library
    if isinstance(price_center, BaseException):
        if not coming or not isinstance(price_center, Exception):
            raise price_center
        notes.insert(
            0, _skipped("Price Center reservations were not listed", price_center)
        )
        price_center = []
    return EventList(reservations=price_center + coming, past=past, notes=notes)


def library_bookings_on(date: str, room_name: str | None = None) -> list[Reservation]:
    """Recorded library bookings still to come on a date (YYYY-MM-DD)."""
    return libcal.recorded_bookings(date, room_name)


async def cancel_link_bookings(cancel_link: str) -> list[Reservation]:
    """The bookings a library cancel link can still cancel; reading changes nothing."""
    return await libcal.live_bookings(cancel_link)


async def cancel_reservation(
    date: str = "",
    room_name: str | None = None,
    reason: str | None = None,
    reservation_id: str | None = None,
    cancel_link: str | None = None,
) -> CancelResult:
    """Cancel exactly one reservation.

    A library booking is cancelled with `cancel_link`, the link in its
    confirmation email; `reservation_id` or `room_name` picks one when the link
    covers several. A Price Center reservation needs `reason` (one of
    CANCEL_REASONS) plus `reservation_id` or `date`.

    Asking for a library booking without its link cancels nothing and returns
    "needs_link".
    """
    if cancel_link:
        return await libcal.cancel_by_link(
            cancel_link, booking_id=reservation_id, room_name=room_name
        )
    if not reservation_id:
        recorded = library_bookings_on(date, room_name)
        if recorded or (room_name and libcal.is_library_room(room_name)):
            return CancelResult(
                status="needs_link",
                message=(
                    f"{libcal.LINK_HELP} Pass that link as the cancel link. For "
                    "a Price Center reservation on the same date, pass its "
                    "reservation ID."
                ),
                reservations=recorded or None,
            )
    return await ems.cancel_reservation(
        date, room_name, reason or "", reservation_id=reservation_id
    )
