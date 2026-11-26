"""Geisel and WongAvery Library study rooms on LibCal (https://ucsd.libcal.com).

Room lists and availability are public: no login or browser is needed to search.
"""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import httpx

from study_room.models import BookingError, Room, SearchResult

BASE_URL = "https://ucsd.libcal.com"
_SPACES_URL = f"{BASE_URL}/allspaces"
_GRID_URL = f"{BASE_URL}/spaces/availability/grid"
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


@dataclass(frozen=True)
class Space:
    eid: int  # LibCal item id
    name: str
    capacity: int
    location: str  # key of LOCATION_IDS
    category: str  # LibCal group name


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
        if _js_field(block, "gid") not in STUDY_ROOM_GROUPS:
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
    day = date.fromisoformat(date_iso)
    start = time.fromisoformat(start_time)
    end = time.fromisoformat(end_time)
    if end <= start:
        raise BookingError("End time must be after start time.")
    if any(t.minute % 30 or t.second for t in (start, end)):
        return SearchResult(rooms=[], notes=[UNALIGNED_NOTE])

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
        slots = [slot for payload in payloads for slot in payload["slots"]]
        rooms = free_rooms(spaces, slots, day, start, end)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        detail = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise BookingError(f"Library room search failed: {detail}") from e

    past_window = any(p.get("windowEnd") and not p["slots"] for p in payloads)
    return SearchResult(rooms=rooms, notes=[WINDOW_NOTE] if past_window else [])
