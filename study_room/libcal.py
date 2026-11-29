"""Geisel and WongAvery Library study rooms on LibCal (https://ucsd.libcal.com).

Room lists and availability are public: no login or browser is needed to search.
Booking signs in through UCSD SSO. LibCal has no page listing a patron's
bookings, so they are listed from `library_record`, and a booking is cancelled
through the link in its confirmation email, which also needs no login.
"""

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html import unescape
from itertools import groupby
from urllib.parse import urljoin

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from study_room import library_record
from study_room.auth import (
    SessionExpiredError,
    complete_sso,
    get_authenticated_context,
)
from study_room.library_record import BOOKED, CANCELLED, Booking
from study_room.models import (
    BookingError,
    CancelResult,
    Reservation,
    Room,
    SearchResult,
)

BASE_URL = "https://ucsd.libcal.com"
_SPACES_URL = f"{BASE_URL}/allspaces"
_GRID_URL = f"{BASE_URL}/spaces/availability/grid"
_ADD_URL = f"{BASE_URL}/spaces/availability/booking/add"
_TIMES_URL = f"{BASE_URL}/ajax/space/times"
_END_SESSION_URL = f"{BASE_URL}/ajax/space/session/end"
# Where the Booking Details form posts; the answer carries the outcome.
_CHECKOUT_PATH = "/ajax/equipment/checkout"
# `bookingMethod` on LibCal's room pages; sent back when submitting times.
_BOOKING_METHOD = 12
_FORM_TIMEOUT_MS = 15000
_BUTTON_TIMEOUT_MS = 10000
_SUBMIT_TIMEOUT_MS = 30000
_TIMEOUT_S = 15
# The availability endpoint answers 403 without a LibCal Referer.
_HEADERS = {"User-Agent": "ucsd-study-room", "Referer": _SPACES_URL}

# LibCal location ids, keyed by our `location` names.
LOCATION_IDS = {"geisel": 11273, "wongavery": 11274}
_LOCATION_BY_ID = {lid: name for name, lid in LOCATION_IDS.items()}

# LibCal group ids of the general study rooms: Geisel Service Hub, Geisel
# floors 1-2, Geisel tower, WongAvery. The page's other groups (sensory room,
# video booths, student community space) serve other purposes.
STUDY_ROOM_GROUPS = {35687, 35688, 35689, 35690}

_SLOT = timedelta(minutes=30)
_SLOT_FORMAT = "%Y-%m-%d %H:%M:%S"
_RESOURCE_RE = re.compile(r"resources\.push\(\{(.*?)\}\);", re.S)

UNALIGNED_NOTE = (
    "Library rooms were not searched: they can only be booked in 30-minute "
    "steps (start and end on :00 or :30)."
)
WINDOW_NOTE = "The date is past the library's booking window."
_UNCONFIRMED = "LibCal did not confirm the booking. Check your email before retrying."


@dataclass(frozen=True)
class Space:
    eid: int  # LibCal item id
    name: str
    capacity: int
    location: str  # key of LOCATION_IDS
    category: str  # LibCal group name
    gid: int  # LibCal group id


def is_library_room(room_name: str) -> bool:
    return room_name.startswith(("Geisel ", "WongAvery "))


def _js_field(block: str, key: str):
    """Read `key: <string or int literal>` from a JS object literal."""
    match = re.search(rf'\b{key}:\s*("(?:[^"\\]|\\.)*"|-?\d+)', block)
    if match is None:
        raise ValueError(f"missing field '{key}'")
    return json.loads(match.group(1))


def parse_spaces(html: str) -> list[Space]:
    """Read the study rooms from the inline script of the all-spaces page.

    Returns them in page order. Raises ValueError if the page no longer has
    the expected shape.
    """
    blocks = _RESOURCE_RE.findall(html)
    if not blocks:
        raise ValueError("no rooms found on the LibCal page")
    spaces = []
    for block in blocks:
        gid = _js_field(block, "gid")
        if gid not in STUDY_ROOM_GROUPS:
            continue
        location = _LOCATION_BY_ID.get(_js_field(block, "lid"))
        if location is None:
            continue
        spaces.append(
            Space(
                eid=_js_field(block, "eid"),
                name=_js_field(block, "title"),
                capacity=_js_field(block, "capacity"),
                location=location,
                category=_js_field(block, "grouping"),
                gid=gid,
            )
        )
    return spaces


def free_rooms(
    spaces: list[Space], slots: list[dict], day: date, start: time, end: time
) -> list[Room]:
    """Rooms whose every 30-minute slot in [start, end) is open.

    A slot is open when it has no `className`; booked and padding slots carry
    one. Slots for rooms not in `spaces` are ignored: the endpoint also
    returns rooms the page does not list.
    """
    open_until = {
        (slot["itemId"], slot["start"]): slot["end"]
        for slot in slots
        if not slot.get("className")
    }
    steps = []
    at = datetime.combine(day, start)
    stop = datetime.combine(day, end)
    while at < stop:
        steps.append((at.strftime(_SLOT_FORMAT), (at + _SLOT).strftime(_SLOT_FORMAT)))
        at += _SLOT

    return [
        Room(
            name=space.name,
            available=True,
            location=space.location,
            category=space.category,
            capacity=space.capacity,
        )
        for space in spaces
        # Same-format timestamps compare correctly as strings.
        if all(
            open_until.get((space.eid, begin), "") >= finish for begin, finish in steps
        )
    ]


def _parse_times(date_iso: str, start_time: str, end_time: str):
    """Returns (day, start, end, aligned); aligned means both times sit on :00/:30."""
    day = date.fromisoformat(date_iso)
    start = time.fromisoformat(start_time)
    end = time.fromisoformat(end_time)
    if end <= start:
        raise BookingError("End time must be after start time.")
    aligned = not any(t.minute % 30 or t.second for t in (start, end))
    return day, start, end, aligned


async def _fetch(
    day: date, locations: list[str], transport: httpx.AsyncBaseTransport | None
) -> tuple[list[Space], list[dict]]:
    """The study rooms at `locations` and each location's availability payload."""
    window = {
        "start": day.isoformat(),
        "end": (day + timedelta(days=1)).isoformat(),
        "gid": 0,
        "pageSize": 100,
    }
    try:
        async with httpx.AsyncClient(
            headers=_HEADERS,
            timeout=_TIMEOUT_S,
            follow_redirects=True,
            transport=transport,
        ) as client:
            page, *grids = await asyncio.gather(
                client.get(_SPACES_URL),
                *(
                    client.post(_GRID_URL, data={**window, "lid": LOCATION_IDS[loc]})
                    for loc in locations
                ),
            )
        for response in (page, *grids):
            response.raise_for_status()
        spaces = [s for s in parse_spaces(page.text) if s.location in locations]
        payloads = [grid.json() for grid in grids]
        for payload in payloads:
            if not isinstance(payload["slots"], list):
                raise ValueError("unexpected availability data")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        detail = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise BookingError(f"Library room lookup failed: {detail}") from e
    return spaces, payloads


async def search(
    date_iso: str,
    start_time: str,
    end_time: str,
    locations: list[str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> SearchResult:
    """Find free library study rooms.

    Args: date as YYYY-MM-DD, times as HH:MM (24h), locations as keys of
    LOCATION_IDS. `transport` replaces the network in tests.
    """
    day, start, end, aligned = _parse_times(date_iso, start_time, end_time)
    if not aligned:
        return SearchResult(rooms=[], notes=[UNALIGNED_NOTE])

    spaces, payloads = await _fetch(day, locations, transport)
    slots = [slot for payload in payloads for slot in payload["slots"]]
    rooms = free_rooms(spaces, slots, day, start, end)
    past_window = any(p.get("windowEnd") and not p["slots"] for p in payloads)
    return SearchResult(rooms=rooms, notes=[WINDOW_NOTE] if past_window else [])


# === Booking ===


def _on_libcal(url: str) -> bool:
    return url.startswith(BASE_URL)


def _text(fragment: str) -> str:
    """Flatten an HTML fragment from LibCal to one line of text."""
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _element_text(fragment: str, class_name: str) -> str | None:
    """Text of the first element with `class_name`, or None if there is none."""
    match = re.search(
        rf'<(\w+)[^>]*\bclass="[^"]*(?<![\w-]){re.escape(class_name)}(?![\w-])'
        rf'[^"]*"[^>]*>(.*?)</\1>',
        fragment,
        re.S,
    )
    return _text(match.group(2)) if match else None


def _start_slot(
    space: Space, slots: list[dict], day: date, start: time, end: time
) -> dict:
    """The open slot the booking starts on; BookingError if the range is taken."""
    if not free_rooms([space], slots, day, start, end):
        raise BookingError(f"'{space.name}' is not available for the selected time.")
    begin = datetime.combine(day, start).strftime(_SLOT_FORMAT)
    return next(s for s in slots if s["itemId"] == space.eid and s["start"] == begin)


def _pending_form(booking: dict) -> dict:
    """A pending booking as LibCal's `bookings[0][...]` form fields."""
    return {
        f"bookings[0][{key}]": booking[key]
        for key in ("id", "eid", "seat_id", "gid", "lid", "start", "end", "checksum")
    }


async def _post_json(api, url: str, form: dict, referer: str) -> dict:
    response = await api.post(url, form=form, headers={"Referer": referer})
    if not response.ok:
        # A refusal comes as plain text, e.g. 400 "Invalid Checksum."
        try:
            reason = _text(await response.text())[:200]
        except PlaywrightError:
            reason = ""
        detail = f": {reason}" if reason else "."
        raise BookingError(f"LibCal answered {response.status} to {url}{detail}")
    try:
        data = await response.json()
    except (PlaywrightError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise BookingError(f"LibCal sent an unreadable answer to {url}.")
    if data.get("error"):
        raise BookingError(_text(str(data["error"])))
    return data


# How LibCal's own page words the parts of a `limitIssues` entry.
_LIMIT_UNITS = {"duration": " minutes", "frequency": " bookings"}
_LIMIT_PERIODS = {
    "d": " per day",
    "w": " per week",
    "m": " per month",
    "y": " per year",
    "t": " at a time",
}


def _limit_error(data: dict) -> BookingError:
    """`limitIssues` as a sentence; LibCal reports them for the selected times."""
    issues = data["limitIssues"]
    try:
        detail = " ".join(
            f"{issue['group']}: you can only reserve {issue['allowed']}"
            f"{_LIMIT_UNITS[issue['type']]}{_LIMIT_PERIODS[issue['frequency']]}, "
            f"and this selection has {issue['used']}{_LIMIT_UNITS[issue['type']]}."
            for issue in issues
        )
    except (KeyError, TypeError):
        detail = json.dumps(issues)
    return BookingError(f"LibCal booking limit reached: {detail}")


def _pending(data: dict) -> dict:
    """The pending booking in LibCal's answer; BookingError if it made none."""
    bookings = data.get("bookings")
    if not bookings:
        if data.get("limitIssues"):
            raise _limit_error(data)
        raise BookingError("LibCal did not accept the selected time.")
    return bookings[0]


async def _hold_times(api, space: Space, slot: dict, day: date, end: time) -> str:
    """Select the room and time range the way the availability grid does.

    Returns the URL LibCal sends the browser to next (its sign-in step).
    """
    referer = f"{BASE_URL}/space/{space.eid}"
    lid = LOCATION_IDS[space.location]
    window = {
        "lid": lid,
        "gid": space.gid,
        "start": day.isoformat(),
        "end": (day + timedelta(days=1)).isoformat(),
    }
    data = await _post_json(
        api,
        _ADD_URL,
        {
            "add[eid]": space.eid,
            "add[gid]": space.gid,
            "add[lid]": lid,
            "add[start]": slot["start"][:16],
            "add[checksum]": slot["checksum"],
            **window,
        },
        referer,
    )
    booking = _pending(data)

    # LibCal picks a default end time; move it to the requested one.
    wanted = datetime.combine(day, end).strftime(_SLOT_FORMAT)
    if booking["end"] != wanted:
        if wanted not in booking["options"]:
            latest = booking["options"][-1][11:16] if booking["options"] else "none"
            raise BookingError(
                f"LibCal does not allow '{space.name}' to be booked until "
                f"{wanted[11:16]} from this start time (latest end: {latest})."
            )
        checksum = booking["optionChecksums"][booking["options"].index(wanted)]
        data = await _post_json(
            api,
            _ADD_URL,
            {
                "update[id]": booking["id"],
                "update[checksum]": checksum,
                "update[end]": wanted,
                **window,
                **_pending_form(booking),
            },
            referer,
        )
        booking = _pending(data)
    if data.get("limitIssues"):
        raise _limit_error(data)

    data = await _post_json(
        api,
        _TIMES_URL,
        {
            "patron": "",
            "patronHash": "",
            "returnUrl": f"/space/{space.eid}",
            "method": _BOOKING_METHOD,
            **_pending_form(booking),
        },
        referer,
    )
    if not data.get("redirect"):
        raise BookingError("LibCal did not offer its sign-in step.")
    return urljoin(BASE_URL, data["redirect"])


async def _open_form(page) -> None:
    """Wait for LibCal's Booking Details form and pass its terms step.

    The sign-in URL and the form share one address, so only the form itself
    tells that the browser has arrived.
    """
    try:
        await page.locator("#s-lc-eq-bform").wait_for(
            state="attached", timeout=_FORM_TIMEOUT_MS
        )
        terms = page.locator("#terms_accept")
        if await terms.is_visible():
            await terms.click()
        await page.locator("#btn-form-submit").wait_for(
            state="visible", timeout=_BUTTON_TIMEOUT_MS
        )
    except PlaywrightError:
        where = page.url.split("?")[0]
        raise BookingError(
            f"LibCal did not show its booking form (stopped at {where})."
        ) from None


async def _release(page) -> None:
    """Best effort: give back the times LibCal holds while the form is open."""
    with contextlib.suppress(PlaywrightError):
        session = await page.evaluate("springyPage.sessionId")
        await page.context.request.post(
            _END_SESSION_URL, form={"session": session}, headers={"Referer": page.url}
        )


async def _submit(page) -> tuple[int, str]:
    """Submit the form; returns the status and body of LibCal's answer."""
    try:
        async with page.expect_response(
            lambda response: _CHECKOUT_PATH in response.url,
            timeout=_SUBMIT_TIMEOUT_MS,
        ) as answer:
            await page.locator("#btn-form-submit").click()
        response = await answer.value
        return response.status, await response.text()
    except PlaywrightError:
        raise BookingError(_UNCONFIRMED) from None


def _confirmation(status: int, body: str, booked: str) -> str:
    """The booking result, read from LibCal's answer to the submitted form.

    On success the body is the HTML LibCal shows in place of the form, sent as
    a JSON string; its status message is what marks the booking as made. A
    refusal (a booking limit, say) comes as status 500 with the reason as HTML.
    `booked` names the room and time.
    """
    try:
        decoded = json.loads(body)
    except ValueError:
        decoded = None
    fragment = decoded if isinstance(decoded, str) else body
    if status != 200:
        detail = _text(fragment)[:300] or f"status {status}, no reason given"
        raise BookingError(f"LibCal refused the booking: {detail}")
    message = _element_text(fragment, "s-lc-eq-booking-status-msg")
    if message is None:
        raise BookingError(_UNCONFIRMED)
    title = _element_text(fragment, "s-lc-eq-success-title")
    return f"{title}: {booked}. {message}" if title else f"{booked}. {message}"


async def book_room(
    date_iso: str,
    start_time: str,
    end_time: str,
    room_name: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Book one library room, signing in through UCSD SSO in a headless browser.

    Args: date as YYYY-MM-DD, times as HH:MM (24h). `transport` replaces the
    availability lookup's network in tests.
    """
    day, start, end, aligned = _parse_times(date_iso, start_time, end_time)
    if not aligned:
        raise BookingError(
            "Library rooms can only be booked in 30-minute steps "
            "(start and end on :00 or :30)."
        )

    spaces, payloads = await _fetch(day, list(LOCATION_IDS), transport)
    space = next((s for s in spaces if s.name == room_name), None)
    if space is None:
        raise BookingError(f"'{room_name}' is not a library study room.")
    slots = [slot for payload in payloads for slot in payload["slots"]]
    slot = _start_slot(space, slots, day, start, end)

    async with async_playwright() as p:
        context = await get_authenticated_context(p)
        if context is None:
            raise SessionExpiredError("Session expired. Please run 'study-room login'.")
        try:
            sign_in_url = await _hold_times(context.request, space, slot, day, end)
            page = await context.new_page()
            await page.goto(sign_in_url)
            await complete_sso(page, _on_libcal)
            try:
                await _open_form(page)
            except BookingError:
                await _release(page)
                raise
            status, body = await _submit(page)
            if status != 200:
                # Refused, so nothing was booked, yet LibCal keeps holding the times.
                await _release(page)
        finally:
            await context.browser.close()
    message = _confirmation(
        status, body, f"{room_name} ({date_iso} {start_time}-{end_time})"
    )
    # The booking stands even if it cannot be written down.
    with contextlib.suppress(OSError):
        library_record.record(
            Booking(room_name, date_iso, f"{start:%H:%M}", f"{end:%H:%M}")
        )
    return message


# === Listing and cancelling ===

_CANCEL_PAGE = f"{BASE_URL}/equipment/cancel"
_CANCEL_API = f"{BASE_URL}/ajax/equipment/cancel"
# Mail gateways wrap the link (urldefense.com/v3/__<link>__;...), so it is
# searched for rather than matched whole. Only the token is ever used.
_CANCEL_LINK_RE = re.compile(
    r"https://ucsd\.libcal\.com/equipment/cancel\?id=([0-9a-f]+)"
)
_BOOKING_BLOCK_RE = re.compile(r'<div id="booking_(\d+)"')
# A booking that can still be cancelled has its own Cancel Booking button; the
# confirm dialogs carry a `data-id` too, even for a cancelled booking.
_LIVE_RE = re.compile(
    r'class="[^"]*(?<![\w-])s-lc-cancel-single(?![\w-])[^"]*"\s+data-id="(\d+)"'
)
# "1:00pm - 2:00pm, Wednesday, December 9, 2026"
_TIMES_RE = re.compile(
    r"(\d{1,2}:\d{2}[ap]m) - (\d{1,2}:\d{2}[ap]m), \w+, (\w+ \d{1,2}, \d{4})"
)

STALE_NOTE = (
    "Library bookings are read from this computer's record and may be out of "
    "date: bookings made or cancelled on the library website are not reflected."
)
LINK_HELP = (
    "Library bookings are cancelled with the link in the library's confirmation "
    "email (from alerts@mail.libcal.com)."
)


@dataclass(frozen=True)
class LinkedBooking:
    """One booking on a cancel link's page."""

    booking_id: str  # LibCal's number for it
    slot: Booking
    live: bool  # False once cancelled or over


def _location_of(room_name: str) -> str | None:
    """The key of LOCATION_IDS a room belongs to, judged by its name."""
    for location, prefix in (("geisel", "Geisel "), ("wongavery", "WongAvery ")):
        if room_name.startswith(prefix):
            return location
    return None


def _reservation(slot: Booking, status: str, booking_id: str = "") -> Reservation:
    return Reservation(
        date=slot.date,
        time=f"{slot.start} - {slot.end}",
        room=slot.room,
        status=status,
        reservation_id=booking_id,
        location=_location_of(slot.room) or "library",
    )


def _describe(slot: Booking) -> str:
    return f"{slot.room} ({slot.date} {slot.start}-{slot.end})"


def cancel_token(link: str) -> str:
    """The token in a LibCal cancel link; BookingError if `link` is not one."""
    match = _CANCEL_LINK_RE.search(link)
    if match is None:
        raise BookingError(
            "Not a library cancel link. It looks like "
            f"{_CANCEL_PAGE}?id=... and comes in the confirmation email."
        )
    return match.group(1)


def parse_cancel_page(html: str) -> list[LinkedBooking]:
    """The bookings a cancel link's page shows; ValueError if it has none."""
    live = set(_LIVE_RE.findall(html))
    parts = _BOOKING_BLOCK_RE.split(html)
    found = []
    for booking_id, block in zip(parts[1::2], parts[2::2], strict=True):
        room = re.search(r"<h2>(.*?)</h2>", block, re.S)
        times = _TIMES_RE.search(
            _element_text(block, "s-lc-eq-cancel-booking-times") or ""
        )
        if room is None or times is None:
            raise ValueError("unexpected cancel page")
        start, end = (
            datetime.strptime(text, "%I:%M%p").strftime("%H:%M")
            for text in times.group(1, 2)
        )
        day = datetime.strptime(times.group(3), "%B %d, %Y").date()
        found.append(
            LinkedBooking(
                booking_id=booking_id,
                slot=Booking(_text(room.group(1)), day.isoformat(), start, end),
                live=booking_id in live,
            )
        )
    if not found:
        raise ValueError("no bookings on the cancel page")
    return found


def _client(transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=_HEADERS, timeout=_TIMEOUT_S, follow_redirects=True, transport=transport
    )


async def linked_bookings(
    link: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[LinkedBooking]:
    """Read a cancel link's page. Reading changes nothing and needs no login."""
    token = cancel_token(link)
    try:
        async with _client(transport) as client:
            response = await client.get(_CANCEL_PAGE, params={"id": token})
        if response.status_code == 404:
            raise BookingError("LibCal does not know this cancel link.")
        response.raise_for_status()
        return parse_cancel_page(response.text)
    except (httpx.HTTPError, ValueError) as e:
        detail = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise BookingError(f"The cancel link could not be read: {detail}") from e


async def cancel_by_link(
    link: str,
    booking_id: str | None = None,
    room_name: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> CancelResult:
    """Cancel the one booking a cancel link is for.

    A link made by booking several rooms at once covers them all; then
    `booking_id` or `room_name` says which, and without them the result is
    "needs_selection" and nothing is cancelled.
    """
    token = cancel_token(link)
    linked = await linked_bookings(link, transport)
    now = now or datetime.now()
    for gone in linked:
        if not gone.live and gone.slot.ends_at > now:
            library_record.mark_cancelled(gone.slot.key)

    live = [b for b in linked if b.live]
    if not live:
        names = "; ".join(_describe(b.slot) for b in linked)
        return CancelResult(
            status="error",
            message=f"Nothing to cancel: {names} is already cancelled or over.",
        )
    wanted = [
        b
        for b in live
        if (not booking_id or b.booking_id == booking_id)
        and (not room_name or b.slot.room == room_name)
    ]
    if len(wanted) != 1:
        return CancelResult(
            status="needs_selection" if len(live) > 1 else "error",
            message=(
                f"This cancel link covers {len(live)} bookings. Which one?"
                if wanted
                else "This cancel link has no such booking. It covers:"
            ),
            reservations=[
                _reservation(b.slot, "Confirmed", b.booking_id) for b in live
            ],
        )
    target = wanted[0]

    try:
        async with _client(transport) as client:
            response = await client.post(
                f"{_CANCEL_API}/{token}/{target.booking_id}",
                headers={
                    "Referer": f"{_CANCEL_PAGE}?id={token}",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as e:
        raise BookingError(
            "LibCal did not confirm the cancellation. Open the cancel link to "
            "see whether the booking is still there."
        ) from e
    if not isinstance(data, dict) or not data.get("success"):
        reason = _text(str(data.get("error") or "")) if isinstance(data, dict) else ""
        raise BookingError(
            f"LibCal refused the cancellation: {reason or 'no reason given'}"
        )

    library_record.mark_cancelled(target.slot.key)
    left = len(live) - 1
    more = f" {left} other booking(s) on this link remain." if left else ""
    return CancelResult(
        status="cancelled", message=f"Cancelled: {_describe(target.slot)}.{more}"
    )


async def live_bookings(
    link: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[Reservation]:
    """The bookings a cancel link can still cancel, each with LibCal's number."""
    return [
        _reservation(b.slot, "Confirmed", b.booking_id)
        for b in await linked_bookings(link, transport)
        if b.live
    ]


def recorded_bookings(
    date_iso: str, room_name: str | None = None, now: datetime | None = None
) -> list[Reservation]:
    """Recorded bookings still to come on a date, optionally for one room."""
    now = now or datetime.now()
    return [
        _reservation(b, "Confirmed")
        for b in library_record.load()
        if b.status == BOOKED
        and b.ends_at > now
        and b.date == date_iso
        and (not room_name or b.room == room_name)
    ]


async def _mark_freed(
    bookings: list[Booking],
    settled: set,
    now: datetime,
    transport: httpx.AsyncBaseTransport | None,
) -> list[str]:
    """Mark recorded bookings cancelled when LibCal shows their time open again.

    Only an open slot counts: a booking whose slots are missing or taken stays,
    though it may by now be someone else's. Returns notes on what went unchecked.
    """

    def place(booking: Booking):
        return booking.date, _location_of(booking.room)

    pending = sorted(
        (
            b
            for b in bookings
            if b.status == BOOKED
            and b.key not in settled
            and _location_of(b.room)
            # Started bookings are left alone, and so are ones ending past midnight.
            and datetime.fromisoformat(f"{b.date} {b.start}") > now
            and b.start < b.end
        ),
        key=place,
    )
    notes = []
    for (date_iso, location), group in groupby(pending, key=place):
        day = date.fromisoformat(date_iso)
        try:
            spaces, payloads = await _fetch(day, [location], transport)
        except BookingError as e:
            notes.append(
                f"Library bookings on {date_iso} were not checked against LibCal: {e}"
            )
            continue
        by_name = {space.name: space for space in spaces}
        for booking in group:
            space = by_name.get(booking.room)
            if space and free_rooms(
                [space],
                payloads[0]["slots"],
                day,
                time.fromisoformat(booking.start),
                time.fromisoformat(booking.end),
            ):
                booking.status = CANCELLED
    return notes


async def my_bookings(
    cancel_links: list[str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> tuple[list[Reservation], list[Reservation], list[str]]:
    """Recorded library bookings as (still to come, past or cancelled, notes).

    The record is first brought up to date. Each of `cancel_links` is read and
    settles its bookings exactly, adding live ones the record lacks. The rest
    are compared with the public availability, which can only show that a
    booking's time has been freed.
    """
    now = now or datetime.now()
    bookings = library_record.load()
    before = [(b.key, b.status) for b in bookings]
    notes = []
    settled = set()
    for link in cancel_links or []:
        try:
            linked = await linked_bookings(link, transport)
        except BookingError as e:
            notes.append(f"A cancel link was not checked: {e}")
            continue
        for found in linked:
            settled.add(found.slot.key)
            if found.live:
                library_record.put(bookings, found.slot)
            elif found.slot.ends_at > now:
                for known in bookings:
                    if known.key == found.slot.key:
                        known.status = CANCELLED
    notes += await _mark_freed(bookings, settled, now, transport)
    if [(b.key, b.status) for b in bookings] != before:
        library_record.save(bookings)

    coming = sorted(
        (b for b in bookings if b.status == BOOKED and b.ends_at > now),
        key=lambda b: (b.date, b.start),
    )
    if any(b.key not in settled for b in coming):
        notes.append(STALE_NOTE)
    earlier = sorted(
        (b for b in bookings if b.status == CANCELLED or b.ends_at <= now),
        key=lambda b: (b.date, b.start),
        reverse=True,
    )
    return (
        [_reservation(b, "Confirmed") for b in coming],
        [
            _reservation(b, "Cancelled" if b.status == CANCELLED else "Past")
            for b in earlier
        ],
        notes,
    )
