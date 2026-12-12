import asyncio
import os
import sys

import typer
from playwright.async_api import Error as PlaywrightError
from rich.console import Console
from rich.table import Table

from study_room.auth import LoginError, SessionExpiredError, is_session_valid
from study_room.auth import console as auth_console
from study_room.auth import login as auth_login
from study_room.booking import (
    CANCEL_REASONS,
    LOCATIONS,
    BookingError,
    Reservation,
    Room,
    book_room,
    cancel_link_bookings,
    cancel_reservation,
    library_bookings_on,
    my_events,
    search_and_book,
    search_rooms,
)
from study_room.config import load_config, save_config
from study_room.updater import (
    check_pypi_latest,
    get_current_version,
    get_update_notice,
    run_update,
)


def _version_check_callback(result=None):
    """Called after every command. Prints update notice to stderr."""
    if len(sys.argv) > 1 and sys.argv[1] == "update":
        return
    if os.environ.get("STUDY_ROOM_NO_UPDATE_CHECK"):
        return
    try:
        notice = get_update_notice()
        if notice:
            console.print(f"\n[yellow]⚠ {notice}[/yellow]", stderr=True)
    except Exception:
        pass


app = typer.Typer(
    help="UCSD Study Room Booking Tool", result_callback=_version_check_callback
)
console = Console()


def _at_terminal() -> bool:
    return sys.stdin.isatty()


@app.command()
def login(
    username: str = typer.Option(None, help="UCSD username (asked for if omitted)"),
    headed: bool = typer.Option(
        False, "--headed", help="Show the browser window (debugging)"
    ),
):
    """SSO login + Duo Push authentication."""
    # The password is only read from a person at a terminal: never from an option,
    # a pipe, or an AI assistant's shell, where it would end up in a transcript.
    if not _at_terminal():
        console.print(
            "[red]Login reads your password from the keyboard, so it stays out of "
            "shell history and AI chat transcripts. "
            "Run this command yourself in a terminal window.[/red]"
        )
        # Some terminals (and `ssh` without -t) do not look like one to Python.
        console.print("If this is a terminal window, try a different terminal app.")
        raise typer.Exit(1)
    username = username or typer.prompt("Username")
    password = typer.prompt("Password", hide_input=True)
    try:
        with auth_console.status("Logging in..."):
            headless = False if headed else None
            asyncio.run(auth_login(username, password, headless=headless))
    except LoginError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from None
    except PlaywrightError as e:
        # Network/browser failures (e.g. EMS not responding): one line, no traceback
        console.print(f"[red]Login failed: {str(e).splitlines()[0]}[/red]")
        raise typer.Exit(1) from None


def _rooms_table(rooms: list[Room]) -> Table:
    table = Table(title="Available Rooms")
    table.add_column("#", style="cyan")
    table.add_column("Room", style="green")
    table.add_column("Location")
    table.add_column("Max people", justify="right")
    for i, room in enumerate(rooms, 1):
        table.add_row(
            str(i),
            room.name,
            LOCATIONS[room.location],
            str(room.capacity) if room.capacity else "",
        )
    return table


def _choose_room(rooms: list[Room]) -> Room | None:
    """Ask which of the listed rooms to book; None if the user declines."""
    choice = typer.prompt(f"Book a room? [1-{len(rooms)}/n]", default="n")
    if choice.lower() == "n":
        return None
    if choice.isdigit() and 1 <= int(choice) <= len(rooms):
        return rooms[int(choice) - 1]
    console.print("[red]Invalid selection.[/red]")
    return None


@app.command()
def search(
    date: str = typer.Option(..., help="Date (YYYY-MM-DD)"),
    start: str = typer.Option(..., help="Start time (HH:MM)"),
    end: str = typer.Option(..., help="End time (HH:MM)"),
    location: str = typer.Option(
        None, help=f"Search only one location: {', '.join(LOCATIONS)}"
    ),
    people: int = typer.Option(
        None, min=1, help="Group size; list only rooms that hold this many"
    ),
    book: bool = typer.Option(False, "--book", "-b", help="Book after search"),
):
    """Search available rooms. Use --book to book interactively."""
    if book and location == "price_center":
        # search_and_book: search → select → book in a single browser
        async def pick_room(rooms: list[Room]) -> Room | None:
            console.print(_rooms_table(rooms))
            return _choose_room(rooms)

        try:
            result = asyncio.run(
                search_and_book(
                    date, start, end, room_selector=pick_room, people=people
                )
            )
            console.print(f"[green]{result}[/green]")
        except SessionExpiredError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1) from None
        except BookingError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1) from None
    else:
        # search every backend, then book the chosen room in a second step
        try:
            result = asyncio.run(
                search_rooms(date, start, end, location=location, people=people)
            )
        except SessionExpiredError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1) from None
        except BookingError as e:
            console.print(f"[yellow]{e}[/yellow]")
            raise typer.Exit(1) from None

        rooms = result.bookable_rooms
        if rooms:
            console.print(_rooms_table(rooms))
        else:
            console.print(f"[yellow]{result.no_bookable_message()}[/yellow]")
        for note in result.notes:
            console.print(f"[dim]Note: {note}[/dim]")
        if not result.detailed:
            console.print(
                "[dim]Note: EMS availability data could not be read; "
                "showing bookable Price Center rooms only.[/dim]"
            )
        if not book:
            return
        if not rooms:
            raise typer.Exit(1)

        selected = _choose_room(rooms)
        if selected is None:
            console.print("[green]Booking cancelled.[/green]")
            return
        try:
            booked = asyncio.run(book_room(date, start, end, selected.name))
            console.print(f"[green]{booked}[/green]")
        except (SessionExpiredError, BookingError) as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1) from None


def _reservations_table(
    reservations: list[Reservation], title: str, numbered: bool = False
) -> Table:
    table = Table(title=title)
    if numbered:
        table.add_column("#", style="cyan")
    table.add_column("Date", style="cyan")
    table.add_column("Time", style="cyan")
    table.add_column("Room", style="green")
    table.add_column("Location")
    table.add_column("Status", style="yellow")
    table.add_column("ID", style="dim")
    for i, r in enumerate(reservations, 1):
        table.add_row(
            *([str(i)] if numbered else []),
            r.date,
            r.time,
            r.room,
            LOCATIONS.get(r.location, "Library"),
            r.status,
            r.reservation_id or "-",
        )
    return table


def _load_events():
    try:
        return asyncio.run(my_events())
    except (SessionExpiredError, BookingError) as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from None


@app.command()
def events(
    past: bool = typer.Option(
        False, "--past", help="Also show past and cancelled library bookings"
    ),
):
    """Show current reservations."""
    listing = _load_events()

    if listing.reservations:
        console.print(_reservations_table(listing.reservations, "My Reservations"))
    else:
        console.print("[yellow]No current reservations.[/yellow]")
    if past and listing.past:
        console.print(_reservations_table(listing.past, "Past Library Bookings"))
    for note in listing.notes:
        console.print(f"[dim]Note: {note}[/dim]")


def _cancel_library(link: str) -> None:
    """Cancel one library booking through its cancel link, asking first."""
    try:
        live = asyncio.run(cancel_link_bookings(link))
        chosen = None
        if len(live) > 1:
            console.print(_reservations_table(live, "Bookings on This Link", True))
            choice = typer.prompt(
                f"Select booking to cancel [1-{len(live)}/n]", default="n"
            )
            if not (choice.isdigit() and 1 <= int(choice) <= len(live)):
                console.print("Nothing was cancelled.")
                raise typer.Exit(0 if choice.lower() == "n" else 1)
            chosen = live[int(choice) - 1].reservation_id
        elif live:
            only = live[0]
            if not typer.confirm(f"Cancel {only.room} ({only.date} {only.time})?"):
                console.print("Nothing was cancelled.")
                raise typer.Exit(0)
        # With nothing left to cancel, this still reports it and updates the record.
        result = asyncio.run(
            cancel_reservation(cancel_link=link, reservation_id=chosen)
        )
    except BookingError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from None
    if result.status != "cancelled":
        console.print(f"[red]{result.message}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]{result.message}[/green]")


_LINK_PROMPT = "Paste the cancel link from the library's confirmation email"


@app.command()
def cancel(
    date: str = typer.Option(None, help="Date (YYYY-MM-DD)"),
    reason: str = typer.Option(None, help="Cancel reason (Price Center only)"),
    link: str = typer.Option(
        None, help="Cancel link from a library confirmation email"
    ),
):
    """Cancel a reservation. Interactive selection if no date given.

    Library bookings are cancelled with the link in the confirmation email.
    """
    if link is not None:
        _cancel_library(link)
        return

    # Step 1: If no date, show all events and let user pick
    if date is None:
        listing = _load_events()
        reservations = listing.reservations

        if not reservations:
            console.print("[yellow]No current reservations.[/yellow]")
            raise typer.Exit(0)

        console.print(_reservations_table(reservations, "My Reservations", True))
        for note in listing.notes:
            console.print(f"[dim]Note: {note}[/dim]")

        choice = typer.prompt(
            f"Select reservation to cancel [1-{len(reservations)}/n]", default="n"
        )
        if choice.lower() == "n":
            console.print("Cancelled.")
            raise typer.Exit(0)
        try:
            selected = reservations[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            raise typer.Exit(1) from None

        if selected.location != "price_center":
            _cancel_library(typer.prompt(_LINK_PROMPT))
            return

        date_for_cancel = selected.date  # raw date text from My Events table
        room_for_cancel = selected.room
        id_for_cancel = selected.reservation_id
    else:
        on_record = library_bookings_on(date)
        if on_record:
            console.print(_reservations_table(on_record, "Library Bookings"))
            console.print(
                "[dim]For a Price Center reservation on this date, run "
                "'study-room cancel' without --date.[/dim]"
            )
            _cancel_library(typer.prompt(_LINK_PROMPT))
            return

        date_for_cancel = date
        room_for_cancel = None
        id_for_cancel = None

    # Step 2: If no reason, show reason picker
    if reason is None:
        console.print("\n[bold]Cancel Reason:[/bold]")
        for i, r in enumerate(CANCEL_REASONS, 1):
            console.print(f"  {i}. {r}")
        reason_choice = typer.prompt(f"Select reason [1-{len(CANCEL_REASONS)}]")
        try:
            reason = CANCEL_REASONS[int(reason_choice) - 1]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            raise typer.Exit(1) from None

    # Step 3: Execute cancel
    try:
        result = asyncio.run(
            cancel_reservation(
                date_for_cancel, room_for_cancel, reason, reservation_id=id_for_cancel
            )
        )
    except SessionExpiredError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from None
    except BookingError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from None

    if result.status == "cancelled":
        console.print(f"[green]{result.message}[/green]")
    elif result.status == "needs_selection":
        console.print(f"[yellow]{result.message}[/yellow]")
        table = Table(title="Matching Reservations")
        table.add_column("#", style="cyan")
        table.add_column("Date", style="green")
        table.add_column("Room", style="green")
        table.add_column("Status", style="yellow")
        table.add_column("ID", style="dim")
        for i, r in enumerate(result.reservations, 1):
            table.add_row(str(i), r.date, r.room, r.status, r.reservation_id)
        console.print(table)

        choice = typer.prompt(f"Select [1-{len(result.reservations)}/n]", default="n")
        if choice.lower() == "n":
            console.print("Cancelled.")
            raise typer.Exit(0)
        try:
            selected = result.reservations[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            raise typer.Exit(1) from None

        result2 = asyncio.run(
            cancel_reservation(
                date_for_cancel,
                selected.room,
                reason,
                reservation_id=selected.reservation_id,
            )
        )
        if result2.status == "cancelled":
            console.print(f"[green]{result2.message}[/green]")
        else:
            console.print(f"[red]{result2.message}[/red]")
    else:
        console.print(f"[red]{result.message}[/red]")


@app.command()
def config(
    name: str = typer.Option(None, help="Name"),
    email: str = typer.Option(None, help="Email"),
    attendees: int = typer.Option(None, help="Default number of attendees"),
):
    """View or update user settings."""
    cfg = load_config()
    changed = False

    if name is not None:
        cfg["name"] = name
        changed = True
    if email is not None:
        cfg["email"] = email
        changed = True
    if attendees is not None:
        cfg["default_attendees"] = attendees
        changed = True

    if changed:
        save_config(cfg)
        console.print("[green]Settings saved.[/green]")
    else:
        for key, value in cfg.items():
            console.print(f"  {key}: {value}")


@app.command()
def status():
    """Check current session status."""
    if is_session_valid():
        console.print("[green]Session valid[/green]")
    else:
        console.print("[yellow]Session expired — run 'study-room login'[/yellow]")


@app.command()
def update():
    """Update ucsd-study-room to the latest version."""
    current = get_current_version()
    latest = check_pypi_latest()

    if latest:
        console.print(f"Current version: {current}")
        console.print(f"Latest version:  {latest}")
    else:
        console.print(f"Current version: {current}")
        console.print("[yellow]Could not reach PyPI.[/yellow]")
        raise typer.Exit(1)

    status, message = run_update()
    if status == "updated":
        console.print(f"[green]✓ {message}[/green]")
    elif status == "current":
        console.print(f"[green]{message}[/green]")
    else:
        console.print(f"[red]✗ {message}[/red]")
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
