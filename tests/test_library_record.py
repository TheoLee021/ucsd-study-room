from datetime import datetime

from study_room import library_record
from study_room.library_record import BOOKED, CANCELLED, Booking

ROOM = "Geisel 518: 5th Floor"


def test_absent_file_is_an_empty_record():
    assert library_record.load() == []


def test_unreadable_file_is_an_empty_record(record_path):
    record_path.write_text("{not json")

    assert library_record.load() == []


def test_recorded_booking_is_read_back_from_a_private_file(record_path):
    booking = Booking(ROOM, "2026-12-09", "13:00", "14:00")
    library_record.record(booking)

    assert library_record.load() == [booking]
    assert record_path.stat().st_mode & 0o777 == 0o600


def test_recording_the_same_room_and_start_replaces_the_entry():
    library_record.record(Booking(ROOM, "2026-12-09", "13:00", "14:00", CANCELLED))
    library_record.record(Booking(ROOM, "2026-12-09", "13:00", "14:30"))
    library_record.record(Booking(ROOM, "2026-12-09", "15:00", "16:00"))

    assert [(b.start, b.end, b.status) for b in library_record.load()] == [
        ("13:00", "14:30", BOOKED),
        ("15:00", "16:00", BOOKED),
    ]


def test_mark_cancelled_keeps_the_entry():
    booking = Booking(ROOM, "2026-12-09", "13:00", "14:00")
    library_record.record(booking)

    library_record.mark_cancelled(booking.key)
    library_record.mark_cancelled(("Geisel 999", "2026-12-09", "13:00"))

    assert [b.status for b in library_record.load()] == [CANCELLED]


def test_end_at_or_before_start_is_on_the_next_day():
    assert Booking(ROOM, "2026-12-09", "23:30", "00:00").ends_at == datetime(
        2026, 12, 10
    )
    assert Booking(ROOM, "2026-12-09", "13:00", "14:00").ends_at == datetime(
        2026, 12, 9, 14
    )
