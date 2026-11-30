import pytest

from study_room import library_record


@pytest.fixture(autouse=True)
def record_path(tmp_path, monkeypatch):
    """Keep every test away from the real record of library bookings."""
    path = tmp_path / "library_bookings.json"
    monkeypatch.setattr(library_record, "RECORD_PATH", path)
    return path
