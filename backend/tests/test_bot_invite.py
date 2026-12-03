"""Tests for the invite-Numi control/status proxy (NUM-1121, Phase C of NUM-1117).

The (meet) shell pastes a Teams link, watches an honest join-status, and sees the
captured meeting land in /meetings. This surface is the JWT-authed, workspace-
scoped proxy in front of the NUM-1119 orchestrator. Exercised end-to-end against a
real DB with the orchestrator itself faked, so we pin the contract that matters:

  * unconfigured orchestrator -> honest 503 (never a fake join);
  * a spawn persists a workspace-scoped invite and surfaces the honest state;
  * a poll maps the orchestrator's state verbatim (capturing, failed-with-reason);
  * an unreachable orchestrator marks the state stale, NOT failed;
  * a forgotten (404) live session becomes an honest failure, not a spinner;
  * one workspace can never read another's invite.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.bot_invite as bot_invite
from app.api.bot_invite import router as bot_invite_router
from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.user import User
from app.models.workspace import Workspace


# --- fake orchestrator -------------------------------------------------------

class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(
                f"{self.status_code}", request=None, response=None
            )


class _FakeClient:
    """Drop-in for httpx.Client. Dispatches to bot_invite.<test hook> so each test
    scripts the orchestrator's replies. Raises RequestError when the hook is None
    (simulates an unreachable box)."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def _dispatch(self, method, url):
        handler = _FakeClient.handler
        if handler is None:
            import httpx

            raise httpx.ConnectError("orchestrator unreachable")
        return handler(method, url)

    def post(self, url, **kw):
        return self._dispatch("POST", url)

    def get(self, url, **kw):
        return self._dispatch("GET", url)

    def delete(self, url, **kw):
        return self._dispatch("DELETE", url)

    # Set per-test: (method, url) -> _FakeResponse, or None to be unreachable.
    handler = None


@pytest.fixture(autouse=True)
def _wire_fake(monkeypatch):
    monkeypatch.setattr(bot_invite.httpx, "Client", _FakeClient)
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "http://orch.test")
    monkeypatch.setattr(settings, "vexa_orchestrator_key", "")
    _FakeClient.handler = None
    yield
    _FakeClient.handler = None


def _session(**overrides) -> dict:
    base = {
        "id": "sess-" + uuid.uuid4().hex[:8],
        "state": "joining",
        "raw_status": "requested",
        "error": None,
        "announce_posted": False,
        "announce_method": None,
    }
    base.update(overrides)
    return base


# --- seed --------------------------------------------------------------------

@pytest.fixture()
def seeded():
    db = SessionLocal()
    try:
        ws_a = Workspace(id=uuid.uuid4(), name="WS A", slug=f"a-{uuid.uuid4().hex[:8]}",
                         consent_attested=True, consent_copy_version="2026-05-v1")
        ws_b = Workspace(id=uuid.uuid4(), name="WS B", slug=f"b-{uuid.uuid4().hex[:8]}",
                         consent_attested=True, consent_copy_version="2026-05-v1")
        db.add(ws_a)
        db.add(ws_b)
        db.flush()
        user_a = User(id=uuid.uuid4(), email=f"a-{uuid.uuid4().hex[:8]}@example.com",
                      name="A", role="rep", password_hash="x", token_version=1)
        db.add(user_a)
        db.commit()
        ids = {"ws_a": ws_a.id, "ws_b": ws_b.id, "user_a": user_a.id}
        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(BotInvite).filter(
                    BotInvite.workspace_id.in_([ids["ws_a"], ids["ws_b"]])
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _client(workspace_id, user_id) -> TestClient:
    app = FastAPI()
    app.include_router(bot_invite_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=user_id, workspace_id=workspace_id,
            role="member", session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


# --- tests -------------------------------------------------------------------

def test_unconfigured_orchestrator_is_honest_503(seeded, monkeypatch):
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "")
    client = _client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/x"})
    assert r.status_code == 503
    assert "isn't available" in r.json()["detail"]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/teams.microsoft.com/l/meetup-join/x",
        "https://teams.microsoft.com.evil.com/l/meetup-join/19",
        "https://teams.microsoft.com@evil.com/l/x",
        "https://evil.com/meet.google.com/abc-defg-hij",
        "http://169.254.169.254/latest/meta-data#teams.microsoft.com",
        "https://zoom.us/j/123",
    ],
)
def test_spoofed_host_is_rejected_before_any_spawn(seeded, url):
    # NUM-1337: a host we don't route must never reach the orchestrator at all,
    # so the bot's browser is never pointed at an origin we didn't vet.
    def _explode(m, u):  # pragma: no cover — must never be called
        raise AssertionError("called the orchestrator for an unvetted host")

    _FakeClient.handler = _explode
    client = _client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meetings/invite", json={"meeting_url": url})
    assert r.status_code == 400, url
    assert "Google Meet or Microsoft Teams" in r.json()["detail"]


def test_create_persists_scoped_invite_and_surfaces_state(seeded):
    # NUM-1176: the orchestrator resolves the platform-native meeting id (and may
    # re-route the platform, e.g. a pasted Meet link); the invite must persist
    # what the ORCHESTRATOR said — that id is the capture->workspace binding key.
    sess = _session(
        state="joining",
        native_meeting_id="https://teams.microsoft.com/l/meetup-join/x",
        platform="teams",
    )
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meetings/invite", json={
        "meeting_url": "https://teams.microsoft.com/l/meetup-join/x", "title": "Acme"})
    assert r.status_code == 201
    body = r.json()
    assert body["state"] == "joining"
    assert body["session_id"] == sess["id"]
    assert body["title"] == "Acme"
    assert body["status_stale"] is False

    # Persisted and workspace-scoped.
    db = SessionLocal()
    try:
        with with_unscoped():
            row = db.query(BotInvite).filter(BotInvite.id == uuid.UUID(body["invite_id"])).one()
        assert row.workspace_id == seeded["ws_a"]
        assert row.session_id == sess["id"]
        assert row.native_meeting_id == "https://teams.microsoft.com/l/meetup-join/x"
    finally:
        db.close()


def test_poll_maps_capturing_and_consent(seeded):
    sess = _session(state="joining")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    # Now the bot is admitted + capturing, and announced consent in chat.
    _FakeClient.handler = lambda m, u: _FakeResponse(200, {"session": _session(
        id=sess["id"], state="capturing", raw_status="active",
        announce_posted=True, announce_method="chat")})
    r = client.get(f"/meetings/invite/{invite_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "capturing"
    assert body["announce_posted"] is True
    assert body["announce_method"] == "chat"
    assert body["status_stale"] is False


def test_failed_state_carries_reason(seeded):
    sess = _session(state="in_lobby")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    _FakeClient.handler = lambda m, u: _FakeResponse(200, {"session": _session(
        id=sess["id"], state="failed", raw_status="timeout",
        error="Not admitted within the lobby window (timed out).")})
    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "failed"
    assert "lobby" in body["error_reason"]


def test_unreachable_orchestrator_is_stale_not_failed(seeded):
    sess = _session(state="capturing", raw_status="active")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    _FakeClient.handler = None  # box unreachable
    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "capturing"  # last-known, NOT flipped to failed
    assert body["status_stale"] is True


def test_forgotten_session_becomes_honest_failure(seeded):
    sess = _session(state="capturing", raw_status="active")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    _FakeClient.handler = lambda m, u: _FakeResponse(404, {"detail": "unknown session"})
    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "failed"
    assert body["error_reason"]  # a reason, never a bare fail


def test_workspace_isolation(seeded):
    sess = _session(state="joining")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client_a = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client_a.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    # Workspace B (different principal) cannot read A's invite.
    client_b = _client(seeded["ws_b"], seeded["user_a"])
    r = client_b.get(f"/meetings/invite/{invite_id}")
    assert r.status_code == 404


def test_stop_tears_down_to_processing(seeded):
    sess = _session(state="capturing", raw_status="active")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = client.post("/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}).json()["invite_id"]

    _FakeClient.handler = lambda m, u: _FakeResponse(200, {"session": _session(
        id=sess["id"], state="processing", raw_status="stopping")})
    r = client.delete(f"/meetings/invite/{invite_id}")
    assert r.status_code == 200
    assert r.json()["state"] == "processing"


def test_invite_list_route_not_shadowed_in_real_app():
    """NUM-1547: the tests above build a private app with only bot_invite_router,
    so they can never see a registration-order bug in the REAL app. There,
    meetings_router's GET /meetings/{meeting_id} (uuid-typed) used to register
    first and captured the static GET /meetings/invite list route — every
    invite-list poll 422'd and the InviteNumi status card never refreshed.
    Starlette dispatches to the first FULL match in registration order, so pin
    that the winner for GET /meetings/invite is the invite list endpoint."""
    from starlette.routing import Match

    from app.main import app as real_app

    def _leaf_routes(router):
        # FastAPI >=0.139 keeps include_router() results as lazy _IncludedRouter
        # wrappers (no .endpoint); older versions flatten. Recurse in place so
        # registration order is preserved either way.
        for r in router.routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                yield from _leaf_routes(inner)
            else:
                yield r

    scope = {"type": "http", "method": "GET", "path": "/meetings/invite"}
    for route in _leaf_routes(real_app.router):
        match, _ = route.matches(scope)
        if match is Match.FULL:
            assert route.endpoint.__name__ == "list_invites", (
                f"GET /meetings/invite is handled by {route.endpoint.__name__} "
                f"({route.path}) — bot_invite_router must register before "
                "meetings_router"
            )
            return
    pytest.fail("no route matched GET /meetings/invite in the real app")


# --- NUM-1601: `processing` must reach a terminal state ----------------------
# Live 2026-09-07: a Google Meet invite finished and the transcript was produced,
# but the card stayed on "Meeting ended - processing the transcript" forever. The
# orchestrator's session had no path out of `processing` (probe: session 785822bf
# still ticking 26 min after the meeting ended) and nothing mapped the finished
# Meeting row back onto the invite.

def _stuck_in_processing(seeded, client, *, meeting_id=None, processing_at=None):
    """An invite parked in `processing`, exactly as the live row was."""
    sess = _session(state="capturing", raw_status="active")
    _FakeClient.handler = lambda m, u: _FakeResponse(201, {"session": sess})
    invite_id = client.post(
        "/meetings/invite", json={"meeting_url": "https://meet.google.com/uaz-ncrr-rij"}
    ).json()["invite_id"]

    db = SessionLocal()
    try:
        with with_unscoped():
            row = db.query(BotInvite).filter(BotInvite.id == uuid.UUID(invite_id)).one()
            row.last_state = "processing"
            row.meeting_id = meeting_id
            row.processing_at = processing_at
            db.commit()
    finally:
        db.close()

    # From here the orchestrator keeps reporting `processing` — the dead end.
    _FakeClient.handler = lambda m, u: _FakeResponse(
        200, {"session": _session(id=sess["id"], state="processing", raw_status=None)}
    )
    return invite_id


def _make_meeting(seeded, status, error_reason=None):
    db = SessionLocal()
    try:
        from app.models.meeting import Meeting

        meeting = Meeting(
            id=uuid.uuid4(), workspace_id=seeded["ws_a"],
            uploaded_by_user_id=seeded["user_a"], title="Numi capture",
            recording_key="meetings/x.wav", status=status, error_reason=error_reason,
        )
        with with_unscoped():
            db.add(meeting)
            db.commit()
        return meeting.id
    finally:
        db.close()


def test_processing_reaches_done_once_the_meeting_is_transcribed(seeded):
    client = _client(seeded["ws_a"], seeded["user_a"])
    meeting_id = _make_meeting(seeded, "done")
    invite_id = _stuck_in_processing(seeded, client, meeting_id=meeting_id)

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "done"
    # And the card can link to it instead of spinning next to a finished transcript.
    assert body["meeting_id"] == str(meeting_id)


def test_processing_stays_while_the_transcript_is_still_being_made(seeded):
    # Honest: the capture landed but there is no transcript yet, so we do NOT
    # claim done. The card links to the meeting so the wait is watchable.
    client = _client(seeded["ws_a"], seeded["user_a"])
    meeting_id = _make_meeting(seeded, "transcribing")
    invite_id = _stuck_in_processing(seeded, client, meeting_id=meeting_id)

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "processing"
    assert body["meeting_id"] == str(meeting_id)


def test_no_speech_capture_settles_the_invite(seeded):
    # A refused/silent capture is a real outcome with its own honest row.
    client = _client(seeded["ws_a"], seeded["user_a"])
    meeting_id = _make_meeting(seeded, "no_speech", "No audio captured.")
    invite_id = _stuck_in_processing(seeded, client, meeting_id=meeting_id)

    assert client.get(f"/meetings/invite/{invite_id}").json()["state"] == "done"


def test_failed_pipeline_fails_the_invite_with_the_rows_reason(seeded):
    client = _client(seeded["ws_a"], seeded["user_a"])
    meeting_id = _make_meeting(seeded, "error", "Whisper ran out of memory.")
    invite_id = _stuck_in_processing(seeded, client, meeting_id=meeting_id)

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "failed"
    assert body["error_reason"] == "Whisper ran out of memory."


def test_processing_without_a_capture_times_out_honestly(seeded):
    # The bound that makes "spins forever" impossible. On timeout we say nothing
    # was captured — never a fake success.
    from datetime import datetime, timedelta, timezone

    client = _client(seeded["ws_a"], seeded["user_a"])
    stale = datetime.now(timezone.utc) - timedelta(
        seconds=bot_invite._CAPTURE_LANDING_TIMEOUT_S + 60
    )
    invite_id = _stuck_in_processing(seeded, client, processing_at=stale)

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "failed"
    assert "nothing was captured" in body["error_reason"].lower()
    assert body["meeting_id"] is None


def test_processing_within_the_budget_is_left_alone(seeded):
    from datetime import datetime, timedelta, timezone

    client = _client(seeded["ws_a"], seeded["user_a"])
    recent = datetime.now(timezone.utc) - timedelta(seconds=30)
    invite_id = _stuck_in_processing(seeded, client, processing_at=recent)

    assert client.get(f"/meetings/invite/{invite_id}").json()["state"] == "processing"


def test_landed_capture_beats_a_forgotten_session(seeded):
    # An orchestrator restart 404s the session, which reports "lost contact". If
    # the transcript is actually sitting in Meetings, that would be a lie.
    client = _client(seeded["ws_a"], seeded["user_a"])
    meeting_id = _make_meeting(seeded, "done")
    invite_id = _stuck_in_processing(seeded, client, meeting_id=meeting_id)
    _FakeClient.handler = lambda m, u: _FakeResponse(404, {})

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "done"
    assert body["meeting_id"] == str(meeting_id)


def test_untracked_legacy_invite_does_not_claim_a_failure_it_cannot_know(seeded):
    # Rows already stuck in `processing` when 0068 shipped have no processing_at
    # and no meeting link, so we genuinely do not know which way they went — one
    # of them (554362ce) belongs to a meeting whose transcript does exist.
    from datetime import datetime, timedelta, timezone

    client = _client(seeded["ws_a"], seeded["user_a"])
    invite_id = _stuck_in_processing(seeded, client, processing_at=None)

    db = SessionLocal()
    try:
        with with_unscoped():
            row = db.query(BotInvite).filter(BotInvite.id == uuid.UUID(invite_id)).one()
            row.updated_at = datetime.now(timezone.utc) - timedelta(
                seconds=bot_invite._CAPTURE_LANDING_TIMEOUT_S + 60
            )
            db.commit()
    finally:
        db.close()

    body = client.get(f"/meetings/invite/{invite_id}").json()
    assert body["state"] == "failed"  # terminal either way: it can never spin on
    # Hedged ("if a recording arrived..."), not the flat assertion we use when we
    # actually watched the whole handoff window.
    assert body["error_reason"] == bot_invite._LOST_TRACK_REASON
    assert body["error_reason"] != bot_invite._NO_CAPTURE_REASON
