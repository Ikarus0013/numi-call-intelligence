"""Auto-join dispatcher (NUM-1251, calendar auto-join — parent NUM-1245).

The greenfield scheduler tick. One call to :func:`dispatch_due` does, for every
connected calendar, exactly what the standalone poller needs each interval:

  1. list the connection's upcoming events (cursor-free window read);
  2. evaluate the auto-join rules (NUM-1250) against each;
  3. for an approved event with a routable video link whose start is inside the
     lead window, dispatch **one** bot through the same orchestrator the human
     "invite Numi" path uses (NUM-1121) — but non-interactively, with the
     workspace/user taken from the connection instead of a live JWT;
  4. record a ``BotInvite`` row so the existing status UI keeps working and so a
     later tick dedups on ``google_event_id`` and never double-dispatches. The
     row is RESERVED (committed) before the spawn and finished after it, so a
     failed post-spawn commit can't lose the dedup key; a UNIQUE partial index
     on ``(workspace_id, google_event_id)`` makes the race fail closed
     (NUM-1255);
  5. back off entirely when a human is already recording that workspace locally
     (NUM-1104 local recorder wins).

Each connection and each event runs inside its own guard: an unexpected failure
(a bad commit, a poison event) is logged with its id and isolated, never
aborting the cross-tenant tick and starving other tenants' auto-join (NUM-1255).

Consent + honesty invariants inherited from the layers below:

* The master toggle and scope live in :mod:`app.services.calendar_autojoin`
  (``should_join``); this module never second-guesses them. Toggle off => nothing
  dispatches. A declined event is never joined.
* Only Meet/Teams links the orchestrator actually routes are dispatched
  (``UpcomingEvent.platform`` set); an unknown host is never faked into a join.

Cross-workspace by nature (it fans out over every tenant's connections), so the
whole tick runs inside :func:`app.core.scope.with_unscoped` and this module is
registered in ``app/core/scope_allowlist.txt``. Every read still carries an
explicit ``workspace_id`` filter — the bypass is for the guard, not a licence to
query unscoped.
"""

from __future__ import annotations

import logging
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.calendar_event_decision import CalendarEventDecision
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.local_recorder_session import LocalRecorderSession
from app.services.calendar.attendee_pool import (
    attendee_pool_from_raw,
    persist_attendee_pool,
)
from app.services.calendar.meeting_link import extract_meeting_link
from app.services.calendar.sync import (
    CalendarSyncError,
    UpcomingEvent,
    fetch_window_raw,
    load_active_connections,
    normalize_event,
)
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services.calendar_autojoin import (
    AutoJoinRules,
    AutoJoinScope,
    CalendarAttendee,
    CalendarEvent,
    should_join,
    trusted_domains_from_emails,
)

logger = logging.getLogger(__name__)

# How close to a meeting's start we dispatch. The event fires at start-1min by
# default so the bot is in the lobby as the meeting opens (configurable).
_DEFAULT_LEAD = timedelta(minutes=1)
# How far ahead the window read looks. Same 14-day horizon the sync uses.
_DEFAULT_HORIZON_DAYS = 14
# When an event carries no end time, assume this length so a long-running event
# that already started is still considered "live" (joinable), not past.
_DEFAULT_MEETING_LEN = timedelta(hours=1)
# A local-recorder session whose last heartbeat is older than this is treated as
# dead (the tab closed without a clean end) and no longer suppresses auto-join.
_RECORDER_STALENESS = timedelta(seconds=90)
_HTTP_TIMEOUT = 8.0

# NUM-1340: a connection whose token refresh keeps failing NON-terminally (403
# Calendar-API-disabled / Workspace admin block, 429, 5xx, transport) is backed
# off and, after this many consecutive failures, flipped to status="error" so it
# drops out of the poll set entirely. Before this it stayed "connected" and the
# 30s poller retried forever (~2,880 refresh POSTs/day) against the one shared
# GOOGLE_CLIENT_ID, so a single tenant's misconfig degraded every tenant's quota.
# invalid_grant stays a separate, immediate terminal "revoked" (handled below).
_MAX_SYNC_FAILURES = 5
# The nth consecutive failure defers the next attempt by
# min(_BACKOFF_BASE * 2**(n-1), _BACKOFF_CAP).
_BACKOFF_BASE = timedelta(minutes=1)
_BACKOFF_CAP = timedelta(hours=1)


def _backoff_delay(failure_count: int) -> timedelta:
    """Exponential backoff for the ``failure_count``-th consecutive sync failure."""
    exp = min(max(failure_count - 1, 0), 20)  # cap the shift so it can't overflow
    return min(_BACKOFF_BASE * (2**exp), _BACKOFF_CAP)


# --- orchestrator client -----------------------------------------------------


class Orchestrator(Protocol):
    """The one call the dispatcher needs: spawn a bot, return the session dict."""

    def start(
        self,
        *,
        meeting_url: str,
        platform: str,
        native_meeting_id: str,
        passcode: str,
        capture_nonce: str,
    ) -> dict:
        ...


class OrchestratorError(RuntimeError):
    """The orchestrator was unreachable or returned an unusable response."""


class OrchestratorTimeout(OrchestratorError):
    """The client timed out waiting for ``POST /sessions`` — an INDETERMINATE
    outcome, not a rejection.

    NUM-1341: the orchestrator spawns synchronously and its own Vexa call allows
    up to 30s, well above our 8s client timeout. So a timeout here means the bot
    may well have spawned; we just didn't get the confirmation in time. It must
    therefore be handled differently from a definitive 4xx/5xx rejection: on a
    rejection we drop the dedup reservation so the event stays retryable, but on
    a timeout we KEEP it — a possibly-live bot must never let the next tick
    dispatch a second one into the same meeting. Failing closed toward "at most
    one bot" is the right trade in a product sold on discretion; the worst case
    is one missed join (surfaced by the wedge alert), not two bots in a real
    customer call."""


class HttpOrchestrator:
    """Talks to the NUM-1119 orchestrator over the private network — the same
    ``POST /sessions`` contract ``app/api/bot_invite.py`` uses, minus the JWT
    surface (the poller runs next to the orchestrator on the compute box)."""

    def __init__(self, base_url: str, key: str = "", timeout: float = _HTTP_TIMEOUT):
        self._base = base_url.rstrip("/")
        self._key = key
        self._timeout = timeout

    def _headers(self) -> dict:
        return {"X-Numi-Orchestrator-Key": self._key} if self._key else {}

    def start(
        self,
        *,
        meeting_url: str,
        platform: str,
        native_meeting_id: str,
        passcode: str,
        capture_nonce: str,
    ) -> dict:
        payload = {
            "meeting_url": meeting_url,
            "platform": platform,
            "native_meeting_id": native_meeting_id or "",
            "passcode": passcode or "",
            "capture_nonce": capture_nonce or "",
        }
        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(
                    f"{self._base}/sessions", json=payload, headers=self._headers()
                )
            resp.raise_for_status()
            sess = resp.json().get("session") or {}
        except httpx.TimeoutException as exc:
            # Indeterminate: the spawn may have started server-side. Signalled
            # distinctly so the caller keeps the dedup reservation (NUM-1341).
            raise OrchestratorTimeout(
                f"orchestrator POST /sessions timed out: {exc}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise OrchestratorError(f"orchestrator POST /sessions failed: {exc}") from exc
        if not sess.get("id"):
            raise OrchestratorError("orchestrator returned no session id")
        return sess


# --- outcome reporting -------------------------------------------------------

# The dispositions a single event can reach in one tick. Everything except
# "dispatched" is a no-op this tick, surfaced for observability (the poller logs
# the counts; nothing here is silent).
ACTION_DISPATCHED = "dispatched"
ACTION_DEDUPED = "deduped"  # an invite already exists for this event
ACTION_BACKED_OFF = "backed_off"  # a local recorder is live for this workspace
ACTION_NOT_DUE = "not_due"  # approved, but outside the lead window
ACTION_RULE_SKIP = "rule_skip"  # rules said don't join
ACTION_NOT_ROUTABLE = "not_routable"  # no Meet/Teams link we can dispatch
ACTION_CANCELLED = "cancelled"  # event was cancelled/deleted
ACTION_ERROR = "error"  # orchestrator/dispatch failure


@dataclass
class DispatchOutcome:
    google_event_id: str
    workspace_id: str
    action: str
    detail: str | None = None
    session_id: str | None = None


@dataclass
class DispatchTickResult:
    """What one :func:`dispatch_due` tick did — returned to the internal endpoint
    and logged by the poller."""

    connections: int = 0
    connection_errors: int = 0
    dispatched: int = 0
    # NUM-1341: set when the per-tick wall-clock budget was spent and one or more
    # connections were left unprocessed this tick. Surfaced so the poller can log
    # it (partial tick, not a failure) instead of silently under-dispatching.
    tick_truncated: bool = False
    connections_skipped: int = 0
    outcomes: list[DispatchOutcome] = field(default_factory=list)

    def _add(self, o: DispatchOutcome) -> None:
        self.outcomes.append(o)
        if o.action == ACTION_DISPATCHED:
            self.dispatched += 1

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for o in self.outcomes:
            counts[o.action] = counts.get(o.action, 0) + 1
        return {
            "connections": self.connections,
            "connection_errors": self.connection_errors,
            "dispatched": self.dispatched,
            "tick_truncated": self.tick_truncated,
            "connections_skipped": self.connections_skipped,
            "actions": counts,
        }


# --- raw Google event -> rule input ------------------------------------------


def workspace_trusted_domains(db: Session, workspace_id) -> frozenset[str]:
    """The email domains of this workspace's members, for the NUM-1337 trust gate.

    One query per connection per tick, not per event. Public mailbox providers
    are dropped by :func:`trusted_domains_from_emails` — a gmail.com workspace
    would otherwise trust every gmail organizer on earth.
    """
    rows = (
        db.query(User.email)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .filter(WorkspaceMember.workspace_id == workspace_id)
        .all()
    )
    return trusted_domains_from_emails(email for (email,) in rows)


def rule_event_from_raw(
    raw: dict, trusted_domains: frozenset[str] = frozenset()
) -> CalendarEvent:
    """Bridge a raw Google Calendar event into the pure rule layer's shape.

    ``sync.UpcomingEvent`` deliberately drops per-attendee ``self`` /
    ``responseStatus`` (it only needs emails for display), but ``should_join``
    needs them to resolve owned/external/declined. So the dispatcher reads the
    raw event once for timing/link (via :func:`normalize_event`) and once here
    for the rule fields. ``self_email`` comes from the attendee Google marked
    ``self`` (falling back to a self-organizer), which is exactly the connected
    calendar's own address — no user-table join needed.
    """
    attendees: list[CalendarAttendee] = []
    self_email: str | None = None
    for a in raw.get("attendees") or []:
        if not isinstance(a, dict):
            continue
        email = a.get("email")
        if not email:
            continue
        is_self = bool(a.get("self"))
        attendees.append(
            CalendarAttendee(
                email=email,
                is_self=is_self,
                is_organizer=bool(a.get("organizer")),
                response_status=a.get("responseStatus"),
            )
        )
        if is_self:
            self_email = email

    organizer = raw.get("organizer") or {}
    organizer_email = organizer.get("email") if isinstance(organizer, dict) else None
    if self_email is None and isinstance(organizer, dict) and organizer.get("self"):
        self_email = organizer_email

    link = extract_meeting_link(raw)
    return CalendarEvent(
        google_event_id=str(raw.get("id") or ""),
        self_email=self_email,
        organizer_email=organizer_email,
        attendees=tuple(attendees),
        has_video_link=bool(link.video_link),
        trusted_domains=trusted_domains,
    )


def _rules_for(connection: GoogleCalendarConnection) -> AutoJoinRules:
    try:
        scope = AutoJoinScope(connection.auto_join_scope)
    except ValueError:
        # An unknown stored scope must never widen coverage — fall back to the
        # narrowest useful default rather than guessing "all".
        scope = AutoJoinScope.ONLY_OWNED
    return AutoJoinRules(enabled=bool(connection.auto_join_enabled), scope=scope)


# NUM-1338: this dict is loaded into the shared poller process on every tick,
# and dispatch_due fans out over all workspaces in one process — so an unbounded
# .all() lets one tenant's flooded decisions table OOM/stall the poller and kill
# auto-join for every other tenant. Bound the load to the same per-connection
# write cap the control plane enforces (calendar_control._MAX_DECISIONS_PER_
# CONNECTION); past that cap no legitimate rows are lost.
_OVERRIDES_LOAD_CAP = 2000


def _overrides_for(db: Session, connection: GoogleCalendarConnection) -> dict[str, str]:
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


# --- timing / dedup / back-off -----------------------------------------------


def _within_lead_window(event: UpcomingEvent, now: datetime, lead: timedelta) -> bool:
    """True when *now* is at/after (start - lead) and before the event ends.

    An event with no start (a malformed or all-day row) can't be timed, so it is
    never due. With no end we assume a default length so a meeting that already
    started still reads as live rather than instantly past.
    """
    start = event.start
    if start is None:
        return False
    end = event.end or (start + _DEFAULT_MEETING_LEN)
    return (start - lead) <= now < end


def _already_dispatched(
    db: Session, workspace_id: uuid.UUID, google_event_id: str
) -> bool:
    return (
        db.query(BotInvite.id)
        .filter(
            BotInvite.workspace_id == workspace_id,
            BotInvite.google_event_id == google_event_id,
        )
        .first()
        is not None
    )


def _local_recorder_active(
    db: Session,
    workspace_id: uuid.UUID,
    now: datetime,
    staleness: timedelta,
) -> bool:
    """True when someone in *workspace* is recording locally right now — a live
    (non-ended, recently-heartbeated) NUM-1104 session. Local recorder wins, so
    the dispatcher backs off for the whole workspace while one is active."""
    threshold = now - staleness
    return (
        db.query(LocalRecorderSession.id)
        .filter(
            LocalRecorderSession.workspace_id == workspace_id,
            LocalRecorderSession.ended_at.is_(None),
            LocalRecorderSession.heartbeat_at >= threshold,
        )
        .first()
        is not None
    )


# --- the tick ----------------------------------------------------------------


def _default_event_source(
    connection: GoogleCalendarConnection, now: datetime, horizon_days: int
) -> list[dict]:
    return fetch_window_raw(connection, now=now, horizon_days=horizon_days)


def dispatch_due(
    db: Session,
    *,
    now: datetime | None = None,
    lead: timedelta = _DEFAULT_LEAD,
    horizon_days: int = _DEFAULT_HORIZON_DAYS,
    recorder_staleness: timedelta = _RECORDER_STALENESS,
    orchestrator: Orchestrator | None = None,
    event_source: Callable[[GoogleCalendarConnection, datetime, int], list[dict]]
    | None = None,
    max_tick_seconds: float | None = None,
    monotonic: Callable[[], float] | None = None,
) -> DispatchTickResult:
    """Run one auto-dispatch tick across every connected calendar.

    ``orchestrator`` and ``event_source`` are injectable so the whole tick is
    unit-testable without HTTP: tests pass a fake orchestrator and a canned event
    list. In production both default to the real Google window read and the
    private-network orchestrator client.

    ``max_tick_seconds`` (NUM-1341) caps the tick's wall clock: once the budget is
    spent we stop STARTING new connections and return partial results with
    ``tick_truncated`` set, rather than letting a few slow tenants push the tick
    past the poller's HTTP timeout. Defaults to
    ``settings.auto_dispatch_max_tick_seconds``; pass 0 to disable. ``monotonic``
    is injectable so tests can drive the budget deterministically.
    """
    now = now or datetime.now(timezone.utc)
    if orchestrator is None:
        orchestrator = HttpOrchestrator(
            settings.vexa_orchestrator_base_url, settings.vexa_orchestrator_key
        )
    if event_source is None:
        event_source = _default_event_source
    if max_tick_seconds is None:
        max_tick_seconds = settings.auto_dispatch_max_tick_seconds
    monotonic = monotonic or time.monotonic
    # A real wall-clock deadline, independent of the logical ``now`` used for
    # timing decisions (which tests pin to a fixed instant).
    deadline = monotonic() + max_tick_seconds if max_tick_seconds > 0 else None

    result = DispatchTickResult()

    with with_unscoped():
        connections = load_active_connections(db, provider="google")
        result.connections = len(connections)

        for i, conn in enumerate(connections):
            # NUM-1341: stop starting new connections once the tick budget is
            # spent. Better to dispatch the tenants we reached and report the
            # rest as skipped (the next tick picks them up) than to blow the
            # poller's timeout and have the whole tick logged as a failure.
            if deadline is not None and monotonic() >= deadline:
                result.tick_truncated = True
                result.connections_skipped = len(connections) - i
                logger.warning(
                    "auto-dispatch: tick budget (%.0fs) spent after %d/%d "
                    "connections — %d skipped this tick, next tick continues",
                    max_tick_seconds,
                    i,
                    len(connections),
                    result.connections_skipped,
                )
                break
            # Isolate every connection: one tenant's unexpected failure (a bad
            # sync, a DB error, a poison override row) must never abort the tick
            # and starve every OTHER tenant's auto-join. The body fails closed
            # (no dispatch), we log with the connection id, and the loop moves on.
            try:
                _process_connection(
                    db,
                    conn,
                    result,
                    now=now,
                    lead=lead,
                    horizon_days=horizon_days,
                    recorder_staleness=recorder_staleness,
                    orchestrator=orchestrator,
                    event_source=event_source,
                )
            except Exception:  # noqa: BLE001 — deliberate cross-tenant isolation
                # Leave the session usable for the next connection; the failed
                # unit is already lost.
                db.rollback()
                result.connection_errors += 1
                logger.exception(
                    "auto-dispatch: unexpected error processing connection %s "
                    "(workspace %s) — skipping, other connections continue",
                    getattr(conn, "id", "?"),
                    getattr(conn, "workspace_id", "?"),
                )

    return result


def _process_connection(
    db: Session,
    conn: GoogleCalendarConnection,
    result: DispatchTickResult,
    *,
    now: datetime,
    lead: timedelta,
    horizon_days: int,
    recorder_staleness: timedelta,
    orchestrator: Orchestrator,
    event_source: Callable[[GoogleCalendarConnection, datetime, int], list[dict]],
) -> None:
    """One connection's slice of the tick: window read, rule eval, dispatch.

    Extracted so :func:`dispatch_due` can wrap it in a single per-connection
    guard. A poison event isolates to itself (each event is guarded again below);
    an unexpected connection-level error propagates to the caller's guard.
    """
    rules = _rules_for(conn)
    # Cheap short-circuit: the master toggle off means nothing this connection
    # surfaces can dispatch, so skip the Google round-trip.
    if not rules.enabled:
        return

    # NUM-1340: honour an active backoff window. A connection that has been
    # failing to refresh is skipped until its next_retry_at rather than hitting
    # Google's token endpoint on every 30s tick.
    if conn.next_retry_at is not None and now < conn.next_retry_at:
        return

    try:
        raw_events = event_source(conn, now, horizon_days)
    except CalendarSyncError as exc:
        result.connection_errors += 1
        if exc.revoked:
            # Terminal: Google rejected the token (invalid_grant) or it is no
            # longer decryptable. Flip to revoked, drop the dead secret, and stop
            # polling — the user must reconnect.
            conn.status = "revoked"
            conn.refresh_token_ciphertext = None
            conn.consecutive_failure_count = 0
            conn.next_retry_at = None
            conn.updated_at = now
            db.commit()
            logger.warning(
                "auto-dispatch: connection %s revoked (token rejected/"
                "undecryptable): %s",
                conn.id,
                exc,
            )
            return
        # Non-terminal failure (403/429/5xx/transport). Count it, back off, and
        # after _MAX_SYNC_FAILURES consecutive failures give up on this
        # connection: flip to "error" so load_active_connections stops returning
        # it and the shared Google quota is no longer burned indefinitely.
        conn.consecutive_failure_count = (conn.consecutive_failure_count or 0) + 1
        if conn.consecutive_failure_count >= _MAX_SYNC_FAILURES:
            conn.status = "error"
            conn.next_retry_at = None
            logger.warning(
                "auto-dispatch: connection %s flipped to error after %d "
                "consecutive sync failures: %s",
                conn.id,
                conn.consecutive_failure_count,
                exc,
            )
        else:
            conn.next_retry_at = now + _backoff_delay(conn.consecutive_failure_count)
            logger.warning(
                "auto-dispatch: sync failed for connection %s (failure %d/%d, "
                "backing off until %s): %s",
                conn.id,
                conn.consecutive_failure_count,
                _MAX_SYNC_FAILURES,
                conn.next_retry_at,
                exc,
            )
        conn.updated_at = now
        db.commit()
        return

    # A good sync clears any prior failure/backoff state so a recovered
    # connection resumes on the normal cadence.
    if conn.consecutive_failure_count or conn.next_retry_at is not None:
        conn.consecutive_failure_count = 0
        conn.next_retry_at = None
        conn.updated_at = now
        db.commit()

    overrides = _overrides_for(db, conn)
    trusted_domains = workspace_trusted_domains(db, conn.workspace_id)

    for raw in raw_events:
        # Isolate every event: a single poison row (or a DB error on its
        # reservation/commit) must not skip the sibling events queued behind it
        # in the same connection.
        try:
            outcome = _evaluate_and_dispatch(
                db,
                conn,
                raw,
                rules=rules,
                overrides=overrides,
                trusted_domains=trusted_domains,
                now=now,
                lead=lead,
                recorder_staleness=recorder_staleness,
                orchestrator=orchestrator,
            )
            if outcome is not None:
                result._add(outcome)
        except Exception:  # noqa: BLE001 — deliberate per-event isolation
            db.rollback()
            result._add(
                DispatchOutcome(
                    google_event_id=str(raw.get("id") or "?"),
                    workspace_id=str(conn.workspace_id),
                    action=ACTION_ERROR,
                    detail="unexpected dispatch error",
                )
            )
            logger.exception(
                "auto-dispatch: unexpected error on event %s (connection %s) — "
                "skipping, sibling events continue",
                raw.get("id"),
                conn.id,
            )


def _evaluate_and_dispatch(
    db: Session,
    conn: GoogleCalendarConnection,
    raw: dict,
    *,
    rules: AutoJoinRules,
    overrides: dict[str, str],
    trusted_domains: frozenset[str],
    now: datetime,
    lead: timedelta,
    recorder_staleness: timedelta,
    orchestrator: Orchestrator,
) -> DispatchOutcome | None:
    """Decide + (maybe) dispatch for one raw event. Returns the outcome, or None
    for a row too malformed to even name (no id)."""
    up = normalize_event(raw)
    if up is None:
        return None
    ws = str(conn.workspace_id)

    def outcome(action: str, detail: str | None = None, session_id: str | None = None):
        return DispatchOutcome(up.google_event_id, ws, action, detail, session_id)

    if up.is_cancelled:
        return outcome(ACTION_CANCELLED)

    # Rules first (master toggle / override / declined / scope). Pure, no I/O.
    rule_event = rule_event_from_raw(raw, trusted_domains)
    if not should_join(rule_event, rules, overrides):
        return outcome(ACTION_RULE_SKIP)

    # Only dispatch links the orchestrator actually routes (Meet/Teams). An
    # approved event with no routable link is surfaced, never faked into a join.
    if not up.platform or not up.native_meeting_id or not up.video_link:
        return outcome(ACTION_NOT_ROUTABLE)

    if not _within_lead_window(up, now, lead):
        return outcome(ACTION_NOT_DUE)

    # Dedup: one bot per event. A prior tick's invite (any state) blocks a second.
    if _already_dispatched(db, conn.workspace_id, up.google_event_id):
        return outcome(ACTION_DEDUPED)

    # Back-off: a live local recording covers this room already.
    if _local_recorder_active(db, conn.workspace_id, now, recorder_staleness):
        return outcome(ACTION_BACKED_OFF)

    # RESERVE BEFORE SPAWN (NUM-1255). The dedup row must be committed BEFORE the
    # orchestrator spawns anything, so that if the *post*-spawn write fails the
    # reservation still survives and the next tick dedups on it instead of
    # spawning a second bot into the same meeting. The UNIQUE partial index on
    # (workspace_id, google_event_id) makes the concurrent-tick race fail closed:
    # a tick that lost the check-then-write race hits IntegrityError here and
    # backs off without ever calling the orchestrator. session_id is filled once
    # the spawn returns; until then the status poller skips this row.
    # NUM-1335: mint the per-invite capture secret at RESERVATION time, so it is
    # committed on the row before the spawn and handed to the orchestrator with
    # it. The capture binds back to this workspace by the nonce, never by the
    # guessable native meeting id.
    capture_nonce = secrets.token_urlsafe(32)
    invite = BotInvite(
        id=uuid.uuid4(),
        workspace_id=conn.workspace_id,
        created_by_user_id=conn.user_id,
        session_id=None,
        google_event_id=up.google_event_id,
        native_meeting_id=up.native_meeting_id,
        capture_nonce=capture_nonce,
        meeting_url=up.video_link,
        platform=up.platform,
        title=up.title,
        last_state="joining",
        created_at=now,
        updated_at=now,
    )
    db.add(invite)
    try:
        db.commit()
    except IntegrityError:
        # Another tick already reserved this event (the unique index caught it).
        # Fail closed: no spawn, no second bot.
        db.rollback()
        return outcome(ACTION_DEDUPED)

    try:
        sess = orchestrator.start(
            meeting_url=up.video_link,
            platform=up.platform,
            native_meeting_id=up.native_meeting_id,
            passcode=up.passcode or "",
            capture_nonce=capture_nonce,
        )
    except OrchestratorTimeout as exc:
        # INDETERMINATE (NUM-1341): the client timed out, but the orchestrator
        # spawns synchronously with a longer Vexa timeout, so a bot may already
        # be joining. KEEP the reservation — deleting it would let the next tick
        # dispatch a SECOND bot into the same live meeting. The invite stays with
        # session_id=None (the status poller skips it) until a later reconcile;
        # availability is degraded (one uncertain invite) but never doubled. Mark
        # the row so the state is honest rather than a silent "joining".
        invite.last_state = "join_timeout"
        invite.error_reason = str(exc)
        invite.updated_at = now
        try:
            db.commit()
        except Exception:  # noqa: BLE001 — reservation already committed; note is best-effort
            db.rollback()
        logger.warning(
            "auto-dispatch: orchestrator timed out on event %s (ws %s) — keeping "
            "reservation so no second bot is dispatched: %s",
            up.google_event_id,
            ws,
            exc,
        )
        return outcome(ACTION_ERROR, detail=str(exc))
    except OrchestratorError as exc:
        # Definitive rejection (4xx/5xx/unusable body) — nothing spawned. Drop the
        # reservation so the event stays retryable and no phantom invite lingers
        # (the "orchestrator failure writes no invite" contract). The dedup row
        # only survives once a bot really might.
        db.delete(invite)
        db.commit()
        logger.warning(
            "auto-dispatch: orchestrator refused event %s (ws %s): %s",
            up.google_event_id,
            ws,
            exc,
        )
        return outcome(ACTION_ERROR, detail=str(exc))

    # Spawn succeeded — record the honest session onto the reserved row. If THIS
    # commit fails, the reservation (already committed above) still blocks the
    # next tick; the bot is live but its status row is a placeholder until the
    # next successful poll — availability degraded, never double-dispatched.
    invite.session_id = str(sess["id"])
    invite.native_meeting_id = str(
        sess.get("native_meeting_id") or up.native_meeting_id
    )
    invite.platform = str(sess.get("platform") or up.platform)
    invite.last_state = str(sess.get("state") or "joining")
    invite.last_raw_status = sess.get("raw_status")
    invite.error_reason = sess.get("error")
    invite.announce_posted = bool(sess.get("announce_posted", False))
    invite.announce_method = sess.get("announce_method")
    invite.updated_at = now
    db.commit()

    # NUM-1276: snapshot the event's attendees (with Google displayName) as the
    # candidate-name pool for this recording, keyed on google_event_id. Strictly
    # best-effort and AFTER the honest-state commit above: the pool only matters
    # once the naming UI (NUM-1275) exists, so a pool write must never undo the
    # dispatch we just recorded. A failure is logged and swallowed.
    try:
        pool = attendee_pool_from_raw(raw)
        if pool:
            persist_attendee_pool(
                db,
                workspace_id=conn.workspace_id,
                connection_id=conn.id,
                google_event_id=up.google_event_id,
                pool=pool,
                now=now,
            )
            db.commit()
    except Exception:  # noqa: BLE001 — pool snapshot is non-critical to dispatch
        db.rollback()
        logger.warning(
            "auto-dispatch: attendee-pool snapshot failed for event %s (ws %s) — "
            "dispatch already recorded, continuing",
            up.google_event_id,
            ws,
            exc_info=True,
        )

    return outcome(ACTION_DISPATCHED, session_id=str(sess["id"]))
