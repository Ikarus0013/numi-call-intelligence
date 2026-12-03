"""app/api/calendar_control.py — Calendar auto-join control plane (NUM-1254).

The user-facing CRUD the auto-join surface (NUM-1252, ``CalendarAutoJoin.tsx``)
calls once a calendar is connected. NUM-1248 shipped the OAuth *connect* flow,
NUM-1249 the sync, NUM-1250 the rule model, NUM-1251 the poller — but nothing let
a user *read their connection*, *arm the master toggle*, or *override a single
meeting* from the UI. Without ``PUT /calendar/rules`` the ``auto_join_enabled``
column (server default FALSE) can never be flipped on, so the flagship never
fires even with the poller running. This module closes that gap.

    GET    /calendar/status               -> {connected, provider, email, connected_at}
    GET    /calendar/rules                 -> {enabled, scope}
    PUT    /calendar/rules                 -> persist {enabled, scope}; reject bad scope
    GET    /calendar/events                -> {events: [UpcomingEvent view...]}
    PUT    /calendar/events/{event_id}     -> upsert a per-event join/skip decision
    DELETE /calendar/connection            -> revoke at Google + delete the row (NUM-1261)

All are workspace-scoped behind ``get_principal`` (NUM-457 guard is
satisfied by the explicit ``workspace_id`` filter on every query) and gated by
the same ``GOOGLE_CALENDAR_CONNECT_ENABLED`` flag as the connect flow — 404 when
off, so the FE degrades to its honest preview state.

We never read meeting *content* here: ``/calendar/events`` reads calendar
metadata (title, time, the join link, attendee emails) through Google's API, the
same read the connect card discloses. The audio/transcript/summary stay on the
EU stack (NUM-1040 accuracy gate).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import crypto
from app.core import rate_limit as rl
from app.core.auth import Principal, get_principal
from app.core.config import settings
from app.core.database import get_db
from app.models.bot_invite import BotInvite
from app.models.calendar_event_decision import CalendarEventDecision
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.services.calendar.dispatcher import (
    rule_event_from_raw,
    workspace_trusted_domains,
)
from app.services.calendar.sync import (
    CalendarSyncError,
    fetch_window_raw,
    normalize_event,
)
from app.services.calendar_autojoin import (
    AutoJoinRules,
    AutoJoinScope,
    EventDecision,
    should_join,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/calendar", tags=["calendar-control"])

_PROVIDER = "google"

# Google's OAuth revocation endpoint. Accepts either an access or a refresh
# token; revoking the refresh token invalidates the whole grant.
_GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_HTTP_TIMEOUT = 10.0

# NUM-1338: a per-connection ceiling on stored per-event overrides. Google's own
# per-calendar event count is the natural bound; 2,000 is generous for any real
# calendar while stopping a single tenant from flooding calendar_event_decisions
# to OOM the shared poller (see dispatcher._OVERRIDES_LOAD_CAP, kept in step).
_MAX_DECISIONS_PER_CONNECTION = 2000
# The override map loaded per /calendar/events call is bounded to the same cap so
# a flooded tenant cannot balloon a request handler's memory either.
_OVERRIDES_LOAD_CAP = _MAX_DECISIONS_PER_CONNECTION


def _to_429(exc: rl.RateLimitExceeded) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests — please try again later.",
        headers={"Retry-After": str(exc.retry_after)},
    )


def _flag_guard() -> None:
    """404 when the connect surface is disabled or the OAuth client is unset.

    Identical gate to :func:`app.api.auth_google_calendar._flag_guard` — the
    control plane rides the same flag as the connect flow (NUM-1254 done-when),
    so a user can never reach rules/events for a feature whose connect button is
    hidden.
    """
    if not (
        settings.google_calendar_connect_enabled
        and settings.google_client_id
        and settings.google_client_secret
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")


def _connection(
    db: Session, principal: Principal
) -> GoogleCalendarConnection | None:
    """The caller's own calendar connection, or None. Workspace-scoped."""
    return (
        db.query(GoogleCalendarConnection)
        .filter(
            GoogleCalendarConnection.workspace_id == principal.workspace_id,
            GoogleCalendarConnection.user_id == principal.user_id,
            GoogleCalendarConnection.provider == _PROVIDER,
        )
        .first()
    )


def _require_connection(
    db: Session, principal: Principal
) -> GoogleCalendarConnection:
    """The connection or a 404 — rules/events are meaningless without one."""
    conn = _connection(db, principal)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No calendar is connected.",
        )
    return conn


def _rules_of(connection: GoogleCalendarConnection) -> AutoJoinRules:
    """Read the stored rule config, never widening on an unknown scope."""
    try:
        scope = AutoJoinScope(connection.auto_join_scope)
    except ValueError:
        # A stored scope we don't recognize must never silently become "all".
        scope = AutoJoinScope.ONLY_OWNED
    return AutoJoinRules(enabled=bool(connection.auto_join_enabled), scope=scope)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


class CalendarStatusResponse(BaseModel):
    connected: bool
    provider: str | None
    email: str | None
    connected_at: datetime | None


@router.get("/status", response_model=CalendarStatusResponse)
def calendar_status(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> CalendarStatusResponse:
    """Whether this user has a live Google Calendar connection."""
    conn = _connection(db, principal)
    if conn is None or conn.status != "connected":
        # A revoked/errored connection is not usable — report it as not connected
        # so the FE prompts a reconnect rather than showing stale controls.
        return CalendarStatusResponse(
            connected=False, provider=None, email=None, connected_at=None
        )
    # We don't persist the Google account's own address (the connect flow
    # discards the id_token), so we surface the connection owner's login email as
    # the best-effort account identity. In the pilot the two are the same person.
    user = db.query(User).filter(User.id == principal.user_id).first()
    return CalendarStatusResponse(
        connected=True,
        provider=conn.provider,
        email=user.email if user else None,
        connected_at=conn.created_at,
    )


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


class CalendarRulesResponse(BaseModel):
    enabled: bool
    scope: AutoJoinScope


class CalendarRulesUpdate(BaseModel):
    # ``scope: AutoJoinScope`` makes Pydantic reject anything outside
    # {all, only_external, only_owned, only_with_video_link} with a 422 — the
    # "reject scope outside the set" requirement, enforced at the edge.
    enabled: bool
    scope: AutoJoinScope


@router.get("/rules", response_model=CalendarRulesResponse)
def get_calendar_rules(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> CalendarRulesResponse:
    """The auto-join master toggle + scope for this user's connection."""
    conn = _require_connection(db, principal)
    rules = _rules_of(conn)
    return CalendarRulesResponse(enabled=rules.enabled, scope=rules.scope)


@router.put("/rules", response_model=CalendarRulesResponse)
def put_calendar_rules(
    body: CalendarRulesUpdate,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> CalendarRulesResponse:
    """Arm/disarm auto-join and set its scope. This is the toggle that makes the
    flagship reachable from the UI at all (auto_join_enabled defaults FALSE)."""
    conn = _require_connection(db, principal)
    conn.auto_join_enabled = body.enabled
    conn.auto_join_scope = body.scope.value
    db.commit()
    return CalendarRulesResponse(enabled=body.enabled, scope=body.scope)


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


class UpcomingEventView(BaseModel):
    id: str
    title: str | None
    start: datetime | None
    end: datetime | None
    is_external: bool
    is_owned: bool
    has_meet_link: bool
    join: bool


class UpcomingEventsResponse(BaseModel):
    events: list[UpcomingEventView]


def _overrides_of(
    db: Session, connection: GoogleCalendarConnection
) -> dict[str, str]:
    rows = (
        db.query(CalendarEventDecision)
        .filter(
            CalendarEventDecision.workspace_id == connection.workspace_id,
            CalendarEventDecision.connection_id == connection.id,
        )
        .limit(_OVERRIDES_LOAD_CAP)
        .all()
    )
    return {r.google_event_id: r.decision for r in rows}


@router.get("/events", response_model=UpcomingEventsResponse)
def get_calendar_events(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> UpcomingEventsResponse:
    """The connection's upcoming window, annotated with the effective join call.

    ``join`` is ``should_join`` under the current rules + per-event overrides, so
    the FE toggle shows exactly what will happen: while the master toggle is off
    every row reads "skip" (nothing auto-joins), which is the honest state.

    A cursor-free window read (:func:`fetch_window_raw`), NOT ``sync_connection``:
    an incremental sync returns only *changed* events, which is wrong for a
    "show my upcoming meetings" list that must be complete every call.
    """
    # NUM-1338: per-user bucket so one account cannot fan out unbounded reads,
    # each of which can pin an anyio threadpool slot for the full Google fetch.
    try:
        rl.check_calendar_events(str(principal.user_id))
    except rl.RateLimitExceeded as exc:
        raise _to_429(exc) from exc

    conn = _require_connection(db, principal)

    # NUM-1338: release the pooled DB connection BEFORE the outbound Google call.
    # fetch_window_raw does a token refresh plus up to _MAX_PAGES paged events.list
    # calls (~400s worst case); holding the SELECT's transaction open across it
    # pins one of the pool's connections for that whole window and, under a burst,
    # starves every other route on pool checkout. commit() ends the transaction
    # and returns the connection to the pool; expire_on_commit=False keeps conn's
    # attributes (refresh_token_ciphertext, workspace_id, ...) loaded so the Google
    # call and the re-query below need no reload while it is checked out.
    db.commit()

    try:
        raw_events = fetch_window_raw(conn)
    except CalendarSyncError as exc:
        # A revoked grant is terminal for this connection — flip its status so
        # /status next reports disconnected. Transient errors just yield an empty
        # window; we never fabricate meetings (NUM-1040). This re-acquires a
        # connection only briefly to persist the status flip.
        if exc.revoked:
            conn.status = "revoked"
            # Dead/undecryptable token — drop it (NUM-1340 item 5).
            conn.refresh_token_ciphertext = None
            db.commit()
        else:
            logger.warning("calendar events window read failed: %s", exc)
        return UpcomingEventsResponse(events=[])

    rules = _rules_of(conn)
    # Re-query overrides now that the Google call is done; this re-acquires a
    # pooled connection for the short read only.
    overrides = _overrides_of(db, conn)
    # Same trust input the dispatcher uses, so this list's ``join`` column is the
    # decision that will actually be taken and not an optimistic preview.
    trusted_domains = workspace_trusted_domains(db, conn.workspace_id)

    views: list[UpcomingEventView] = []
    for raw in raw_events:
        norm = normalize_event(raw)
        if norm is None or norm.is_cancelled:
            continue
        rule_ev = rule_event_from_raw(raw, trusted_domains)
        views.append(
            UpcomingEventView(
                id=norm.google_event_id,
                title=norm.title,
                start=norm.start,
                end=norm.end,
                is_external=rule_ev.has_external_attendee,
                is_owned=rule_ev.is_self_organizer,
                has_meet_link=norm.video_link is not None,
                join=should_join(rule_ev, rules, overrides),
            )
        )

    # Earliest first; undated rows (malformed / all-day) sort last.
    views.sort(key=lambda v: (v.start is None, v.start or datetime.max))
    return UpcomingEventsResponse(events=views)


class EventDecisionUpdate(BaseModel):
    join: bool


class EventDecisionResponse(BaseModel):
    google_event_id: str
    join: bool


@router.put("/events/{google_event_id}", response_model=EventDecisionResponse)
def put_event_decision(
    # NUM-1338: bound the path segment so an unconstrained id cannot be written
    # into the unconstrained VARCHAR. Google event ids are short; 1024 is slack.
    google_event_id: Annotated[str, Path(max_length=1024)],
    body: EventDecisionUpdate,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> EventDecisionResponse:
    """Override the rule for one meeting: upsert its join/skip decision.

    Keyed ``(connection_id, google_event_id)`` — one decision per event, updated
    in place on a re-toggle (matches the model's unique constraint)."""
    conn = _require_connection(db, principal)
    decision = EventDecision.JOIN.value if body.join else EventDecision.SKIP.value

    existing = (
        db.query(CalendarEventDecision)
        .filter(
            CalendarEventDecision.workspace_id == conn.workspace_id,
            CalendarEventDecision.connection_id == conn.id,
            CalendarEventDecision.google_event_id == google_event_id,
        )
        .first()
    )
    if existing is None:
        # NUM-1338: cap the number of override rows one connection can create.
        # Without this, a caller can POST unbounded distinct google_event_ids
        # (the unique constraint only dedups identical ids) and flood the shared
        # table. The count is only paid on inserts of a *new* id; re-toggling an
        # existing event falls through to the update path below.
        row_count = (
            db.query(CalendarEventDecision)
            .filter(
                CalendarEventDecision.workspace_id == conn.workspace_id,
                CalendarEventDecision.connection_id == conn.id,
            )
            .count()
        )
        if row_count >= _MAX_DECISIONS_PER_CONNECTION:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Per-event override limit reached for this calendar. "
                    "Remove some overrides before adding more."
                ),
            )
        db.add(
            CalendarEventDecision(
                id=uuid.uuid4(),
                workspace_id=conn.workspace_id,
                connection_id=conn.id,
                google_event_id=google_event_id,
                decision=decision,
            )
        )
    else:
        existing.decision = decision

    db.commit()
    return EventDecisionResponse(google_event_id=google_event_id, join=body.join)


# ---------------------------------------------------------------------------
# Disconnect (NUM-1261)
# ---------------------------------------------------------------------------


def _revoke_at_google(refresh_token: str) -> None:
    """Best-effort revoke of the OAuth grant at Google. Never raises.

    A failed revoke must not block the local disconnect: the user asked to
    disconnect, so we always delete our stored credential. Leaving a dangling
    grant at Google is the lesser evil versus refusing to disconnect — and the
    user can still revoke manually at myaccount.google.com/permissions. We log
    non-success at INFO (not WARNING): a revoke that 400s because the grant was
    already revoked is an expected, benign path.
    """
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
            resp = client.post(
                _GOOGLE_REVOKE_URL,
                data={"token": refresh_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code != 200:
            logger.info(
                "calendar revoke non-200 (disconnecting anyway): %s",
                resp.status_code,
            )
    except httpx.RequestError as exc:
        logger.info("calendar revoke transport error (disconnecting anyway): %s", exc)


class CalendarDisconnectResponse(BaseModel):
    disconnected: bool


@router.delete("/connection", response_model=CalendarDisconnectResponse)
def delete_calendar_connection(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> CalendarDisconnectResponse:
    """Disconnect this user's Google Calendar: revoke the grant at Google
    (best-effort), then delete the stored connection row.

    Deleting the row cascade-deletes its per-event overrides
    (``CalendarEventDecision.connection_id`` is ``ondelete=CASCADE``) and its
    attendee-name pool (``CalendarEventAttendee.connection_id`` CASCADE). This is
    the control our published privacy policy promises ("disconnect the
    integration in Numi settings", PR #432).

    NUM-1340: BotInvite has no FK to the connection, so calendar-derived event
    *titles* it stored do NOT cascade. We null them here so disconnect really
    clears the calendar-derived personal data the UI says it clears (DPA-relevant
    for a sovereignty product). Only invites this user's auto-join created (they
    carry a google_event_id) are touched; manually-invited bots keep their title.

    Idempotent: a caller with no live connection still gets ``200
    {disconnected: true}`` so the UI reaches the disconnected state on a
    double-click or a race with a background revoke.
    """
    conn = _connection(db, principal)
    if conn is None:
        return CalendarDisconnectResponse(disconnected=True)

    # Best-effort revoke before we drop our copy. Only attempt it when we can
    # actually recover the plaintext token; a bad/undecryptable ciphertext just
    # means we skip the Google call and still delete locally.
    if crypto.is_configured():
        refresh_token: str | None = None
        try:
            refresh_token = crypto.decrypt(conn.refresh_token_ciphertext)
        except Exception:  # noqa: BLE001 — never let a bad token block disconnect
            logger.info("calendar disconnect: refresh token undecryptable; skipping revoke")
        if refresh_token:
            _revoke_at_google(refresh_token)

    # Null the calendar-derived titles this connection's auto-join stored on
    # BotInvite rows (no FK => no cascade). NUM-1340.
    db.query(BotInvite).filter(
        BotInvite.workspace_id == conn.workspace_id,
        BotInvite.created_by_user_id == conn.user_id,
        BotInvite.google_event_id.isnot(None),
        BotInvite.title.isnot(None),
    ).update({BotInvite.title: None}, synchronize_session=False)

    db.delete(conn)
    db.commit()
    return CalendarDisconnectResponse(disconnected=True)
