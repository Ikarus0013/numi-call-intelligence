"""Tests for the calendar auto-join control plane (NUM-1254).

The user-facing CRUD that turns the connected calendar (NUM-1248) into a
usable flagship: read status, arm the master toggle + scope, list the upcoming
window with the effective join call, and override a single meeting. We pin the
contract the FE (NUM-1252) already consumes:

  * GET /calendar/status reports connected/provider/email/connected_at, and
    reports NOT connected for a revoked row (prompts reconnect);
  * GET/PUT /calendar/rules round-trips enabled + scope, and PUT rejects a scope
    outside the AutoJoinScope set with a 422 (the "never silent all" guard);
  * GET /calendar/events maps the raw Google window to the FE view shape and
    sets ``join`` = should_join, so the master toggle actually gates the list;
  * PUT /calendar/events/{id} upserts a per-event decision in place;
  * every route is 404 when the connect flag is off, and 404 without a
    connection.

Google is faked (fetch_window_raw is monkeypatched); the flow runs against a
real DB like test_google_calendar_connect.
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.calendar_control as cc
from app.api.calendar_control import router as calendar_router
from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.calendar_event_decision import CalendarEventDecision
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.models.workspace import Workspace
from app.services.calendar.sync import CalendarSyncError


# --- wiring ------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    monkeypatch.setattr(settings, "google_calendar_connect_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    # NUM-1338: /calendar/events is now rate-limited via app.core.rate_limit,
    # which reaches for Redis. Inject an in-memory fake so the suite needs none.
    import fakeredis

    from app.core import rate_limit as rl

    client = fakeredis.FakeRedis()
    rl.set_client(client)
    yield
    client.flushall()
    rl.set_client(None)


def _seed_workspace() -> dict:
    """Create an isolated workspace + user; return their ids."""
    db = SessionLocal()
    try:
        ws = Workspace(
            id=uuid.uuid4(), name="WS", slug=f"cc-{uuid.uuid4().hex[:8]}",
            consent_attested=True, consent_copy_version="2026-05-v1",
        )
        db.add(ws)
        db.flush()
        user = User(
            id=uuid.uuid4(), email=f"pilot-{uuid.uuid4().hex[:8]}@example.com",
            name="Pilot", role="rep", password_hash="x", token_version=1,
        )
        db.add(user)
        db.commit()
        return {"ws": ws.id, "user": user.id, "email": user.email}
    finally:
        db.close()


def _reclaim_calendar(ws_id) -> None:
    """Delete any calendar rows seeded into ``ws_id`` (fixture teardown)."""
    cleanup = SessionLocal()
    try:
        with with_unscoped():
            conn_ids = [
                c.id
                for c in cleanup.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.workspace_id == ws_id)
                .all()
            ]
            if conn_ids:
                cleanup.query(CalendarEventDecision).filter(
                    CalendarEventDecision.connection_id.in_(conn_ids)
                ).delete(synchronize_session=False)
            cleanup.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.workspace_id == ws_id
            ).delete(synchronize_session=False)
            cleanup.commit()
    except Exception:
        cleanup.rollback()
    finally:
        cleanup.close()


@pytest.fixture()
def seeded():
    """A workspace + user. Teardown reclaims any calendar rows in the workspace."""
    ids = _seed_workspace()
    try:
        yield ids
    finally:
        _reclaim_calendar(ids["ws"])


@pytest.fixture()
def victim():
    """A *second*, unrelated workspace + user for cross-workspace IDOR tests."""
    ids = _seed_workspace()
    try:
        yield ids
    finally:
        _reclaim_calendar(ids["ws"])


def _add_connection(ids, *, enabled=False, scope="only_owned", status="connected"):
    db = SessionLocal()
    try:
        conn = GoogleCalendarConnection(
            id=uuid.uuid4(),
            workspace_id=ids["ws"],
            user_id=ids["user"],
            provider="google",
            refresh_token_ciphertext="dummy-ciphertext",
            scopes="openid email https://www.googleapis.com/auth/calendar.events.readonly",
            status=status,
            auto_join_enabled=enabled,
            auto_join_scope=scope,
        )
        db.add(conn)
        db.commit()
        return conn.id
    finally:
        db.close()


def _client(ids) -> TestClient:
    app = FastAPI()
    app.include_router(calendar_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=ids["user"], workspace_id=ids["ws"],
            role="member", session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def _connection_status(conn_id) -> str:
    db = SessionLocal()
    try:
        with with_unscoped():
            return (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.id == conn_id)
                .one()
                .status
            )
    finally:
        db.close()


def _decisions(conn_id) -> list[CalendarEventDecision]:
    db = SessionLocal()
    try:
        with with_unscoped():
            return (
                db.query(CalendarEventDecision)
                .filter(CalendarEventDecision.connection_id == conn_id)
                .all()
            )
    finally:
        db.close()


def _raw_event(**over) -> dict:
    """A routable Meet event where the pilot is organizer + a guest is external."""
    base = {
        "id": "evt-1",
        "summary": "Sync with client",
        "status": "confirmed",
        "start": {"dateTime": "2026-07-30T10:00:00Z"},
        "end": {"dateTime": "2026-07-30T10:30:00Z"},
        "organizer": {"email": "pilot@example.com", "self": True},
        "attendees": [
            {"email": "pilot@example.com", "self": True, "organizer": True,
             "responseStatus": "accepted"},
            {"email": "client@other.com", "responseStatus": "accepted"},
        ],
        "hangoutLink": "https://meet.google.com/abc-defg-hij",
    }
    base.update(over)
    return base


# --- status ------------------------------------------------------------------

def test_status_not_connected_without_row(seeded):
    r = _client(seeded).get("/calendar/status")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "connected": False, "provider": None, "email": None, "connected_at": None,
    }


def test_status_connected(seeded):
    _add_connection(seeded)
    r = _client(seeded).get("/calendar/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] is True
    assert body["provider"] == "google"
    assert body["email"] == seeded["email"]
    assert body["connected_at"] is not None


def test_status_revoked_reads_as_disconnected(seeded):
    _add_connection(seeded, status="revoked")
    body = _client(seeded).get("/calendar/status").json()
    assert body["connected"] is False


# --- rules -------------------------------------------------------------------

def test_rules_defaults_after_connect(seeded):
    _add_connection(seeded)
    body = _client(seeded).get("/calendar/rules").json()
    # Fresh connect is OFF + narrowest useful scope — never silent auto-join-all.
    assert body == {"enabled": False, "scope": "only_owned"}


def test_rules_round_trip(seeded):
    conn_id = _add_connection(seeded)
    client = _client(seeded)

    r = client.put(
        "/calendar/rules", json={"enabled": True, "scope": "only_external"}
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": True, "scope": "only_external"}

    # Persisted: a fresh GET (new session) reflects it, so the poller reads it too.
    assert client.get("/calendar/rules").json() == {
        "enabled": True, "scope": "only_external",
    }
    db = SessionLocal()
    try:
        with with_unscoped():
            row = db.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == conn_id
            ).one()
        assert row.auto_join_enabled is True
        assert row.auto_join_scope == "only_external"
    finally:
        db.close()


def test_rules_rejects_unknown_scope(seeded):
    _add_connection(seeded)
    r = _client(seeded).put(
        "/calendar/rules", json={"enabled": True, "scope": "everything"}
    )
    assert r.status_code == 422


def test_rules_accepts_all_scopes(seeded):
    _add_connection(seeded)
    client = _client(seeded)
    for scope in ("all", "only_external", "only_owned", "only_with_video_link"):
        r = client.put("/calendar/rules", json={"enabled": True, "scope": scope})
        assert r.status_code == 200, (scope, r.text)
        assert r.json()["scope"] == scope


def test_rules_404_without_connection(seeded):
    assert _client(seeded).get("/calendar/rules").status_code == 404
    assert _client(seeded).put(
        "/calendar/rules", json={"enabled": True, "scope": "all"}
    ).status_code == 404


# --- events ------------------------------------------------------------------

def test_events_maps_view_shape(seeded, monkeypatch):
    _add_connection(seeded, enabled=True, scope="only_owned")
    monkeypatch.setattr(cc, "fetch_window_raw", lambda conn, **kw: [_raw_event()])

    body = _client(seeded).get("/calendar/events").json()
    assert len(body["events"]) == 1
    ev = body["events"][0]
    assert ev["id"] == "evt-1"
    assert ev["title"] == "Sync with client"
    assert ev["is_owned"] is True          # pilot is the organizer
    assert ev["is_external"] is True       # client@other.com is off-domain
    assert ev["has_meet_link"] is True     # hangoutLink present
    assert ev["join"] is True              # enabled + only_owned matches


def test_events_master_toggle_off_means_skip(seeded, monkeypatch):
    # Same matching event, but the master toggle is OFF -> nothing joins.
    _add_connection(seeded, enabled=False, scope="only_owned")
    monkeypatch.setattr(cc, "fetch_window_raw", lambda conn, **kw: [_raw_event()])
    ev = _client(seeded).get("/calendar/events").json()["events"][0]
    assert ev["join"] is False


def test_events_respects_skip_override(seeded, monkeypatch):
    conn_id = _add_connection(seeded, enabled=True, scope="only_owned")
    monkeypatch.setattr(cc, "fetch_window_raw", lambda conn, **kw: [_raw_event()])
    client = _client(seeded)

    # A matching event joins by default...
    assert client.get("/calendar/events").json()["events"][0]["join"] is True
    # ...until the user explicitly skips it.
    assert client.put("/calendar/events/evt-1", json={"join": False}).status_code == 200
    assert client.get("/calendar/events").json()["events"][0]["join"] is False


def test_events_skips_cancelled(seeded, monkeypatch):
    _add_connection(seeded, enabled=True, scope="all")
    monkeypatch.setattr(
        cc, "fetch_window_raw",
        lambda conn, **kw: [_raw_event(), {"id": "gone", "status": "cancelled"}],
    )
    body = _client(seeded).get("/calendar/events").json()
    assert [e["id"] for e in body["events"]] == ["evt-1"]


def test_events_revoked_grant_flips_status_and_returns_empty(seeded, monkeypatch):
    conn_id = _add_connection(seeded, enabled=True, scope="all")

    def _boom(conn, **kw):
        raise CalendarSyncError("invalid_grant", revoked=True)

    monkeypatch.setattr(cc, "fetch_window_raw", _boom)
    r = _client(seeded).get("/calendar/events")
    assert r.status_code == 200
    assert r.json() == {"events": []}
    assert _connection_status(conn_id) == "revoked"


def test_events_transient_error_returns_empty(seeded, monkeypatch):
    conn_id = _add_connection(seeded, enabled=True, scope="all")

    def _boom(conn, **kw):
        raise CalendarSyncError("google 503")

    monkeypatch.setattr(cc, "fetch_window_raw", _boom)
    assert _client(seeded).get("/calendar/events").json() == {"events": []}
    # A transient failure must NOT mark the connection revoked.
    assert _connection_status(conn_id) == "connected"


# --- NUM-1338: availability hardening ---------------------------------------

def test_events_holds_no_db_connection_across_google_call(seeded, monkeypatch):
    """The DoS fix: no pooled DB connection is checked out while the outbound
    Google window read runs. We assert the sync pool has zero checked-out
    connections at the moment ``fetch_window_raw`` is invoked."""
    from app.core.database import sync_engine

    _add_connection(seeded, enabled=True, scope="only_owned")

    seen = {}

    def _spy(conn, **kw):
        seen["checked_out"] = sync_engine.pool.checkedout()
        return [_raw_event()]

    monkeypatch.setattr(cc, "fetch_window_raw", _spy)
    r = _client(seeded).get("/calendar/events")
    assert r.status_code == 200, r.text
    # Connection was committed/returned before the Google call — nothing pinned.
    assert seen["checked_out"] == 0


def test_events_rate_limited_per_user(seeded, monkeypatch):
    """One account cannot fan out unbounded /calendar/events reads."""
    _add_connection(seeded, enabled=True, scope="only_owned")
    monkeypatch.setattr(cc, "fetch_window_raw", lambda conn, **kw: [_raw_event()])
    client = _client(seeded)

    # The limit is 30/min; the 31st call in the window is rejected.
    for _ in range(cc.rl._CALENDAR_EVENTS_LIMIT):
        assert client.get("/calendar/events").status_code == 200
    r = client.get("/calendar/events")
    assert r.status_code == 429, r.text
    assert "Retry-After" in r.headers


def test_put_event_decision_rejects_overlong_id(seeded, monkeypatch):
    _add_connection(seeded, enabled=True, scope="only_owned")
    long_id = "a" * 1025
    r = _client(seeded).put(f"/calendar/events/{long_id}", json={"join": False})
    assert r.status_code == 422, r.text


def test_put_event_decision_caps_rows_per_connection(seeded, monkeypatch):
    """Past the per-connection cap, a NEW override id is refused with 409 while
    re-toggling an EXISTING id still works."""
    conn_id = _add_connection(seeded, enabled=True, scope="only_owned")
    # Seed the table right up to the cap directly (fast; bypasses the endpoint).
    monkeypatch.setattr(cc, "_MAX_DECISIONS_PER_CONNECTION", 3)
    db = SessionLocal()
    try:
        with with_unscoped():
            for i in range(3):
                db.add(CalendarEventDecision(
                    id=uuid.uuid4(), workspace_id=seeded["ws"],
                    connection_id=conn_id, google_event_id=f"seed-{i}",
                    decision="join",
                ))
            db.commit()
    finally:
        db.close()

    client = _client(seeded)
    # A brand-new id is over the cap -> 409.
    r = client.put("/calendar/events/brand-new", json={"join": False})
    assert r.status_code == 409, r.text
    # Re-toggling one of the existing rows is still allowed (update path).
    r = client.put("/calendar/events/seed-0", json={"join": False})
    assert r.status_code == 200, r.text


def test_events_404_without_connection(seeded):
    assert _client(seeded).get("/calendar/events").status_code == 404


# --- event decisions ---------------------------------------------------------

def test_event_decision_upsert_in_place(seeded):
    conn_id = _add_connection(seeded)
    client = _client(seeded)

    r = client.put("/calendar/events/evt-42", json={"join": True})
    assert r.status_code == 200, r.text
    assert r.json() == {"google_event_id": "evt-42", "join": True}
    rows = _decisions(conn_id)
    assert len(rows) == 1 and rows[0].decision == "join"

    # Re-toggle flips the same row (unique on connection+event), not a new one.
    client.put("/calendar/events/evt-42", json={"join": False})
    rows = _decisions(conn_id)
    assert len(rows) == 1 and rows[0].decision == "skip"


def test_event_decision_404_without_connection(seeded):
    assert _client(seeded).put(
        "/calendar/events/evt-1", json={"join": True}
    ).status_code == 404


# --- disconnect (NUM-1261) ---------------------------------------------------


def _connection_exists(conn_id) -> bool:
    db = SessionLocal()
    try:
        with with_unscoped():
            return (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.id == conn_id)
                .first()
                is not None
            )
    finally:
        db.close()


def test_disconnect_deletes_connection_and_overrides(seeded):
    """DELETE removes the row and cascade-deletes its per-event overrides."""
    conn_id = _add_connection(seeded)
    client = _client(seeded)
    # An override exists before we disconnect.
    client.put("/calendar/events/evt-1", json={"join": False})
    assert len(_decisions(conn_id)) == 1

    r = client.delete("/calendar/connection")
    assert r.status_code == 200, r.text
    assert r.json() == {"disconnected": True}
    assert not _connection_exists(conn_id)
    # ondelete=CASCADE on connection_id took the override with it.
    assert _decisions(conn_id) == []


def test_disconnect_nulls_calendar_derived_botinvite_titles(seeded):
    """NUM-1340 item 5: BotInvite has no FK to the connection, so calendar-derived
    event titles it stored do NOT cascade on delete. Disconnect nulls them so the
    UI's promise ('deletes the stored calendar access') holds for the titles too
    — while a manually-invited bot's title (no google_event_id) is left alone."""
    conn_id = _add_connection(seeded)
    cal_id, manual_id = uuid.uuid4(), uuid.uuid4()
    db = SessionLocal()
    try:
        with with_unscoped():
            db.add(BotInvite(
                id=cal_id, workspace_id=seeded["ws"],
                created_by_user_id=seeded["user"], session_id="s-cal",
                google_event_id="evt-title",
                meeting_url="https://meet.google.com/a-b-c", platform="google_meet",
                title="Board sync with ACME",
            ))
            db.add(BotInvite(
                id=manual_id, workspace_id=seeded["ws"],
                created_by_user_id=seeded["user"], session_id="s-manual",
                google_event_id=None,
                meeting_url="https://meet.google.com/x-y-z", platform="google_meet",
                title="Manual invite",
            ))
            db.commit()
        try:
            r = _client(seeded).delete("/calendar/connection")
            assert r.status_code == 200, r.text
            assert not _connection_exists(conn_id)
            with with_unscoped():
                cal = db.query(BotInvite).filter(BotInvite.id == cal_id).one()
                manual = db.query(BotInvite).filter(BotInvite.id == manual_id).one()
                db.refresh(cal)
                db.refresh(manual)
                assert cal.title is None  # calendar-derived title cleared
                assert manual.title == "Manual invite"  # manual invite untouched
        finally:
            with with_unscoped():
                db.query(BotInvite).filter(
                    BotInvite.workspace_id == seeded["ws"]
                ).delete(synchronize_session=False)
                db.commit()
    finally:
        db.close()


def test_disconnect_is_idempotent_without_connection(seeded):
    """No live connection still yields 200 disconnected (double-click safe)."""
    r = _client(seeded).delete("/calendar/connection")
    assert r.status_code == 200, r.text
    assert r.json() == {"disconnected": True}


def test_disconnect_then_reconnect_round_trip(seeded, monkeypatch):
    """connect -> disconnect -> reconnect: status reflects each transition."""
    _add_connection(seeded)
    client = _client(seeded)
    assert client.get("/calendar/status").json()["connected"] is True

    assert client.delete("/calendar/connection").status_code == 200
    assert client.get("/calendar/status").json()["connected"] is False

    # Reconnect = a fresh row (the OAuth callback's job); status is connected again.
    _add_connection(seeded)
    assert client.get("/calendar/status").json()["connected"] is True


def test_disconnect_best_effort_revokes_at_google(seeded, monkeypatch):
    """When crypto is configured we decrypt and hand the token to Google's revoke."""
    _add_connection(seeded)
    calls: list[str] = []
    monkeypatch.setattr(cc.crypto, "is_configured", lambda: True)
    monkeypatch.setattr(cc.crypto, "decrypt", lambda ct: "plain-refresh-token")
    monkeypatch.setattr(cc, "_revoke_at_google", lambda tok: calls.append(tok))

    assert _client(seeded).delete("/calendar/connection").status_code == 200
    assert calls == ["plain-refresh-token"]


def test_disconnect_survives_undecryptable_token(seeded, monkeypatch):
    """A ciphertext we can't decrypt skips the revoke but still deletes locally."""
    conn_id = _add_connection(seeded)
    calls: list[str] = []
    monkeypatch.setattr(cc.crypto, "is_configured", lambda: True)

    def _bad_decrypt(ct):
        raise ValueError("bad ciphertext")

    monkeypatch.setattr(cc.crypto, "decrypt", _bad_decrypt)
    monkeypatch.setattr(cc, "_revoke_at_google", lambda tok: calls.append(tok))

    assert _client(seeded).delete("/calendar/connection").status_code == 200
    assert not _connection_exists(conn_id)
    assert calls == []  # never reached the revoke with an undecryptable token


def test_revoke_at_google_swallows_transport_error(monkeypatch):
    """_revoke_at_google is best-effort: a network failure must not raise."""

    class _BoomClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            raise httpx.ConnectError("google unreachable")

    monkeypatch.setattr(cc.httpx, "Client", _BoomClient)
    # No exception escapes.
    cc._revoke_at_google("some-token")


# --- flag gate ---------------------------------------------------------------

def test_all_routes_404_when_flag_off(seeded, monkeypatch):
    _add_connection(seeded)
    monkeypatch.setattr(settings, "google_calendar_connect_enabled", False)
    client = _client(seeded)
    assert client.get("/calendar/status").status_code == 404
    assert client.get("/calendar/rules").status_code == 404
    assert client.put("/calendar/rules", json={"enabled": True, "scope": "all"}).status_code == 404
    assert client.get("/calendar/events").status_code == 404
    assert client.put("/calendar/events/x", json={"join": True}).status_code == 404
    assert client.delete("/calendar/connection").status_code == 404


# --- cross-workspace isolation (IDOR, NUM-1254 CTO ask 3) --------------------
#
# Every route filters on the caller's own ``workspace_id`` + ``user_id`` (from
# the NUM-457 principal), and the only client-supplied identifier
# (``google_event_id``) is always scoped to the caller's own connection. These
# negative tests pin that: a caller can never read, arm, or mutate another
# workspace's connection — the last CTO gate before this rides real traffic.

def test_status_never_leaks_other_workspace(seeded, victim):
    # Victim has a live connection; the caller (seeded) has none.
    _add_connection(victim)
    body = _client(seeded).get("/calendar/status").json()
    # The caller sees THEIR OWN absence of a connection, never the victim's.
    assert body == {
        "connected": False, "provider": None, "email": None, "connected_at": None,
    }


def test_rules_scoped_to_caller_workspace(seeded, victim):
    # Victim armed auto-join wide open; caller has its own fresh (OFF) connection.
    _add_connection(victim, enabled=True, scope="all")
    _add_connection(seeded)  # default: OFF / only_owned
    body = _client(seeded).get("/calendar/rules").json()
    # Caller reads ITS OWN rules, not the victim's enabled/all.
    assert body == {"enabled": False, "scope": "only_owned"}


def test_put_rules_cannot_reach_across_workspace(seeded, victim):
    victim_conn = _add_connection(victim, enabled=False, scope="only_owned")
    # Caller has no connection of its own -> even a valid body 404s and can never
    # fall through to the victim's row (there is no client-supplied id to abuse).
    r = _client(seeded).put(
        "/calendar/rules", json={"enabled": True, "scope": "all"}
    )
    assert r.status_code == 404
    # Victim's rules are untouched.
    db = SessionLocal()
    try:
        with with_unscoped():
            row = db.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == victim_conn
            ).one()
        assert row.auto_join_enabled is False
        assert row.auto_join_scope == "only_owned"
    finally:
        db.close()


def test_event_decision_cannot_mutate_other_workspace(seeded, victim):
    # Victim owns a "skip" decision for a shared google_event_id.
    victim_conn = _add_connection(victim)
    _client(victim).put("/calendar/events/evt-shared", json={"join": False})
    victim_rows = _decisions(victim_conn)
    assert len(victim_rows) == 1 and victim_rows[0].decision == "skip"

    # Caller writes the SAME client-supplied event id against its OWN connection.
    caller_conn = _add_connection(seeded)
    r = _client(seeded).put("/calendar/events/evt-shared", json={"join": True})
    assert r.status_code == 200

    # The write landed under the CALLER's connection only...
    caller_rows = _decisions(caller_conn)
    assert len(caller_rows) == 1 and caller_rows[0].decision == "join"
    # ...and the victim's decision for the identical id is untouched.
    victim_rows = _decisions(victim_conn)
    assert len(victim_rows) == 1 and victim_rows[0].decision == "skip"
