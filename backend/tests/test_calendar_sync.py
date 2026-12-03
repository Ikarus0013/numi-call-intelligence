"""Tests for the Google Calendar sync service (NUM-1249).

Pins the contract the auto-join dispatcher (NUM-1251) will depend on:

  * link extraction resolves Meet (conferenceData / hangoutLink) and Teams
    (description) links to the same (platform, native_meeting_id) the Vexa
    orchestrator would — and leaves platform unset for unknown hosts;
  * a first sync does a time-window pull and stores the returned syncToken;
  * a multi-page full sync threads nextPageToken across GETs, returns every
    page's items, and advances the cursor to the final page's nextSyncToken;
  * a second sync uses that token on the *incremental* path (syncToken, no
    timeMin) and advances the cursor — the syncToken path is covered here;
  * a stale syncToken (410) falls back to a full time-window resync;
  * a revoked refresh token marks the connection revoked and raises.

Google is faked with a scripted httpx.Client, exactly like
test_google_calendar_connect.py. The DB is real (transactional per the shared
fixtures), like test_bot_invite.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet

import app.services.calendar.sync as sync_mod
from app.core import crypto
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.scope import with_unscoped
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.models.workspace import Workspace
from app.services.calendar import (
    CalendarSyncError,
    detect_platform,
    extract_meeting_link,
    load_active_connections,
    parse_meeting,
    sync_connection,
)
from app.services.calendar.meeting_link import known_host

_MEET_URL = "https://meet.google.com/abc-defg-hij"
_TEAMS_URL = (
    "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
)


# --- fake Google -------------------------------------------------------------


class _Resp:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


class _FakeClient:
    """Scripted drop-in for httpx.Client: one token response, a FIFO queue of
    events.list responses, and a record of every GET's params."""

    token_response: _Resp | None = None
    event_responses: list[_Resp] = []
    get_calls: list[dict] = []
    post_calls: list[dict] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, **kw):
        _FakeClient.post_calls.append(kw.get("data", {}))
        assert _FakeClient.token_response is not None, "no fake token response set"
        return _FakeClient.token_response

    def get(self, url, **kw):
        _FakeClient.get_calls.append(kw.get("params", {}))
        assert _FakeClient.event_responses, "no fake events.list response left"
        return _FakeClient.event_responses.pop(0)


_FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    monkeypatch.setattr(sync_mod.httpx, "Client", _FakeClient)
    monkeypatch.setattr(settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(settings, "calendar_token_enc_key", _FERNET_KEY)
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    _FakeClient.token_response = _Resp(200, {"access_token": "ya29.fake-access"})
    _FakeClient.event_responses = []
    _FakeClient.get_calls = []
    _FakeClient.post_calls = []
    yield
    _FakeClient.event_responses = []
    _FakeClient.get_calls = []
    _FakeClient.post_calls = []


# --- DB seed -----------------------------------------------------------------


@pytest.fixture()
def connection():
    """A committed, connected GoogleCalendarConnection with a real encrypted
    refresh token. Cleaned up (with its workspace/user) on teardown."""
    db = SessionLocal()
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    conn_id = uuid.uuid4()
    try:
        ws = Workspace(
            id=ws_id, name="WS", slug=f"s-{uuid.uuid4().hex[:8]}",
            consent_attested=True, consent_copy_version="2026-05-v1",
        )
        db.add(ws)
        db.flush()
        db.add(User(
            id=user_id, email=f"cal-{uuid.uuid4().hex[:8]}@example.com",
            name="Cal", role="rep", password_hash="x", token_version=1,
        ))
        db.flush()
        db.add(GoogleCalendarConnection(
            id=conn_id, workspace_id=ws_id, user_id=user_id, provider="google",
            refresh_token_ciphertext=crypto.encrypt("1//fake-refresh"),
            scopes="openid email https://www.googleapis.com/auth/calendar.events.readonly",
            status="connected",
        ))
        db.commit()
        yield {"ws": ws_id, "user": user_id, "conn": conn_id}
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(GoogleCalendarConnection).filter(
                    GoogleCalendarConnection.id == conn_id
                ).delete(synchronize_session=False)
                cleanup.query(User).filter(User.id == user_id).delete(
                    synchronize_session=False
                )
                cleanup.query(Workspace).filter(Workspace.id == ws_id).delete(
                    synchronize_session=False
                )
                cleanup.commit()
        finally:
            cleanup.close()
            db.close()


def _load(db, ids) -> GoogleCalendarConnection:
    return (
        db.query(GoogleCalendarConnection)
        .filter(
            GoogleCalendarConnection.workspace_id == ids["ws"],
            GoogleCalendarConnection.user_id == ids["user"],
            GoogleCalendarConnection.provider == "google",
        )
        .first()
    )


# --- link extraction (pure) --------------------------------------------------


def test_detect_platform_mirrors_orchestrator():
    assert detect_platform(_MEET_URL) == ("google_meet", "abc-defg-hij")
    # NUM-1600: Teams resolves to the thread id, matching what the orchestrator
    # derives from the same URL. The two must agree — they are one contract split
    # across two deployables.
    assert detect_platform(_TEAMS_URL) == ("teams", "19:meeting_abc@thread.v2")
    assert detect_platform("https://zoom.us/j/123") is None


def test_extract_meet_from_conference_data():
    ev = {
        "conferenceData": {
            "entryPoints": [
                {"entryPointType": "phone", "uri": "tel:+1-555"},
                {"entryPointType": "video", "uri": _MEET_URL},
            ]
        }
    }
    link = extract_meeting_link(ev)
    assert link.video_link == _MEET_URL
    assert link.platform == "google_meet"
    assert link.native_meeting_id == "abc-defg-hij"


def test_extract_meet_from_hangout_link_fallback():
    link = extract_meeting_link({"hangoutLink": _MEET_URL})
    assert link.platform == "google_meet"
    assert link.native_meeting_id == "abc-defg-hij"


def test_extract_teams_from_description():
    ev = {"description": f"Join here: {_TEAMS_URL} see you"}
    link = extract_meeting_link(ev)
    assert link.platform == "teams"
    # NUM-1600: the native id is the compact thread id, never the join URL. The
    # URL was the id until 09-07, and Vexa caps that field at 255 chars, so every
    # Teams invite carrying a ?context= payload 422'd before the bot ever started.
    assert link.native_meeting_id == "19:meeting_abc@thread.v2"
    assert link.video_link == _TEAMS_URL  # the URL itself is still carried


def test_teams_native_id_is_compact_slash_free_and_stable():
    # The three properties the dispatcher depends on: it posts this id to the
    # orchestrator, which posts it to Vexa (255 cap) and addresses
    # DELETE /bots/{platform}/{id} with it (single path segment).
    long_link = (
        "https://teams.microsoft.com/l/meetup-join/19%3ameeting_"
        + "N2Q4YzYzM2QtN2I5Yy00ZmE4LWE5ZmMtM2QxYjJhNGM1ZDZl" * 3
        + "%40thread.v2?context=%7b%22Tid%22%3a%22b3c1d2e4-5f67-8901%22%7d"
    )
    assert len(long_link) > 255
    for url in (
        long_link,
        _TEAMS_URL,
        "https://teams.microsoft.com/meet/9876543210123?p=Secret1",
        "https://teams.live.com/meet/9365954180100?p=Secret1",
        "https://teams.microsoft.com/l/meetup-join/19%3a" + "a" * 400 + "%40thread.tacv2",
        "https://teams.microsoft.com/" + "y" * 400,
    ):
        _, native_id = detect_platform(url)
        assert 0 < len(native_id) <= 255, url
        assert "/" not in native_id, url

    # Same meeting, two encodings -> one id, so a duplicate invite dedupes to one bot.
    assert detect_platform(long_link)[1] == detect_platform(
        long_link.replace("19%3ameeting_", "19%3Ameeting_"))[1]
    # A short link resolves to its own digits, matching what the orchestrator
    # derives from the same URL.
    assert detect_platform(
        "https://teams.live.com/meet/9365954180100?p=Secret1")[1] == "9365954180100"


def test_extract_unknown_host_from_conference_data_keeps_link_no_platform():
    # A structured conferencing link we don't route (Zoom): keep it for display,
    # but platform stays unset so the dispatcher never fabricates a join.
    ev = {
        "conferenceData": {
            "entryPoints": [{"entryPointType": "video", "uri": "https://zoom.us/j/999"}]
        }
    }
    link = extract_meeting_link(ev)
    assert link.video_link == "https://zoom.us/j/999"
    assert link.platform is None
    assert link.native_meeting_id is None


def test_description_scan_ignores_non_routable_urls():
    # Free-text description mining is restricted to routable hosts, so a random
    # (or Zoom) URL in the body is not mistaken for the meeting link.
    ev = {"description": "Notes: https://docs.acme.test/x and https://zoom.us/j/1"}
    link = extract_meeting_link(ev)
    assert link.video_link is None
    assert link.platform is None


def test_extract_no_link():
    link = extract_meeting_link({"summary": "Desk work"})
    assert link.video_link is None
    assert link.platform is None


# --- NUM-1337: the host check is an allowlist, not a substring test ------------
#
# Every payload below passed the old `any(host in url)` check and handed the bot
# an attacker-controlled URL to navigate. Anyone who knows a user's email address
# can put these in an invite description, so each must be REJECTED at every entry
# point: raw detection, description mining, and structured conferenceData.
#
# Mirrored in deploy/vexa-bot/orchestrator/test_orchestrator.py — the two host
# checks are deliberately duplicated, so their regression guards are too.

_SPOOFED_HOSTS = [
    "https://evil.com/teams.microsoft.com/l/meetup-join/x",     # host in the path
    "https://teams.microsoft.com.evil.com/l/meetup-join/19",    # suffix, not a subdomain
    "https://evil.com/?x=teams.microsoft.com",                  # host in the query
    "https://evil.com#teams.microsoft.com/l/meetup-join/1",     # host in the fragment
    "https://teams.microsoft.com@evil.com/l/x",                 # host as userinfo
    "https://evil.com%2fteams.microsoft.com/l/x",               # encoded separator
    "https://evil.com\\@teams.microsoft.com/l/x",               # Chromium reads \ as /
    "http://169.254.169.254/latest/meta-data#teams.microsoft.com",  # link-local, http
    "http://teams.microsoft.com/l/meetup-join/x",               # plain http
    "https://evil.com/meet.google.com/abc-defg-hij",            # Meet code in the path
    "https://meet.google.com.evil.com/abc-defg-hij",            # Meet suffix spoof
    "https://xn--evil-meet.google.com.attacker.test/abc-defg-hij",
]


@pytest.mark.parametrize("url", _SPOOFED_HOSTS)
def test_spoofed_host_is_rejected_everywhere(url):
    assert known_host(url) is None
    assert detect_platform(url) is None
    assert parse_meeting(url) is None


@pytest.mark.parametrize("url", _SPOOFED_HOSTS)
def test_spoofed_host_in_invite_description_yields_no_join(url):
    # The actual attack shape: a line of text in an unauthenticated invite.
    link = extract_meeting_link({"description": f"Join here: {url}"})
    assert link.video_link is None, url
    assert link.platform is None, url
    assert link.native_meeting_id is None, url


@pytest.mark.parametrize("url", _SPOOFED_HOSTS)
def test_spoofed_host_in_conference_data_is_not_routable(url):
    # A spoofed structured entry point keeps the link for display (so the event
    # is not silently blank) but must never resolve to a joinable platform.
    ev = {"conferenceData": {"entryPoints": [{"entryPointType": "video", "uri": url}]}}
    link = extract_meeting_link(ev)
    assert link.platform is None, url
    assert link.native_meeting_id is None, url


def test_uppercase_known_host_is_accepted():
    # Regression in the other direction: the old case-sensitive `in` check
    # silently DROPPED valid links whose host Google/Outlook wrote uppercase.
    upper_teams = "https://TEAMS.MICROSOFT.COM/l/meetup-join/19%3aabc"
    # Accepted (platform resolves); the id is the NUM-1600 compact form — this
    # link carries no thread id, so it takes the vendor's stable hash.
    assert detect_platform(upper_teams)[0] == "teams"
    assert len(detect_platform(upper_teams)[1]) == 16
    assert detect_platform("https://MEET.GOOGLE.COM/ABC-DEFG-HIJ") == (
        "google_meet",
        "abc-defg-hij",
    )


def test_real_subdomain_of_known_host_is_accepted():
    assert detect_platform("https://emea.teams.microsoft.com/l/x")[0] == "teams"
    assert detect_platform("https://teams.live.com/meet/9350")[0] == "teams"


def test_parse_meeting_rejects_url_smuggled_into_native_id():
    # For Teams the native id IS what Vexa navigates, so the explicit-id path
    # needs the same host check as the URL path.
    assert parse_meeting("", platform="teams",
                         native_meeting_id="https://evil.com/x") is None
    m = parse_meeting("", platform="teams", native_meeting_id="19:abc@thread.tacv2")
    assert m["native_meeting_id"] == "19:abc@thread.tacv2"


# --- sync flow ---------------------------------------------------------------


def _event(event_id: str, **extra) -> dict:
    base = {
        "id": event_id,
        "status": "confirmed",
        "summary": "Sync call",
        "start": {"dateTime": "2026-07-29T10:00:00+02:00"},
        "end": {"dateTime": "2026-07-29T10:30:00+02:00"},
        "organizer": {"email": "host@acme.test"},
        "attendees": [
            {"email": "host@acme.test"},
            {"email": "buyer@external.test"},
        ],
    }
    base.update(extra)
    return base


def test_first_sync_is_full_then_second_is_incremental(connection):
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)

    # First sync: no stored token -> time-window full sync, returns a Meet event.
    _FakeClient.event_responses = [
        _Resp(200, {
            "items": [_event("ev-1", conferenceData={
                "entryPoints": [{"entryPointType": "video", "uri": _MEET_URL}]
            })],
            "nextSyncToken": "tok-1",
        })
    ]
    db = SessionLocal()
    try:
        result = sync_connection(db, _load(db, connection), now=now)
    finally:
        db.close()

    assert result.full_resync is True
    assert result.next_sync_token == "tok-1"
    assert len(result.events) == 1
    ev = result.events[0]
    assert ev.google_event_id == "ev-1"
    assert ev.title == "Sync call"
    assert ev.platform == "google_meet"
    assert ev.native_meeting_id == "abc-defg-hij"
    assert ev.organizer == "host@acme.test"
    assert "buyer@external.test" in ev.attendees
    assert ev.start == datetime(2026, 7, 29, 8, 0, tzinfo=timezone.utc)

    # First request was a time-window list (timeMin set, no syncToken).
    first_params = _FakeClient.get_calls[0]
    assert "syncToken" not in first_params
    assert "timeMin" in first_params and "timeMax" in first_params

    # Cursor persisted on the connection.
    check = SessionLocal()
    try:
        assert _load(check, connection).sync_token == "tok-1"
    finally:
        check.close()

    # Second sync: stored token -> incremental path (syncToken, no timeMin).
    _FakeClient.get_calls = []
    _FakeClient.event_responses = [
        _Resp(200, {
            "items": [_event("ev-2", summary="Follow-up", hangoutLink=_MEET_URL)],
            "nextSyncToken": "tok-2",
        })
    ]
    db2 = SessionLocal()
    try:
        result2 = sync_connection(db2, _load(db2, connection), now=now)
    finally:
        db2.close()

    assert result2.full_resync is False
    assert result2.next_sync_token == "tok-2"
    inc_params = _FakeClient.get_calls[0]
    assert inc_params.get("syncToken") == "tok-1"
    assert inc_params.get("showDeleted") == "true"
    assert "timeMin" not in inc_params

    check2 = SessionLocal()
    try:
        assert _load(check2, connection).sync_token == "tok-2"
    finally:
        check2.close()


def test_full_sync_pages_through_multiple_pages(connection):
    """A full sync whose events.list spans two pages returns items from both,
    threads pageToken on the follow-up GET, and advances the cursor to the last
    page's nextSyncToken. The dispatcher (NUM-1251) relies on paging being
    complete, so this pins the multi-page contract _list_events already handles."""
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)

    # Page 1 carries a nextPageToken (no syncToken yet); page 2 closes the sync
    # with a nextSyncToken (no nextPageToken).
    _FakeClient.event_responses = [
        _Resp(200, {
            "items": [_event("ev-p1a"), _event("ev-p1b")],
            "nextPageToken": "page-2",
        }),
        _Resp(200, {
            "items": [_event("ev-p2a")],
            "nextSyncToken": "tok-final",
        }),
    ]
    db = SessionLocal()
    try:
        result = sync_connection(db, _load(db, connection), now=now)
    finally:
        db.close()

    # (a) Items from both pages are returned, in order.
    assert result.full_resync is True
    assert result.fetched_count == 3
    assert [ev.google_event_id for ev in result.events] == [
        "ev-p1a", "ev-p1b", "ev-p2a",
    ]

    # Two GETs were made.
    assert len(_FakeClient.get_calls) == 2
    first_params, second_params = _FakeClient.get_calls

    # (b) pageToken is threaded on the second GET only (page 1 has none), and the
    # second GET keeps the same full-sync shape (timeMin set, no syncToken).
    assert "pageToken" not in first_params
    assert second_params.get("pageToken") == "page-2"
    assert "timeMin" in second_params
    assert "syncToken" not in second_params

    # (c) The cursor advances to the final page's nextSyncToken and is persisted.
    assert result.next_sync_token == "tok-final"
    check = SessionLocal()
    try:
        assert _load(check, connection).sync_token == "tok-final"
    finally:
        check.close()


def test_incremental_surfaces_cancellation(connection):
    """A cancelled event on the incremental path normalizes to is_cancelled."""
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    # Prime a stored token so we take the incremental branch.
    seed = SessionLocal()
    try:
        with with_unscoped():
            c = seed.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == connection["conn"]
            ).first()
            c.sync_token = "tok-prev"
            seed.commit()
    finally:
        seed.close()

    _FakeClient.event_responses = [
        _Resp(200, {
            "items": [{"id": "ev-gone", "status": "cancelled"}],
            "nextSyncToken": "tok-3",
        })
    ]
    db = SessionLocal()
    try:
        result = sync_connection(db, _load(db, connection), now=now)
    finally:
        db.close()

    assert result.full_resync is False
    assert len(result.events) == 1
    assert result.events[0].is_cancelled is True
    assert result.events[0].google_event_id == "ev-gone"


def test_stale_sync_token_falls_back_to_full(connection):
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    seed = SessionLocal()
    try:
        with with_unscoped():
            c = seed.query(GoogleCalendarConnection).filter(
                GoogleCalendarConnection.id == connection["conn"]
            ).first()
            c.sync_token = "stale-tok"
            seed.commit()
    finally:
        seed.close()

    # Incremental GET 410s, then the full resync GET succeeds.
    _FakeClient.event_responses = [
        _Resp(410, {"error": {"code": 410}}),
        _Resp(200, {"items": [_event("ev-x")], "nextSyncToken": "tok-fresh"}),
    ]
    db = SessionLocal()
    try:
        result = sync_connection(db, _load(db, connection), now=now)
    finally:
        db.close()

    assert result.full_resync is True
    assert result.next_sync_token == "tok-fresh"
    # Two GETs: the stale incremental one, then a time-window full one.
    assert _FakeClient.get_calls[0].get("syncToken") == "stale-tok"
    assert "timeMin" in _FakeClient.get_calls[1]
    assert "syncToken" not in _FakeClient.get_calls[1]


def test_revoked_refresh_token_marks_connection(connection):
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    _FakeClient.token_response = _Resp(400, {"error": "invalid_grant"})
    db = SessionLocal()
    try:
        with pytest.raises(CalendarSyncError) as excinfo:
            sync_connection(db, _load(db, connection), now=now)
        assert excinfo.value.revoked is True
    finally:
        db.close()

    check = SessionLocal()
    try:
        row = _load(check, connection)
        assert row.status == "revoked"
        # NUM-1340 item 5: the dead token is dropped, not retained.
        assert row.refresh_token_ciphertext is None
    finally:
        check.close()


def test_undecryptable_token_surfaces_as_revoked_not_500(connection, monkeypatch):
    """NUM-1340 item 3: rotating CALENDAR_TOKEN_ENC_KEY without keeping the
    previous key must NOT bubble a bare RuntimeError (which 500s GET
    /calendar/events and offers the user no recovery). It surfaces as a
    CalendarSyncError(revoked=True) so the connection flips and the UI prompts a
    reconnect; the undecryptable token is dropped."""
    # Rotate to a fresh primary with no previous — the stored ciphertext (written
    # under _FERNET_KEY) can no longer be decrypted.
    monkeypatch.setattr(
        settings, "calendar_token_enc_key", Fernet.generate_key().decode()
    )
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")

    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    db = SessionLocal()
    try:
        with pytest.raises(CalendarSyncError) as excinfo:
            sync_connection(db, _load(db, connection), now=now)
        assert excinfo.value.revoked is True
    finally:
        db.close()

    check = SessionLocal()
    try:
        row = _load(check, connection)
        assert row.status == "revoked"
        assert row.refresh_token_ciphertext is None
    finally:
        check.close()


def test_load_active_connections_returns_connected(connection):
    db = SessionLocal()
    try:
        rows = load_active_connections(db)
        assert any(r.id == connection["conn"] for r in rows)
    finally:
        db.close()
