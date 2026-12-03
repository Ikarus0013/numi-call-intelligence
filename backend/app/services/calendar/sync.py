"""Google Calendar sync service (NUM-1249, calendar auto-join — parent NUM-1245).

For a connected user, pull upcoming events cheaply and normalize them to an
internal shape the NUM-1251 dispatcher can act on. The core is
:func:`sync_connection`:

  1. Decrypt the stored refresh token and mint a short-lived access token
     (``oauth2.googleapis.com/token``, ``grant_type=refresh_token``).
  2. Pull events with an **incremental** ``events.list`` using the connection's
     stored ``syncToken`` — only what changed since last sync. On the first sync
     (or when Google invalidates the token with ``410 Gone``) fall back to a
     bounded **time-window** list (``timeMin=now``, ``timeMax=now+horizon``) and
     capture a fresh ``nextSyncToken`` for next time.
  3. Extract the join link + platform per event (:mod:`meeting_link`, which
     mirrors the orchestrator's Meet/Teams detection).
  4. Persist the advanced ``sync_token`` / ``last_synced_at`` on the connection.

Polling for the trial. The ``events.watch`` push-webhook path is a later seam:
:func:`sync_connection` is stateless per call and keyed only off the stored
cursor, so a webhook handler can drive the exact same function.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.crypto import CalendarTokenDecryptError
from app.core.config import settings
from app.core.scope import with_unscoped
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.services.calendar.meeting_link import extract_meeting_link

logger = logging.getLogger(__name__)

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
# We only read the user's own primary calendar (calendar.events.readonly).
_GOOGLE_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"

_HTTP_TIMEOUT = 10.0
_PAGE_SIZE = 250
# Backstop against a pathological paginating response looping forever.
_MAX_PAGES = 40
# How far ahead a first/full sync looks. Auto-join only cares about the near
# future; a tight window keeps the initial pull cheap and the syncToken small.
_DEFAULT_HORIZON_DAYS = 14


class CalendarSyncError(RuntimeError):
    """A sync failed. ``revoked`` is True when Google rejected the refresh token
    itself (``invalid_grant``) — the connection can no longer be used and its
    status has been moved to ``revoked``; the user must reconnect."""

    def __init__(self, message: str, *, revoked: bool = False):
        super().__init__(message)
        self.revoked = revoked


@dataclass
class UpcomingEvent:
    """Normalized upcoming event — the internal shape the dispatcher consumes.

    ``platform`` / ``native_meeting_id`` are set only when the event carries a
    join link we actually route (Meet or Teams). ``attendees`` is the list of
    attendee emails so a later step can flag externals (domain != organizer's).
    ``is_cancelled`` marks a deletion surfaced by an incremental sync so a
    scheduled join can be withdrawn.
    """

    google_event_id: str
    title: str | None
    start: datetime | None
    end: datetime | None
    organizer: str | None
    attendees: list[str]
    video_link: str | None
    platform: str | None
    native_meeting_id: str | None
    passcode: str | None
    is_cancelled: bool = False


@dataclass
class CalendarSyncResult:
    """Outcome of one :func:`sync_connection` call."""

    events: list[UpcomingEvent]
    next_sync_token: str | None
    # True when this run did a full time-window pull (first sync, or a syncToken
    # that Google invalidated with 410 forcing a from-scratch resync).
    full_resync: bool = False
    fetched_count: int = 0


# --- Google API calls (sync httpx.Client; monkeypatchable in tests) ----------


def _refresh_access_token(client: httpx.Client, refresh_token: str) -> str:
    """Exchange the stored refresh token for a fresh access token.

    Raises :class:`CalendarSyncError` (``revoked=True`` on ``invalid_grant``).
    """
    try:
        resp = client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    except httpx.RequestError as exc:
        raise CalendarSyncError(f"token refresh transport error: {exc}") from exc

    if resp.status_code == 200:
        access_token = resp.json().get("access_token")
        if not access_token:
            raise CalendarSyncError("token refresh returned no access_token")
        return access_token

    # A revoked/expired grant comes back 400 with error=invalid_grant. That is
    # terminal for this connection — surface it as revoked, not a transient error.
    revoked = False
    try:
        revoked = resp.json().get("error") == "invalid_grant"
    except ValueError:
        pass
    raise CalendarSyncError(
        f"token refresh failed: HTTP {resp.status_code}", revoked=revoked
    )


def _events_page(
    client: httpx.Client, access_token: str, params: dict
) -> httpx.Response:
    return client.get(
        _GOOGLE_EVENTS_URL,
        params=params,
        headers={"Authorization": f"Bearer {access_token}"},
    )


def _list_events(
    client: httpx.Client,
    access_token: str,
    *,
    sync_token: str | None,
    time_min: datetime,
    time_max: datetime,
) -> tuple[list[dict], str | None, bool]:
    """Page through ``events.list`` and return ``(items, next_sync_token, full)``.

    Incremental when ``sync_token`` is set (only changed events; ``showDeleted``
    so cancellations arrive). On ``410 Gone`` the token is stale: we drop it and
    restart from scratch as a bounded time-window sync (``full=True``). A full
    sync is what mints the ``nextSyncToken`` returned on its last page.

    ``syncToken`` cannot be combined with ``timeMin``/``timeMax``/``orderBy``
    (Google rejects it), so those are set only on the full-sync branch.
    """
    items: list[dict] = []
    next_sync_token: str | None = None
    full = sync_token is None
    page_token: str | None = None
    pages = 0

    while True:
        pages += 1
        if pages > _MAX_PAGES:
            raise CalendarSyncError(
                f"events.list exceeded {_MAX_PAGES} pages; aborting to avoid a loop"
            )

        params: dict[str, str] = {
            "singleEvents": "true",
            "maxResults": str(_PAGE_SIZE),
        }
        if sync_token:
            params["syncToken"] = sync_token
            params["showDeleted"] = "true"
        else:
            params["timeMin"] = _rfc3339(time_min)
            params["timeMax"] = _rfc3339(time_max)
            params["orderBy"] = "startTime"
        if page_token:
            params["pageToken"] = page_token

        resp = _events_page(client, access_token, params)

        if resp.status_code == 410 and sync_token:
            # Stale sync token — Google wants a full resync. Reset and restart.
            logger.info("calendar syncToken invalidated (410); doing a full resync")
            sync_token = None
            page_token = None
            full = True
            items = []
            pages = 0
            continue

        if resp.status_code != 200:
            raise CalendarSyncError(f"events.list failed: HTTP {resp.status_code}")

        body = resp.json()
        items.extend(body.get("items") or [])
        page_token = body.get("nextPageToken")
        if not page_token:
            next_sync_token = body.get("nextSyncToken")
            break

    return items, next_sync_token, full


# --- normalization -----------------------------------------------------------


def _rfc3339(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_dt(node: dict | None) -> datetime | None:
    """Parse a Google event ``start``/``end`` node (``dateTime`` or all-day ``date``)."""
    if not isinstance(node, dict):
        return None
    raw = node.get("dateTime") or node.get("date")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        # All-day (``date``) values have no time/zone — anchor to UTC midnight.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _attendee_emails(event: dict) -> list[str]:
    emails: list[str] = []
    for att in event.get("attendees") or []:
        if isinstance(att, dict) and att.get("email"):
            emails.append(att["email"])
    return emails


def _normalize(event: dict) -> UpcomingEvent | None:
    """Normalize one raw Google event. Returns ``None`` for a malformed row with
    no id."""
    event_id = event.get("id")
    if not event_id:
        return None

    # An incremental sync surfaces deletions as status=cancelled (often id-only).
    if event.get("status") == "cancelled":
        return UpcomingEvent(
            google_event_id=event_id,
            title=None,
            start=_parse_dt(event.get("start")),
            end=_parse_dt(event.get("end")),
            organizer=None,
            attendees=[],
            video_link=None,
            platform=None,
            native_meeting_id=None,
            passcode=None,
            is_cancelled=True,
        )

    link = extract_meeting_link(event)
    organizer = (event.get("organizer") or {}).get("email")
    return UpcomingEvent(
        google_event_id=event_id,
        title=event.get("summary"),
        start=_parse_dt(event.get("start")),
        end=_parse_dt(event.get("end")),
        organizer=organizer,
        attendees=_attendee_emails(event),
        video_link=link.video_link,
        platform=link.platform,
        native_meeting_id=link.native_meeting_id,
        passcode=link.passcode,
    )


# --- entry points ------------------------------------------------------------


def sync_connection(
    db: Session,
    connection: GoogleCalendarConnection,
    *,
    now: datetime | None = None,
    horizon_days: int = _DEFAULT_HORIZON_DAYS,
) -> CalendarSyncResult:
    """Sync one connection's upcoming events and advance its stored cursor.

    Refreshes the access token from the encrypted refresh token, pulls events
    (incremental when a ``sync_token`` is stored, else a time-window full sync),
    normalizes them, and persists the new ``sync_token`` + ``last_synced_at`` on
    ``connection``. Returns the normalized events plus the new cursor.

    Raises :class:`CalendarSyncError`; on a revoked grant the connection's status
    is moved to ``revoked`` and committed before the error propagates.
    """
    now = now or datetime.now(timezone.utc)

    if not crypto.is_configured():
        raise CalendarSyncError(
            "calendar token encryption key is not configured in this environment"
        )

    if not connection.refresh_token_ciphertext:
        # Already nulled by a prior revoke — nothing to replay.
        raise CalendarSyncError("no stored refresh token", revoked=True)
    try:
        refresh_token = crypto.decrypt(connection.refresh_token_ciphertext)
    except CalendarTokenDecryptError as exc:
        # Key rotated without retaining the previous key (or ciphertext corrupted):
        # the stored token is unrecoverable. Flip to revoked so the UI prompts a
        # reconnect instead of GET /calendar/events 500ing, and drop the dead
        # secret (NUM-1340 items 3 + 5).
        connection.status = "revoked"
        connection.refresh_token_ciphertext = None
        connection.updated_at = now
        db.commit()
        raise CalendarSyncError(
            "calendar refresh token could not be decrypted (encryption key "
            "rotated?)",
            revoked=True,
        ) from exc
    time_min = now
    time_max = now + timedelta(days=horizon_days)

    with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
        try:
            access_token = _refresh_access_token(client, refresh_token)
        except CalendarSyncError as exc:
            if exc.revoked:
                connection.status = "revoked"
                # Dead at Google — no reason to retain the token (NUM-1340 item 5).
                connection.refresh_token_ciphertext = None
                connection.updated_at = now
                db.commit()
            raise

        items, next_sync_token, full = _list_events(
            client,
            access_token,
            sync_token=connection.sync_token,
            time_min=time_min,
            time_max=time_max,
        )

    events = [ev for ev in (_normalize(raw) for raw in items) if ev is not None]

    # Only advance the cursor when Google actually handed one back (it appears on
    # the last page of a completed sync). Never clobber a good stored token with
    # None on a mid-pagination or unexpected response.
    if next_sync_token:
        connection.sync_token = next_sync_token
    connection.last_synced_at = now
    connection.status = "connected"
    connection.updated_at = now
    db.commit()

    return CalendarSyncResult(
        events=events,
        next_sync_token=next_sync_token or connection.sync_token,
        full_resync=full,
        fetched_count=len(items),
    )


def fetch_window_raw(
    connection: GoogleCalendarConnection,
    *,
    now: datetime | None = None,
    horizon_days: int = _DEFAULT_HORIZON_DAYS,
) -> list[dict]:
    """Read the connection's upcoming events for the poller — cursor-free.

    Unlike :func:`sync_connection`, this is **read-only**: it neither reads nor
    advances the stored ``sync_token``. The NUM-1251 dispatcher polls every N
    seconds and needs the *full* current window every tick — an incremental sync
    returns only events that *changed* since the last cursor, so a stable event
    that simply crossed into the lead window would never reappear and would be
    missed. So we always do the bounded time-window ``events.list``
    (``timeMin=now``, ``timeMax=now+horizon``) and hand back the raw Google event
    dicts. Raw (not :class:`UpcomingEvent`) because the rule layer needs
    per-attendee ``self``/``responseStatus`` that the normalized shape drops.

    Raises :class:`CalendarSyncError`; on a revoked grant ``exc.revoked`` is True
    (the caller decides whether to flip the connection to ``revoked`` — this
    read-only helper does not mutate the row).
    """
    now = now or datetime.now(timezone.utc)

    if not crypto.is_configured():
        raise CalendarSyncError(
            "calendar token encryption key is not configured in this environment"
        )

    if not connection.refresh_token_ciphertext:
        raise CalendarSyncError("no stored refresh token", revoked=True)
    try:
        refresh_token = crypto.decrypt(connection.refresh_token_ciphertext)
    except CalendarTokenDecryptError as exc:
        # Read-only helper — surface an undecryptable token as a revoked grant and
        # let the caller flip the row (dispatcher / calendar_control). NUM-1340.
        raise CalendarSyncError(
            "calendar refresh token could not be decrypted (encryption key "
            "rotated?)",
            revoked=True,
        ) from exc
    with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
        access_token = _refresh_access_token(client, refresh_token)
        items, _next_token, _full = _list_events(
            client,
            access_token,
            sync_token=None,
            time_min=now,
            time_max=now + timedelta(days=horizon_days),
        )
    return items


def normalize_event(raw: dict) -> UpcomingEvent | None:
    """Public wrapper over the internal normalizer so the dispatcher can turn a
    raw Google event (from :func:`fetch_window_raw`) into the join-relevant
    :class:`UpcomingEvent` without reaching into a private helper."""
    return _normalize(raw)


def load_active_connections(
    db: Session, *, provider: str = "google"
) -> list[GoogleCalendarConnection]:
    """Load every connected calendar connection across all workspaces.

    The poller (and, later, a webhook fan-out) iterates these and calls
    :func:`sync_connection` per row. This is a background job with no single
    workspace context, so it runs inside :func:`with_unscoped` — the call site is
    registered in ``app/core/scope_allowlist.txt``.
    """
    with with_unscoped():
        return (
            db.query(GoogleCalendarConnection)
            .filter(
                GoogleCalendarConnection.provider == provider,
                GoogleCalendarConnection.status == "connected",
            )
            .all()
        )
