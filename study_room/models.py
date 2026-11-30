"""Data shared by the EMS (Price Center) and LibCal (library) backends."""

from dataclasses import dataclass, field

# EMS `UnavailableReason` codes (undocumented; observed on the live site).
REASON_NONE = 0
REASON_CONFLICT = 1  # another booking overlaps the requested time
REASON_HAS_BOOKING_THAT_DAY = 11  # you already have a reservation that day

# `location` values accepted by search, mapped to their display names.
LOCATIONS = {
    "price_center": "Price Center",
    "geisel": "Geisel Library",
    "wongavery": "WongAvery Library",
}


@dataclass
class Room:
    name: str
    available: bool
    bookable: bool = True
    unavailable_reason: int = REASON_NONE
    location: str = "price_center"  # key of LOCATIONS
    category: str = "Price Center"  # heading the room is listed under
    capacity: int | None = None  # max people; None when unknown


@dataclass
class SearchResult:
    rooms: list[Room]  # rooms free at the requested time
    my_bookings: list[str] = field(default_factory=list)  # yours on that date
    detailed: bool = True  # False: availability data unread, only bookable rooms known
    notes: list[str] = field(default_factory=list)  # caveats to show with the results

    @property
    def bookable_rooms(self) -> list[Room]:
        return [r for r in self.rooms if r.bookable]

    @property
    def blocked_rooms(self) -> list[Room]:
        return [r for r in self.rooms if not r.bookable]

    def blocked_reason(self, room: Room) -> str:
        code = room.unavailable_reason
        if code == REASON_HAS_BOOKING_THAT_DAY and self.my_bookings:
            return (
                "you already have a reservation that day ("
                + "; ".join(self.my_bookings)
                + ")"
            )
        if code == REASON_CONFLICT:
            return "it overlaps another booking"
        return f"EMS reason code {code}"

    def blocked_message(self) -> str | None:
        """Explain rooms that are free but cannot be booked, if any."""
        blocked = self.blocked_rooms
        if not blocked:
            return None
        names = ", ".join(r.name for r in blocked)
        reasons = "; ".join(dict.fromkeys(self.blocked_reason(r) for r in blocked))
        return f"Free but not bookable: {names} - {reasons}."

    def no_bookable_message(self) -> str:
        return self.blocked_message() or "No rooms available for the selected time."


@dataclass
class Reservation:
    date: str
    time: str
    room: str
    status: str
    reservation_id: str  # empty for library bookings: LibCal gives none
    location: str = "price_center"  # key of LOCATIONS; "library" for other spaces


@dataclass
class EventList:
    reservations: list[Reservation]  # still to come
    past: list[Reservation] = field(default_factory=list)  # library only, newest first
    notes: list[str] = field(default_factory=list)  # caveats to show with the list


@dataclass
class CancelResult:
    # "cancelled", "needs_selection", "needs_link" (a library booking was asked
    # for without its cancel link), "error"
    status: str
    message: str
    reservations: list[Reservation] | None = None


class DateUnavailableError(Exception):
    pass


class BookingError(Exception):
    pass
