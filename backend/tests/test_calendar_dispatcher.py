"""Tests for the auto-join dispatcher (NUM-1251, parent NUM-1245).

Pins the "Done when" of the issue against a real DB with a fake orchestrator and
a canned event source (no Google, no HTTP):

  * an approved event whose start is inside the lead window triggers exactly one
    bot dispatch and writes a BotInvite row carrying the google_event_id;
  * a second tick does NOT double-dispatch (dedup on google_event_id);
  * a live local-recorder session suppresses auto-join (local recorder wins);
  * the master toggle off, a declined event, and a non-routable link never
    dispatch; an event outside the lead window is not yet due.

The rule layer (should_join) and link extraction have their own unit tests
(test_calendar_autojoin / test_calendar_sync); here we exercise the tick that
wires them to the dispatch + BotInvite write.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.exc import IntegrityError

from app.core import crypto
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.calendar_event_decision import CalendarEventDecision
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.local_recorder_session import LocalRecorderSession
from app.models.user import User
from app.models.workspace import Workspace
from app.services.calendar.dispatcher import (
    ACTION_BACKED_OFF,
    ACTION_DEDUPED,
    ACTION_DISPATCHED,
    ACTION_ERROR,
    ACTION_NOT_DUE,
    ACTION_NOT_ROUTABLE,
    ACTION_RULE_SKIP,
    _MAX_SYNC_FAILURES,
    OrchestratorError,
    OrchestratorTimeout,
    dispatch_due,
)
from app.services.calendar.sync import CalendarSyncError, load_active_connections

_MEET_URL = "https://meet.google.com/abc-defg-hij"
_SELF = "rep@acme.test"
_NOW = datetime(2026, 7, 28, 10, 0, 0, tzinfo=timezone.utc)


# --- fake orchestrator -------------------------------------------------------


class _FakeOrchestrator:
    """Records every spawn and returns a scripted session dict."""

    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls: list[dict] = []

    def start(self, *, meeting_url, platform, native_meeting_id, passcode, capture_nonce):
        self.calls.append(
            {
                "meeting_url": meeting_url,
                "platform": platform,
                "native_meeting_id": native_meeting_id,
                "passcode": passcode,
                "capture_nonce": capture_nonce,
            }
        )
        if self.fail:
            raise OrchestratorError("boom")
        return {
            "id": f"sess-{len(self.calls)}",
            "platform": platform,
            "native_meeting_id": native_meeting_id,
            "state": "joining",
            "raw_status": "requested",
        }


def _raw_event(
    *,
    event_id: str = "evt-1",
    start: datetime | None = None,
    end: datetime | None = None,
    meet_url: str | None = _MEET_URL,
    self_organizer: bool = True,
    self_response: str = "accepted",
    zoom: bool = False,
    cancelled: bool = False,
) -> dict:
    """A raw Google event dict shaped like events.list items."""
    start = start or (_NOW + timedelta(seconds=30))  # inside a 1-min lead window
    end = end or (start + timedelta(hours=1))
    if cancelled:
        return {"id": event_id, "status": "cancelled"}
    ev: dict = {
        "id": event_id,
        "summary": "Standup",
        "status": "confirmed",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        "organizer": {"email": _SELF, "self": self_organizer},
        "attendees": [
            {"email": _SELF, "self": True, "organizer": self_organizer,
             "responseStatus": self_response},
            {"email": "guest@other.test", "responseStatus": "accepted"},
        ],
    }
    if zoom:
        ev["conferenceData"] = {
            "entryPoints": [{"entryPointType": "video", "uri": "https://zoom.us/j/9"}]
        }
    elif meet_url:
        ev["hangoutLink"] = meet_url
    return ev


_FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    monkeypatch.setattr(settings, "calendar_token_enc_key", _FERNET_KEY)
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "http://orch.test")
    monkeypatch.setattr(settings, "vexa_orchestrator_key", "")
    yield


@pytest.fixture()
def conn():
    """A committed, connected, auto-join-ARMED connection (+ workspace/user).

    Cleaned up (with everything it spawned) on teardown."""
    db = SessionLocal()
    ws_id, user_id, conn_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        with with_unscoped():
            db.add(Workspace(
                id=ws_id, name="WS", slug=f"s-{uuid.uuid4().hex[:8]}",
                consent_attested=True, consent_copy_version="2026-05-v1",
            ))
            db.flush()
            db.add(User(
                id=user_id, email=f"cal-{uuid.uuid4().hex[:8]}@example.com",
                name="Cal", role="rep", password_hash="x", token_version=1,
            ))
            db.flush()
            db.add(GoogleCalendarConnection(
                id=conn_id, workspace_id=ws_id, user_id=user_id, provider="google",
                refresh_token_ciphertext=crypto.encrypt("1//fake-refresh"),
                scopes="calendar.events.readonly", status="connected",
                auto_join_enabled=True, auto_join_scope="all",
            ))
            db.commit()
        yield {"ws": ws_id, "user": user_id, "conn": conn_id, "db": db}
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(BotInvite).filter(
                    BotInvite.workspace_id == ws_id).delete(synchronize_session=False)
                cleanup.query(LocalRecorderSession).filter(
                    LocalRecorderSession.workspace_id == ws_id).delete(
                    synchronize_session=False)
                cleanup.query(CalendarEventDecision).filter(
                    CalendarEventDecision.workspace_id == ws_id).delete(
                    synchronize_session=False)
                cleanup.query(GoogleCalendarConnection).filter(
                    GoogleCalendarConnection.id == conn_id).delete(
                    synchronize_session=False)
                cleanup.query(User).filter(User.id == user_id).delete(
                    synchronize_session=False)
                cleanup.query(Workspace).filter(Workspace.id == ws_id).delete(
                    synchronize_session=False)
                cleanup.commit()
        finally:
            cleanup.close()
            db.close()


def _source(events: list[dict]):
    """An event_source that ignores the connection and returns canned events."""
    return lambda connection, now, horizon_days: list(events)


def _invites(db, ws_id) -> list[BotInvite]:
    with with_unscoped():
        return (
            db.query(BotInvite)
            .filter(BotInvite.workspace_id == ws_id)
            .all()
        )


# --- the four acceptance criteria -------------------------------------------


def test_approved_event_dispatches_exactly_one_bot_and_writes_botinvite(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )

    assert result.dispatched == 1
    assert len(orch.calls) == 1
    assert orch.calls[0]["meeting_url"] == _MEET_URL
    assert orch.calls[0]["platform"] == "google_meet"
    assert orch.calls[0]["native_meeting_id"] == "abc-defg-hij"

    rows = _invites(db, conn["ws"])
    assert len(rows) == 1
    inv = rows[0]
    assert inv.google_event_id == "evt-1"
    assert inv.session_id == "sess-1"
    assert inv.created_by_user_id == conn["user"]
    assert inv.platform == "google_meet"
    assert inv.last_state == "joining"


def test_second_tick_does_not_double_dispatch(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    src = _source([_raw_event()])

    first = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=src)
    assert first.dispatched == 1

    # Same event, a poll interval later — still inside the window, but an invite
    # already exists for it.
    second = dispatch_due(
        db, now=_NOW + timedelta(seconds=15), orchestrator=orch, event_source=src
    )
    assert second.dispatched == 0
    assert any(o.action == ACTION_DEDUPED for o in second.outcomes)
    assert len(orch.calls) == 1  # no second spawn
    assert len(_invites(db, conn["ws"])) == 1


def test_active_local_recorder_suppresses_auto_join(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    with with_unscoped():
        db.add(LocalRecorderSession(
            id=uuid.uuid4(), workspace_id=conn["ws"], user_id=conn["user"],
            client_session_id="rec-1", started_at=_NOW, heartbeat_at=_NOW,
        ))
        db.commit()

    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 0
    assert any(o.action == ACTION_BACKED_OFF for o in result.outcomes)
    assert orch.calls == []
    assert _invites(db, conn["ws"]) == []


def test_stale_local_recorder_does_not_suppress(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    with with_unscoped():
        db.add(LocalRecorderSession(
            id=uuid.uuid4(), workspace_id=conn["ws"], user_id=conn["user"],
            client_session_id="rec-stale", started_at=_NOW - timedelta(minutes=10),
            heartbeat_at=_NOW - timedelta(minutes=10),  # heartbeat long dead
        ))
        db.commit()
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 1


def test_ended_local_recorder_does_not_suppress(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    with with_unscoped():
        db.add(LocalRecorderSession(
            id=uuid.uuid4(), workspace_id=conn["ws"], user_id=conn["user"],
            client_session_id="rec-ended", started_at=_NOW, heartbeat_at=_NOW,
            ended_at=_NOW,
        ))
        db.commit()
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 1


# --- rule / timing / routing gates ------------------------------------------


def test_master_toggle_off_never_dispatches(conn):
    db = conn["db"]
    with with_unscoped():
        c = db.query(GoogleCalendarConnection).filter(
            GoogleCalendarConnection.id == conn["conn"]).first()
        c.auto_join_enabled = False
        db.commit()
    orch = _FakeOrchestrator()
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 0
    assert orch.calls == []


def test_declined_event_never_dispatches(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    ev = _raw_event(self_response="declined")
    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=_source([ev]))
    assert result.dispatched == 0
    assert any(o.action == ACTION_RULE_SKIP for o in result.outcomes)


def test_event_outside_lead_window_is_not_due(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    # Starts in 10 minutes; the default lead is 1 minute -> not yet due.
    ev = _raw_event(start=_NOW + timedelta(minutes=10))
    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=_source([ev]))
    assert result.dispatched == 0
    assert any(o.action == ACTION_NOT_DUE for o in result.outcomes)


def test_non_routable_link_is_not_dispatched(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    ev = _raw_event(meet_url=None, zoom=True)  # Zoom: kept for display, not routed
    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=_source([ev]))
    assert result.dispatched == 0
    assert any(o.action == ACTION_NOT_ROUTABLE for o in result.outcomes)


def test_cancelled_event_is_not_dispatched(conn):
    db = conn["db"]
    orch = _FakeOrchestrator()
    ev = _raw_event(cancelled=True)
    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=_source([ev]))
    assert result.dispatched == 0


def test_orchestrator_failure_writes_no_botinvite(conn):
    db = conn["db"]
    orch = _FakeOrchestrator(fail=True)
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 0
    assert len(orch.calls) == 1  # it tried
    assert _invites(db, conn["ws"]) == []  # but no row on failure


def test_skip_override_beats_scope(conn):
    db = conn["db"]
    with with_unscoped():
        db.add(CalendarEventDecision(
            id=uuid.uuid4(), workspace_id=conn["ws"], connection_id=conn["conn"],
            google_event_id="evt-1", decision="skip",
        ))
        db.commit()
    orch = _FakeOrchestrator()
    result = dispatch_due(
        db, now=_NOW, orchestrator=orch, event_source=_source([_raw_event()])
    )
    assert result.dispatched == 0
    assert orch.calls == []


# --- NUM-1255 hardening: loop isolation + spawn-before-commit dedup window ----


class _PoisonFirstOrchestrator:
    """Raises an UNEXPECTED (non-OrchestratorError) error on the first spawn,
    then behaves normally — a poison event that would otherwise abort the loop."""

    def __init__(self):
        self.calls: list[dict] = []

    def start(self, *, meeting_url, platform, native_meeting_id, passcode, capture_nonce):
        self.calls.append({"native_meeting_id": native_meeting_id})
        if len(self.calls) == 1:
            raise ValueError("poison spawn")  # not an OrchestratorError
        return {
            "id": f"sess-{len(self.calls)}",
            "platform": platform,
            "native_meeting_id": native_meeting_id,
            "state": "joining",
            "raw_status": "requested",
        }


class _CommitFailAfterSpawnOrchestrator:
    """Spawns successfully, then sabotages the very next ``db.commit`` — the
    post-spawn write that records the session onto the reserved invite row.

    Reproduces the exact double-dispatch window: historically the invite row was
    written only AFTER the spawn, so a commit failure there lost the dedup row
    and the next tick spawned a second bot."""

    def __init__(self, db):
        self._db = db
        self.calls: list[dict] = []

    def start(self, *, meeting_url, platform, native_meeting_id, passcode, capture_nonce):
        self.calls.append({"native_meeting_id": native_meeting_id})
        original_commit = self._db.commit

        def _boom():
            self._db.commit = original_commit  # one-shot: only the next commit
            raise RuntimeError("commit boom after spawn")

        self._db.commit = _boom
        return {
            "id": f"sess-{len(self.calls)}",
            "platform": platform,
            "native_meeting_id": native_meeting_id,
            "state": "joining",
            "raw_status": "requested",
        }


def test_poison_event_does_not_block_sibling_events(conn):
    """Done-when #1 (per-event): a poison event that blows up mid-dispatch must
    not skip the other events queued in the same connection/tick."""
    db = conn["db"]
    orch = _PoisonFirstOrchestrator()
    src = _source([
        _raw_event(event_id="evt-poison"),
        _raw_event(event_id="evt-good"),
    ])

    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=src)

    # The poison event errored, but the sibling still dispatched.
    assert result.dispatched == 1
    assert any(o.action == ACTION_ERROR for o in result.outcomes)
    good = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-good"]
    assert len(good) == 1
    assert good[0].session_id is not None


def test_connection_error_does_not_starve_other_connections(conn):
    """Done-when #1 (per-connection): one connection raising an unexpected error
    must not abort the cross-tenant tick and starve every other connection."""
    db = conn["db"]
    # A second armed connection needs a distinct user (unique
    # workspace+user+provider). Create + tear down both here.
    bad_conn_id, bad_user_id = uuid.uuid4(), uuid.uuid4()
    with with_unscoped():
        db.add(User(
            id=bad_user_id, email=f"cal2-{uuid.uuid4().hex[:8]}@example.com",
            name="Cal2", role="rep", password_hash="x", token_version=1,
        ))
        db.flush()
        db.add(GoogleCalendarConnection(
            id=bad_conn_id, workspace_id=conn["ws"], user_id=bad_user_id,
            provider="google",
            refresh_token_ciphertext=crypto.encrypt("1//fake-refresh-2"),
            scopes="calendar.events.readonly", status="connected",
            auto_join_enabled=True, auto_join_scope="all",
        ))
        db.commit()

    def src(connection, now, horizon_days):
        if connection.id == bad_conn_id:
            raise RuntimeError("poison connection")  # not a CalendarSyncError
        return [_raw_event(event_id="evt-good")]

    orch = _FakeOrchestrator()
    try:
        result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=src)

        assert result.connection_errors >= 1  # the poison connection was counted
        assert result.dispatched == 1  # the healthy connection still dispatched
        good = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-good"]
        assert len(good) == 1
    finally:
        with with_unscoped():
            db.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == bad_conn_id).delete(
                synchronize_session=False)
            db.query(User).filter(User.id == bad_user_id).delete(
                synchronize_session=False)
            db.commit()


def test_commit_failure_after_spawn_does_not_double_dispatch_next_tick(conn):
    """Done-when #2: a forced commit failure AFTER a successful spawn leaves the
    reservation row committed, so the next tick dedups on it and never spawns a
    second bot into the same meeting."""
    db = conn["db"]
    src = _source([_raw_event(event_id="evt-race")])

    # Tick 1: spawn succeeds, the post-spawn commit is sabotaged.
    orch1 = _CommitFailAfterSpawnOrchestrator(db)
    first = dispatch_due(db, now=_NOW, orchestrator=orch1, event_source=src)
    assert len(orch1.calls) == 1  # a bot WAS spawned
    assert first.dispatched == 0  # but the dispatch write failed
    assert any(o.action == ACTION_ERROR for o in first.outcomes)

    # The reservation survived the failed post-spawn commit — one dedup row.
    reserved = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-race"]
    assert len(reserved) == 1

    # Tick 2: same event, a poll interval later. The reservation dedups it, so
    # the orchestrator is never asked for a second bot.
    orch2 = _FakeOrchestrator()
    second = dispatch_due(
        db, now=_NOW + timedelta(seconds=15), orchestrator=orch2, event_source=src
    )
    assert second.dispatched == 0
    assert orch2.calls == []  # NO second spawn
    assert any(o.action == ACTION_DEDUPED for o in second.outcomes)
    still = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-race"]
    assert len(still) == 1  # still exactly one row


def test_unique_index_rejects_duplicate_google_event(conn):
    """Done-when #2 (constraint): the DB itself refuses a second invite for the
    same (workspace, google_event_id) — the belt behind the reserve-before-spawn
    check, so a concurrent-tick race can never persist two dispatch rows."""
    db = conn["db"]
    with with_unscoped():
        db.add(BotInvite(
            id=uuid.uuid4(), workspace_id=conn["ws"], session_id="s1",
            google_event_id="evt-dup", meeting_url=_MEET_URL, platform="google_meet",
        ))
        db.commit()
    with with_unscoped():
        db.add(BotInvite(
            id=uuid.uuid4(), workspace_id=conn["ws"], session_id="s2",
            google_event_id="evt-dup", meeting_url=_MEET_URL, platform="google_meet",
        ))
        with pytest.raises(IntegrityError):
            db.commit()
    db.rollback()


# --- NUM-1340: persistent-failure backoff -----------------------------------


def _failing_source(exc: CalendarSyncError):
    def _src(connection, now, horizon_days):
        raise exc
    return _src


def test_persistent_non_revoked_failure_backs_off_then_flips_to_error(conn):
    """NUM-1340 item 2: a non-invalid_grant failure (403 Calendar API disabled,
    429, 5xx, transport) must not retry forever. It counts consecutive failures,
    backs off, and after _MAX_SYNC_FAILURES ticks flips the connection to
    status='error' so it drops out of the poll set and stops burning the shared
    Google quota."""
    db = conn["db"]
    orch = _FakeOrchestrator()
    src = _failing_source(CalendarSyncError("events.list failed: HTTP 403"))

    # Each tick jumps well past the previous backoff window so the sync is
    # actually re-attempted (and fails) again rather than being skipped.
    t = _NOW
    for _ in range(_MAX_SYNC_FAILURES):
        dispatch_due(db, now=t, orchestrator=orch, event_source=src)
        t = t + timedelta(hours=2)

    with with_unscoped():
        row = (
            db.query(GoogleCalendarConnection)
            .filter(GoogleCalendarConnection.id == conn["conn"])
            .one()
        )
        db.refresh(row)
    assert row.status == "error"
    assert row.consecutive_failure_count >= _MAX_SYNC_FAILURES
    assert orch.calls == []  # never dispatched anything

    # And it no longer appears in the active-connection poll set.
    with with_unscoped():
        active = load_active_connections(db)
    assert all(c.id != conn["conn"] for c in active)


def test_backoff_window_skips_the_sync(conn):
    """Between failures the connection is skipped (not re-hit) until next_retry_at,
    so we don't hammer Google's token endpoint on every 30s tick."""
    db = conn["db"]
    orch = _FakeOrchestrator()
    calls = {"n": 0}

    def counting_source(connection, now, horizon_days):
        calls["n"] += 1
        raise CalendarSyncError("events.list failed: HTTP 429")

    # First tick fails -> sets a ~1min backoff window.
    dispatch_due(db, now=_NOW, orchestrator=orch, event_source=counting_source)
    assert calls["n"] == 1

    # A tick 15s later is still inside the backoff window -> skipped, no new call.
    dispatch_due(
        db, now=_NOW + timedelta(seconds=15), orchestrator=orch,
        event_source=counting_source,
    )
    assert calls["n"] == 1


def test_successful_sync_clears_prior_backoff(conn):
    """A recovered connection resets its failure counter and backoff so it
    resumes on the normal cadence."""
    db = conn["db"]
    orch = _FakeOrchestrator()

    # One failure arms the counter + backoff window.
    dispatch_due(
        db, now=_NOW, orchestrator=orch,
        event_source=_failing_source(CalendarSyncError("HTTP 503")),
    )
    with with_unscoped():
        row = db.query(GoogleCalendarConnection).filter(
            GoogleCalendarConnection.id == conn["conn"]).one()
        assert row.consecutive_failure_count == 1
        assert row.next_retry_at is not None

    # A later successful tick (past the window) dispatches and clears the state.
    result = dispatch_due(
        db, now=_NOW + timedelta(hours=2), orchestrator=orch,
        event_source=_source([_raw_event(start=_NOW + timedelta(hours=2, seconds=30))]),
    )
    assert result.dispatched == 1
    with with_unscoped():
        row = db.query(GoogleCalendarConnection).filter(
            GoogleCalendarConnection.id == conn["conn"]).one()
        db.refresh(row)
        assert row.status == "connected"
        assert row.consecutive_failure_count == 0
        assert row.next_retry_at is None
# --- NUM-1341: client-timeout race + server-side tick budget -----------------


class _TimeoutOrchestrator:
    """Raises :class:`OrchestratorTimeout` on the first spawn (the client timed
    out while the orchestrator may still be spawning a bot server-side), then
    behaves normally — the exact race the reserve-before-spawn invariant must
    survive without deleting the reservation."""

    def __init__(self):
        self.calls: list[dict] = []

    def start(self, *, meeting_url, platform, native_meeting_id, passcode, capture_nonce):
        self.calls.append({"native_meeting_id": native_meeting_id})
        if len(self.calls) == 1:
            raise OrchestratorTimeout("orchestrator POST /sessions timed out")
        return {
            "id": f"sess-{len(self.calls)}",
            "platform": platform,
            "native_meeting_id": native_meeting_id,
            "state": "joining",
            "raw_status": "requested",
        }


def test_client_timeout_keeps_reservation_and_next_tick_dedups(conn):
    """Done-when #1: a slow orchestrator (client timeout, bot maybe already
    spawning) must NOT delete the reservation — so the next tick dedups on it and
    exactly one bot is dispatched into the meeting, never two."""
    db = conn["db"]
    src = _source([_raw_event(event_id="evt-slow")])

    # Tick 1: the client times out. The bot may be joining; the reservation stays.
    orch1 = _TimeoutOrchestrator()
    first = dispatch_due(db, now=_NOW, orchestrator=orch1, event_source=src)
    assert len(orch1.calls) == 1
    assert first.dispatched == 0
    assert any(o.action == ACTION_ERROR for o in first.outcomes)

    reserved = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-slow"]
    assert len(reserved) == 1  # reservation KEPT (not deleted like a rejection)
    assert reserved[0].session_id is None
    assert reserved[0].last_state == "join_timeout"

    # Tick 2, a poll interval later: dedups on the surviving reservation. The
    # orchestrator is never asked for a SECOND bot into the same live meeting.
    orch2 = _FakeOrchestrator()
    second = dispatch_due(
        db, now=_NOW + timedelta(seconds=15), orchestrator=orch2, event_source=src
    )
    assert second.dispatched == 0
    assert orch2.calls == []  # no second spawn
    assert any(o.action == ACTION_DEDUPED for o in second.outcomes)
    still = [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-slow"]
    assert len(still) == 1  # still exactly one dispatch


def test_definitive_rejection_still_deletes_reservation(conn):
    """Guard: the timeout fix must NOT change the rejection path — a definitive
    OrchestratorError (nothing spawned) still drops the reservation so the event
    stays retryable next tick."""
    db = conn["db"]
    src = _source([_raw_event(event_id="evt-reject")])
    orch = _FakeOrchestrator(fail=True)  # raises OrchestratorError, not a timeout
    result = dispatch_due(db, now=_NOW, orchestrator=orch, event_source=src)
    assert result.dispatched == 0
    assert len(orch.calls) == 1
    assert [i for i in _invites(db, conn["ws"]) if i.google_event_id == "evt-reject"] == []


class _FakeClock:
    """A deterministic monotonic clock: returns each queued value in turn,
    repeating the last once exhausted."""

    def __init__(self, seq):
        self._seq = list(seq)
        self._i = 0

    def __call__(self) -> float:
        v = self._seq[min(self._i, len(self._seq) - 1)]
        self._i += 1
        return v


def test_tick_budget_truncates_and_skips_remaining_connections(conn):
    """Done-when #2: once the wall-clock budget is spent the tick stops starting
    new connections, dispatches the ones it reached, and reports the rest as
    skipped (partial tick) instead of running unbounded."""
    db = conn["db"]
    # A second armed connection in the same workspace (distinct user).
    conn2_id, user2_id = uuid.uuid4(), uuid.uuid4()
    with with_unscoped():
        db.add(User(
            id=user2_id, email=f"cal3-{uuid.uuid4().hex[:8]}@example.com",
            name="Cal3", role="rep", password_hash="x", token_version=1,
        ))
        db.flush()
        db.add(GoogleCalendarConnection(
            id=conn2_id, workspace_id=conn["ws"], user_id=user2_id, provider="google",
            refresh_token_ciphertext=crypto.encrypt("1//fake-refresh-3"),
            scopes="calendar.events.readonly", status="connected",
            auto_join_enabled=True, auto_join_scope="all",
        ))
        db.commit()

    # A distinct event per connection so neither dedups the other.
    def src(connection, now, horizon_days):
        return [_raw_event(event_id=f"evt-{connection.id}")]

    # deadline calc -> 0 (=> deadline 10); first conn check -> 0 (<10, proceed);
    # second conn check -> 50 (>=10, truncate before processing it).
    clock = _FakeClock([0.0, 0.0, 50.0])
    orch = _FakeOrchestrator()
    try:
        result = dispatch_due(
            db, now=_NOW, orchestrator=orch, event_source=src,
            max_tick_seconds=10.0, monotonic=clock,
        )
        assert result.connections == 2
        assert result.tick_truncated is True
        assert result.connections_skipped == 1
        assert result.dispatched == 1  # only the connection we reached
        assert len(orch.calls) == 1
        # The summary the poller reads carries the partial-tick flags.
        summary = result.summary()
        assert summary["tick_truncated"] is True
        assert summary["connections_skipped"] == 1
    finally:
        with with_unscoped():
            db.query(BotInvite).filter(
                BotInvite.workspace_id == conn["ws"]).delete(synchronize_session=False)
            db.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == conn2_id).delete(synchronize_session=False)
            db.query(User).filter(User.id == user2_id).delete(synchronize_session=False)
            db.commit()
