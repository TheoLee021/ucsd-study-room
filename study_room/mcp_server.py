# study_room/mcp_server.py
import asyncio
import os
import re
from itertools import groupby

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from study_room.auth import CredentialsRejectedError, LoginError, ensure_logged_in
from study_room.booking import (
    CANCEL_REASONS,
    LOCATIONS,
    BookingError,
    CancelResult,
    DateUnavailableError,
    EventList,
    Reservation,
    SearchResult,
    SessionExpiredError,
    book_room,
    cancel_reservation,
    my_events,
    search_rooms,
)
from study_room.updater import get_update_notice

server = Server("study-room")

# Past library bookings shown per my_events call, to keep the answer short.
_PAST_SHOWN = 20
_CONFIRMATION_MAIL = "the library's confirmation email (from alerts@mail.libcal.com)"
# The password is only ever typed into the user's own terminal, never sent to a tool.
_TERMINAL_LOGIN = (
    "Ask the user to run `uvx --from ucsd-study-room study-room login` themselves "
    "in a separate terminal window. It asks for their UCSD password privately and "
    "saves it to the system keyring. Never ask the user for their password and "
    "never run this command for them. Retry once they have finished."
)
_LOGIN_ARGUMENTS_IGNORED = (
    "Note: the login tool takes no arguments, so the ones passed were ignored. "
    "Never ask the user for their password."
)


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_rooms",
            description=(
                "Search for available UCSD study rooms by date and time range: "
                "Price Center Study Rooms 1-8, Geisel Library, and WongAvery "
                "Library. Searches every location unless 'location' is given. "
                "Library rooms are bookable in 30-minute steps only."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Date (YYYY-MM-DD)"},
                    "start_time": {
                        "type": "string",
                        "description": "Start time (HH:MM, 24h)",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "End time (HH:MM, 24h)",
                    },
                    "location": {
                        "type": "string",
                        "enum": list(LOCATIONS),
                        "description": "Search only this location (optional)",
                    },
                    "people": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "Group size; only rooms that hold at least this "
                            "many people are listed (optional)"
                        ),
                    },
                },
                "required": ["date", "start_time", "end_time"],
            },
        ),
        Tool(
            name="book_room",
            description=(
                "Book a specific study room at Price Center, Geisel Library, or "
                "WongAvery Library. Use search_rooms first and pass the room name "
                "exactly as it is listed. Library rooms are booked in 30-minute "
                "steps; cancelling one later needs the link in "
                f"{_CONFIRMATION_MAIL}."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Date (YYYY-MM-DD)"},
                    "start_time": {
                        "type": "string",
                        "description": "Start time (HH:MM)",
                    },
                    "end_time": {"type": "string", "description": "End time (HH:MM)"},
                    "room_name": {
                        "type": "string",
                        "description": (
                            "Room name as listed by search_rooms (e.g. Price "
                            "Center Study Room 2, Geisel 518: 5th Floor)"
                        ),
                    },
                },
                "required": ["date", "start_time", "end_time", "room_name"],
            },
        ),
        Tool(
            name="my_events",
            description=(
                "List upcoming reservations at Price Center and the libraries "
                "with date, time, room, location and status. Price Center rows "
                "carry a reservation ID. Library rows have none: they come from "
                "a record this computer keeps of bookings made with this tool, "
                "so bookings made or cancelled on the library website can be "
                "missing or stale. To settle them exactly, find the cancel links "
                f"in {_CONFIRMATION_MAIL} with a mail tool, if you have one, and "
                "pass them as cancel_links: each is only read, nothing is "
                "cancelled, and live bookings the record lacks are added."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "cancel_links": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Cancel links from library confirmation emails, to "
                            "check those bookings exactly (optional)"
                        ),
                    },
                    "include_past": {
                        "type": "boolean",
                        "description": (
                            "Also list past and cancelled library bookings, "
                            f"latest {_PAST_SHOWN} (optional)"
                        ),
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="cancel_reservation",
            description=(
                "Cancel one study room reservation. "
                "Price Center: pass reason plus either reservation_id "
                "(preferred, from my_events) or date, and ask the user to "
                f"choose the reason first. Valid reasons: {', '.join(CANCEL_REASONS)}. "
                "Geisel or WongAvery Library: pass cancel_link, the 'To cancel "
                f"this booking visit' link in {_CONFIRMATION_MAIL}; find it with "
                "a mail tool if you have one, otherwise ask the user to paste "
                "it. No reason is needed. "
                "If several reservations match, nothing is cancelled and they "
                "are listed: ask the user which one by room and time (never ask "
                "them for an ID) and call again with its reservation_id."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "reservation_id": {
                        "type": "string",
                        "description": (
                            "Exact reservation ID, from my_events or from the "
                            "list a previous call returned"
                        ),
                    },
                    "date": {"type": "string", "description": "Date (YYYY-MM-DD)"},
                    "reason": {
                        "type": "string",
                        "enum": CANCEL_REASONS,
                        "description": "Cancel reason (Price Center only)",
                    },
                    "room_name": {
                        "type": "string",
                        "description": "Exact room name to narrow the match (optional)",
                    },
                    "cancel_link": {
                        "type": "string",
                        "description": (
                            "Cancel link from the library's confirmation email "
                            "(library bookings only)"
                        ),
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="login",
            description=(
                "Make sure the UCSD login (SSO + Duo Push) is live. "
                "Takes no arguments: it uses the credentials saved in the system "
                "keyring, so never ask the user for their password. "
                "Returns right away if the session is still live. Otherwise it "
                "logs in headlessly with no visible window, which can take up to "
                "~90 seconds: before calling, tell the user that login is "
                "starting, that it may take a minute, and to approve the Duo Push "
                "on their phone. If no credentials are saved, it returns the "
                "command the user has to run in their own terminal."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    results = await _handle_tool(name, arguments)
    if name == "login" and arguments:
        results.append(TextContent(type="text", text=_LOGIN_ARGUMENTS_IGNORED))

    if os.environ.get("STUDY_ROOM_NO_UPDATE_CHECK"):
        return results
    try:
        # Off the event loop: a cache miss does a blocking PyPI request.
        notice = await asyncio.to_thread(get_update_notice)
        if notice:
            results.append(TextContent(type="text", text=f"⚠ {notice}"))
    except Exception:
        pass

    return results


def _format_search(result: SearchResult) -> str:
    rooms = result.bookable_rooms
    notes = list(result.notes)
    if rooms:
        lines = [f"{len(rooms)} room(s) available:"]
        for category, group in groupby(rooms, key=lambda room: room.category):
            lines.append(f"\n{category}")
            for room in group:
                size = f" (max {room.capacity})" if room.capacity else ""
                lines.append(f"  - {room.name}{size}")
        blocked = result.blocked_message()
        if blocked:
            notes.insert(0, blocked)
    else:
        lines = [result.no_bookable_message()]
    if not result.detailed:
        notes.append(
            "EMS availability data could not be read; "
            "showing bookable Price Center rooms only."
        )
    if notes:
        lines.append("")
        lines += [f"Note: {note}" for note in notes]
    if rooms:
        lines.append("\nUse the book_room tool to reserve a room.")
    return "\n".join(lines)


def _event_line(r: Reservation) -> str:
    place = LOCATIONS.get(r.location, "Library")
    line = f"  - {r.date} {r.time} | {r.room} | {place} | {r.status}"
    return f"{line} (ID: {r.reservation_id})" if r.reservation_id else line


def _format_events(listing: EventList, include_past: bool = False) -> str:
    coming = listing.reservations
    if coming:
        lines = [f"{len(coming)} reservation(s):", *map(_event_line, coming)]
    else:
        lines = ["No current reservations."]
    if include_past and listing.past:
        shown = listing.past[:_PAST_SHOWN]
        older = len(listing.past) - len(shown)
        lines.append(
            "\nPast and cancelled library bookings"
            + (f" (latest {len(shown)}; {older} older not shown):" if older else ":")
        )
        lines += map(_event_line, shown)
    if listing.notes:
        lines.append("")
        lines += [f"Note: {note}" for note in listing.notes]
    return "\n".join(lines)


def _format_cancel(result: CancelResult, cancel_link: str | None = None) -> str:
    lines = [result.message, *map(_event_line, result.reservations or [])]
    if result.status == "needs_selection":
        again = "that reservation_id"
        if cancel_link:
            again += " and the same cancel_link"
        lines.append(
            "\nAsk the user which one (by room and time), then call "
            f"cancel_reservation again with {again}."
        )
    return "\n".join(lines)


async def _handle_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        if name == "search_rooms":
            result = await search_rooms(
                arguments["date"],
                arguments["start_time"],
                arguments["end_time"],
                location=arguments.get("location"),
                people=arguments.get("people"),
            )
            return [TextContent(type="text", text=_format_search(result))]

        elif name == "book_room":
            result = await book_room(
                arguments["date"],
                arguments["start_time"],
                arguments["end_time"],
                arguments["room_name"],
            )
            return [TextContent(type="text", text=result)]

        elif name == "my_events":
            listing = await my_events(arguments.get("cancel_links"))
            text = _format_events(listing, bool(arguments.get("include_past")))
            return [TextContent(type="text", text=text)]

        elif name == "cancel_reservation":
            date = arguments.get("date") or ""
            reservation_id = arguments.get("reservation_id")
            cancel_link = arguments.get("cancel_link")
            if not (
                cancel_link
                or reservation_id
                or re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
            ):
                return [
                    TextContent(
                        type="text",
                        text=(
                            "Provide cancel_link (library), reservation_id, or "
                            "date in YYYY-MM-DD format."
                        ),
                    )
                ]
            result = await cancel_reservation(
                date,
                arguments.get("room_name"),
                arguments.get("reason"),
                reservation_id=reservation_id,
                cancel_link=cancel_link,
            )
            return [TextContent(type="text", text=_format_cancel(result, cancel_link))]

        elif name == "login":
            logged_in = await ensure_logged_in()
            text = (
                "Login successful. Session saved."
                if logged_in
                else "Already logged in."
            )
            return [TextContent(type="text", text=text)]

        else:
            return [TextContent(type="text", text=f"Unknown tool: {name}")]

    except CredentialsRejectedError as e:
        return [
            TextContent(
                type="text",
                text=(
                    f"Login failed: {e}\n"
                    "UCSD did not accept the saved credentials. If the password "
                    f"has changed, it has to be entered again. {_TERMINAL_LOGIN}"
                ),
            )
        ]
    except LoginError as e:
        return [TextContent(type="text", text=f"Login failed: {e}")]
    except SessionExpiredError:
        return [
            TextContent(
                type="text",
                text=(
                    "Session expired, and no UCSD credentials are saved to renew "
                    f"it. {_TERMINAL_LOGIN}"
                ),
            )
        ]
    except DateUnavailableError as e:
        return [TextContent(type="text", text=str(e))]
    except BookingError as e:
        return [TextContent(type="text", text=f"Booking failed: {e}")]
    except Exception as e:
        # First line only: Playwright appends a call log that can echo filled values.
        first_line = str(e).splitlines()[0] if str(e) else ""
        return [
            TextContent(type="text", text=f"Error: {type(e).__name__}: {first_line}")
        ]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream, write_stream, server.create_initialization_options()
        )


def main_sync():
    asyncio.run(main())


if __name__ == "__main__":
    main_sync()
