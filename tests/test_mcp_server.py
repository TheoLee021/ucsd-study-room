import asyncio
import threading

from mcp.types import TextContent

import study_room.mcp_server as mcp_server
from study_room.models import REASON_HAS_BOOKING_THAT_DAY, Room, SearchResult


async def _fake_handle_tool(name, arguments):
    return [TextContent(type="text", text="ok")]


def test_call_tool_respects_no_update_check(monkeypatch):
    monkeypatch.setenv("STUDY_ROOM_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(mcp_server, "_handle_tool", _fake_handle_tool)

    def fail():
        raise AssertionError("update check should be skipped")

    monkeypatch.setattr(mcp_server, "get_update_notice", fail)
    results = asyncio.run(mcp_server.call_tool("my_events", {}))
    assert [r.text for r in results] == ["ok"]


def test_call_tool_runs_update_check_off_event_loop(monkeypatch):
    monkeypatch.delenv("STUDY_ROOM_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(mcp_server, "_handle_tool", _fake_handle_tool)
    main_thread = threading.get_ident()
    seen = {}

    def notice():
        seen["thread"] = threading.get_ident()
        return "New version available"

    monkeypatch.setattr(mcp_server, "get_update_notice", notice)
    results = asyncio.run(mcp_server.call_tool("my_events", {}))
    assert seen["thread"] != main_thread
    assert results[-1].text == "⚠ New version available"


def _library_room(name, category, capacity):
    return Room(
        name=name,
        available=True,
        location="geisel",
        category=category,
        capacity=capacity,
    )


def test_format_search_groups_rooms_by_category_with_capacity():
    result = SearchResult(
        rooms=[
            Room(name="Price Center Study Room 2", available=True, capacity=4),
            _library_room("Geisel 2072: 2nd Floor East", "Geisel Floors 1 & 2", 8),
            _library_room("Geisel 2096A: 2nd Floor East", "Geisel Floors 1 & 2", 6),
        ],
        notes=["Price Center rooms were not searched: boom"],
    )

    assert mcp_server._format_search(result) == (
        "3 room(s) available:\n"
        "\n"
        "Price Center\n"
        "  - Price Center Study Room 2 (max 4)\n"
        "\n"
        "Geisel Floors 1 & 2\n"
        "  - Geisel 2072: 2nd Floor East (max 8)\n"
        "  - Geisel 2096A: 2nd Floor East (max 6)\n"
        "\n"
        "Note: Price Center rooms were not searched: boom\n"
        "\n"
        "Use the book_room tool to reserve a room."
    )


def test_format_search_without_rooms_shows_message_and_notes():
    result = SearchResult(rooms=[], notes=["a note"])

    assert mcp_server._format_search(result) == (
        "No rooms available for the selected time.\n\nNote: a note"
    )


def test_format_search_mentions_blocked_rooms_alongside_bookable_ones():
    blocked = Room(
        name="Price Center Study Room 1",
        available=True,
        bookable=False,
        unavailable_reason=REASON_HAS_BOOKING_THAT_DAY,
    )
    result = SearchResult(
        rooms=[blocked, _library_room("Geisel 518: 5th Floor", "Geisel Tower", 4)],
        my_bookings=["Price Center Study Room 3, 10:00 AM-11:00 AM"],
    )

    text = mcp_server._format_search(result)

    assert text.startswith("1 room(s) available:")
    assert "Note: Free but not bookable: Price Center Study Room 1" in text
