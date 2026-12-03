"""Google Calendar sync (NUM-1249, calendar auto-join — parent NUM-1245).

Reads *when* a connected user's next meeting starts and *how* to join it, so the
NUM-1251 dispatcher can auto-send the bot. This package owns only the read side:

* :mod:`meeting_link` — turn a calendar event into (video link, platform,
  native_meeting_id, passcode), mirroring the Vexa orchestrator's URL detection.
* :mod:`sync` — refresh the stored OAuth token and pull upcoming events with an
  incremental ``events.list`` (``syncToken``), falling back to a time-window
  list when the token is invalidated.
"""

from app.services.calendar.meeting_link import (
    UpcomingEventLink,
    detect_platform,
    extract_meeting_link,
    parse_meeting,
)
from app.services.calendar.sync import (
    CalendarSyncError,
    CalendarSyncResult,
    UpcomingEvent,
    fetch_window_raw,
    load_active_connections,
    normalize_event,
    sync_connection,
)
from app.services.calendar.dispatcher import (
    DispatchTickResult,
    HttpOrchestrator,
    OrchestratorError,
    OrchestratorTimeout,
    dispatch_due,
    rule_event_from_raw,
)

__all__ = [
    "UpcomingEventLink",
    "detect_platform",
    "extract_meeting_link",
    "parse_meeting",
    "CalendarSyncError",
    "CalendarSyncResult",
    "UpcomingEvent",
    "fetch_window_raw",
    "load_active_connections",
    "normalize_event",
    "sync_connection",
    "DispatchTickResult",
    "HttpOrchestrator",
    "OrchestratorError",
    "OrchestratorTimeout",
    "dispatch_due",
    "rule_event_from_raw",
]
