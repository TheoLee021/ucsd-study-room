import asyncio
import threading

from mcp.types import TextContent

import study_room.mcp_server as mcp_server
from study_room.auth import CredentialsRejectedError, LoginError, SessionExpiredError
from study_room.models import (
    REASON_HAS_BOOKING_THAT_DAY,
    CancelResult,
    EventList,
    Reservation,
    Room,
    SearchResult,
)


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


# === my_events / cancel_reservation ===

PC = Reservation(
    "Wed Dec 9, 2026", "1:00 PM - 2:00 PM", "Study Room 2", "Confirmed", "77"
)
LIBRARY = Reservation(
    "2026-12-09", "13:00 - 14:00", "Geisel 518: 5th Floor", "Confirmed", "", "geisel"
)
LINK = "https://ucsd.libcal.com/equipment/cancel?id=cccccccccccc"


def _past(count):
    return [
        Reservation(
            f"2026-10-{day:02}", "13:00 - 14:00", "Geisel 1", "Past", "", "geisel"
        )
        for day in range(count, 0, -1)
    ]


def test_format_events_gives_ids_only_to_rows_that_have_one():
    text = mcp_server._format_events(EventList([PC, LIBRARY], notes=["Stale."]))

    assert text == (
        "2 reservation(s):\n"
        "  - Wed Dec 9, 2026 1:00 PM - 2:00 PM | Study Room 2 | Price Center "
        "| Confirmed (ID: 77)\n"
        "  - 2026-12-09 13:00 - 14:00 | Geisel 518: 5th Floor | Geisel Library "
        "| Confirmed\n"
        "\n"
        "Note: Stale."
    )


def test_format_events_leaves_past_bookings_out_unless_asked():
    listing = EventList([], past=_past(3))

    assert mcp_server._format_events(listing) == "No current reservations."
    assert mcp_server._format_events(listing, include_past=True).splitlines()[2:] == [
        "Past and cancelled library bookings:",
        "  - 2026-10-03 13:00 - 14:00 | Geisel 1 | Geisel Library | Past",
        "  - 2026-10-02 13:00 - 14:00 | Geisel 1 | Geisel Library | Past",
        "  - 2026-10-01 13:00 - 14:00 | Geisel 1 | Geisel Library | Past",
    ]


def test_format_events_caps_past_bookings_and_counts_the_rest():
    lines = mcp_server._format_events(
        EventList([], past=_past(25)), include_past=True
    ).splitlines()

    assert lines[2] == (
        "Past and cancelled library bookings (latest 20; 5 older not shown):"
    )
    assert len(lines) == 23
    assert "2026-10-25" in lines[3] and "2026-10-06" in lines[-1]


def _call(monkeypatch, name, arguments, result):
    seen = {}

    async def fake(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return result

    monkeypatch.setattr(mcp_server, name, fake)
    answer = asyncio.run(mcp_server._handle_tool(name, arguments))
    return answer[0].text, seen


def test_my_events_passes_cancel_links_on(monkeypatch):
    text, seen = _call(
        monkeypatch,
        "my_events",
        {"cancel_links": [LINK], "include_past": True},
        EventList([LIBRARY], past=_past(1)),
    )

    assert seen["args"] == ([LINK],)
    assert "Past and cancelled library bookings:" in text


def test_cancel_by_link_needs_no_reason_or_date(monkeypatch):
    text, seen = _call(
        monkeypatch,
        "cancel_reservation",
        {"cancel_link": LINK},
        CancelResult("cancelled", "Cancelled: Geisel 619."),
    )

    assert text == "Cancelled: Geisel 619."
    assert seen["args"] == ("", None, None)
    assert seen["kwargs"] == {"reservation_id": None, "cancel_link": LINK}


def test_cancel_without_link_id_or_date_is_refused(monkeypatch):
    text, seen = _call(monkeypatch, "cancel_reservation", {"reason": "Other"}, None)

    assert text.startswith("Provide cancel_link (library), reservation_id, or date")
    assert seen == {}


def test_cancel_that_needs_a_choice_lists_the_bookings(monkeypatch):
    choices = [
        Reservation(
            "2026-12-09", "15:00 - 16:30", "Geisel 619", "Confirmed", "3", "geisel"
        ),
        Reservation(
            "2026-12-09", "17:30 - 18:30", "Geisel 620", "Confirmed", "4", "geisel"
        ),
    ]
    text, _ = _call(
        monkeypatch,
        "cancel_reservation",
        {"cancel_link": LINK},
        CancelResult("needs_selection", "This cancel link covers 2 bookings.", choices),
    )

    assert text.splitlines() == [
        "This cancel link covers 2 bookings.",
        "  - 2026-12-09 15:00 - 16:30 | Geisel 619 | Geisel Library | Confirmed (ID: 3)",
        "  - 2026-12-09 17:30 - 18:30 | Geisel 620 | Geisel Library | Confirmed (ID: 4)",
        "",
        "Ask the user which one (by room and time), then call cancel_reservation "
        "again with that reservation_id and the same cancel_link.",
    ]


def test_cancel_that_needs_a_link_says_where_to_find_it(monkeypatch):
    text, _ = _call(
        monkeypatch,
        "cancel_reservation",
        {"date": "2026-12-09", "reason": "Other"},
        CancelResult("needs_link", "Find the link in the email.", [LIBRARY]),
    )

    assert text.splitlines() == [
        "Find the link in the email.",
        "  - 2026-12-09 13:00 - 14:00 | Geisel 518: 5th Floor | Geisel Library "
        "| Confirmed",
    ]


def test_tool_schemas_no_longer_require_a_reason():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    cancel = tools["cancel_reservation"].inputSchema

    assert cancel["required"] == []
    assert "cancel_link" in cancel["properties"]
    assert set(tools["my_events"].inputSchema["properties"]) == {
        "cancel_links",
        "include_past",
    }


# --- login ---

LOGIN_COMMAND = "uvx --from ucsd-study-room study-room login"


def _login(monkeypatch, outcome, arguments=None):
    """Answer of the login tool when checking the session gives `outcome`."""
    monkeypatch.setenv("STUDY_ROOM_NO_UPDATE_CHECK", "1")

    async def fake_ensure_logged_in():
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(mcp_server, "ensure_logged_in", fake_ensure_logged_in)
    answer = asyncio.run(mcp_server.call_tool("login", arguments or {}))
    return [part.text for part in answer]


def test_login_tool_takes_no_arguments():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    login = tools["login"]

    assert login.inputSchema == {"type": "object", "properties": {}}
    assert "never ask the user for their password" in login.description


def test_login_with_a_live_session_does_not_log_in_again(monkeypatch):
    assert _login(monkeypatch, False) == ["Already logged in."]


def test_login_renews_an_expired_session_from_saved_credentials(monkeypatch):
    assert _login(monkeypatch, True) == ["Login successful. Session saved."]


def test_login_without_saved_credentials_sends_the_user_to_a_terminal(monkeypatch):
    [text] = _login(monkeypatch, SessionExpiredError("Session expired."))

    assert LOGIN_COMMAND in text
    assert "Never ask the user for their password" in text
    assert "login tool" not in text


def test_login_ignores_a_password_passed_by_an_old_skill(monkeypatch):
    secret = "DUMMY-SECRET-7f3a"

    texts = _login(monkeypatch, False, {"username": "user", "password": secret})

    assert texts[0] == "Already logged in."
    assert "takes no arguments" in texts[1]
    assert secret not in "".join(texts)


def test_rejected_saved_credentials_send_the_user_to_a_terminal(monkeypatch):
    error = CredentialsRejectedError("SSO login failed: incorrect password.")

    [text] = _login(monkeypatch, error)

    assert text.startswith("Login failed: SSO login failed: incorrect password.")
    assert LOGIN_COMMAND in text


def test_other_login_failures_do_not_ask_for_credentials_again(monkeypatch):
    [text] = _login(monkeypatch, LoginError("Timed out waiting for Duo approval."))

    assert text == "Login failed: Timed out waiting for Duo approval."
