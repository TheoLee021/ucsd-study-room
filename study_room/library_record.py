"""The library bookings this computer knows about.

LibCal has no page that lists a patron's bookings, so every booking this tool
confirms is written here. Entries are never deleted: a cancelled booking is
marked, and a past one simply stays, so the file doubles as a history.
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from study_room.auth import SESSION_DIR

RECORD_PATH = SESSION_DIR / "library_bookings.json"

BOOKED = "booked"
CANCELLED = "cancelled"


@dataclass
class Booking:
    room: str
    date: str  # YYYY-MM-DD
    start: str  # HH:MM (24h)
    end: str  # HH:MM (24h)
    status: str = BOOKED

    @property
    def key(self) -> tuple[str, str, str]:
        """A room has one booking per start time."""
        return self.room, self.date, self.start

    @property
    def ends_at(self) -> datetime:
        end = datetime.fromisoformat(f"{self.date} {self.end}")
        # An end at or before the start is on the next day (e.g. 23:30-00:00).
        return end + timedelta(days=1) if self.end <= self.start else end


def load() -> list[Booking]:
    """Every recorded booking; an absent or unreadable file counts as empty."""
    try:
        entries = json.loads(RECORD_PATH.read_text())
        return [Booking(**entry) for entry in entries]
    except (OSError, ValueError, TypeError):
        return []


def save(bookings: list[Booking]) -> None:
    RECORD_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the file and moved over it, so a crash cannot truncate it.
    draft = RECORD_PATH.with_suffix(".tmp")
    draft.write_text(json.dumps([asdict(b) for b in bookings], indent=1))
    draft.chmod(0o600)
    draft.replace(RECORD_PATH)


def put(bookings: list[Booking], booking: Booking) -> None:
    """Add `booking`, or overwrite the entry for the same room and start."""
    for i, known in enumerate(bookings):
        if known.key == booking.key:
            bookings[i] = booking
            return
    bookings.append(booking)


def record(booking: Booking) -> None:
    """Write one booking's current state to the file."""
    bookings = load()
    put(bookings, booking)
    save(bookings)


def mark_cancelled(key: tuple[str, str, str]) -> None:
    """Mark the booking with `key` cancelled, if it is on record."""
    bookings = load()
    for known in bookings:
        if known.key == key and known.status != CANCELLED:
            known.status = CANCELLED
            save(bookings)
            return
