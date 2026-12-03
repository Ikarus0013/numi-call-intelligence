"""Integration tests for the quota HTTP surface (NUM-670).

* ``GET /api/quota`` returns the quota block with the right numbers for
  a fresh workspace.
* ``POST /api/calls/upload`` returns 402 with the full plan-§3 response
  shape when the workspace is over the call cap.

The auth dependency for the calls upload still uses the legacy
``app.core.auth.get_principal`` resolver; for the quota router the
modern ``app.api.deps.current_principal`` is used. Both are stubbed via
``app.dependency_overrides`` so the tests don't need real JWTs.
"""

from __future__ import annotations

import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.auth import Principal as LegacyPrincipal
from app.core.auth import get_principal as legacy_get_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.principal import Principal as ModernPrincipal
from app.main import app
from app.models.workspace import Workspace


client = TestClient(app)


WORKSPACE_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")
USER_ID = uuid.UUID("55555555-5555-5555-5555-555555555555")


# ---------------------------------------------------------------------------
# Fake DB that returns a single configured Workspace from `query(Workspace)`
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeResult:
    def __init__(self, rowcount: int):
        self.rowcount = rowcount


class FakeDB:
    def __init__(self, *, workspace: Workspace | None = None):
        self._workspace = workspace
        self.executed_sql: list[str] = []
        self.commits = 0

    def query(self, model):
        if model is Workspace and self._workspace is not None:
            return _FakeQuery([self._workspace])
        return _FakeQuery([])

    # NUM-712: the 402 path legitimately stamps workspace bookkeeping
    # (last_quota_state transition + paywall_triggered_at) via raw UPDATEs
    # on the workspaces table and commits them before returning. Any other
    # raw SQL reaching the gated path would be a quota-gate bypass.
    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        assert "UPDATE workspaces" in sql, (
            f"Unexpected raw SQL on the gated upload path: {sql}"
        )
        self.executed_sql.append(sql)
        # rowcount=1 for the paywall stamp models the workspace's FIRST-ever
        # 402, the branch that fires the `paywall_triggered` analytics event.
        # NUM-1195: this branch used to 500 (a function-local analytics
        # re-import shadowed the module-level one across all of upload_call);
        # returning 1 here keeps that path exercised so it can't rot again.
        return _FakeResult(1)

    def commit(self):
        # Reached on the 402 path to persist the workspace stamps only.
        # add() below guarantees no Call row was staged for this commit.
        self.commits += 1

    # The security invariant: a gated workspace must never get a Call row
    # persisted. The handler's `db.add(call)` lives after the quota gate;
    # reaching it on a gated workspace means the gate ran too late.
    def add(self, *args, **kwargs):  # pragma: no cover — defensive only
        raise AssertionError("DB.add() should not be reached after a 402")


# ---------------------------------------------------------------------------
# Fixtures: override auth + db dependencies on the FastAPI app
# ---------------------------------------------------------------------------


def _principal_modern() -> ModernPrincipal:
    return ModernPrincipal(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="manager",
        session_id=uuid.uuid4(),
    )


def _principal_legacy() -> LegacyPrincipal:
    # Since NUM-719 the legacy Principal is a re-export of the v2 dataclass
    # (user_id / workspace_id / role / session_id).
    return LegacyPrincipal(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="manager",
        session_id=uuid.uuid4(),
    )


@pytest.fixture()
def override_quota_route_auth():
    """Stub `current_principal` for the GET /api/quota route."""
    from app.api.deps import current_principal

    app.dependency_overrides[current_principal] = _principal_modern
    yield
    app.dependency_overrides.pop(current_principal, None)


@pytest.fixture()
def override_calls_route_auth():
    """Stub `get_principal` for the POST /api/calls/upload route."""
    app.dependency_overrides[legacy_get_principal] = _principal_legacy
    yield
    app.dependency_overrides.pop(legacy_get_principal, None)


@pytest.fixture()
def use_db():
    """Returns a setter that swaps `get_db` for a FakeDB pointing at one ws."""
    holder: dict = {}

    def _set(workspace: Workspace) -> FakeDB:
        holder["db"] = FakeDB(workspace=workspace)
        app.dependency_overrides[get_db] = lambda: holder["db"]
        return holder["db"]

    yield _set
    app.dependency_overrides.pop(get_db, None)


def _fresh_workspace() -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        name="Fresh",
        plan="free",
        calls_processed=0,
        first_call_at=None,
        paywall_unlocked_at=None,
    )


def _gated_workspace() -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        name="Capped",
        plan="free",
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime(2026, 5, 17, 9, 14, 0, tzinfo=timezone.utc),
        paywall_unlocked_at=None,
    )


# ---------------------------------------------------------------------------
# GET /api/quota
# ---------------------------------------------------------------------------


def test_get_quota_returns_fresh_workspace_numbers(use_db, override_quota_route_auth):
    use_db(_fresh_workspace())
    resp = client.get(
        "/quota", headers={"Authorization": "Bearer override"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "calls_processed": 0,
        "calls_limit": settings.free_tier_call_limit,
        "first_call_at": None,
        "trial_ends_at": None,
    }


def test_get_quota_returns_iso_timestamps_for_started_workspace(
    use_db, override_quota_route_auth
):
    started = datetime(2026, 5, 17, 9, 14, 0, tzinfo=timezone.utc)
    ws = Workspace(
        id=WORKSPACE_ID,
        name="Started",
        plan="free",
        calls_processed=1,
        first_call_at=started,
        paywall_unlocked_at=None,
    )
    use_db(ws)
    resp = client.get(
        "/quota", headers={"Authorization": "Bearer override"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["calls_processed"] == 1
    assert body["first_call_at"] == "2026-05-17T09:14:00Z"
    assert body["trial_ends_at"] == "2026-05-24T09:14:00Z"


# ---------------------------------------------------------------------------
# POST /api/calls/upload — 402 when gated
# ---------------------------------------------------------------------------


def test_calls_upload_returns_402_with_full_body_when_over_cap(
    use_db, override_calls_route_auth, monkeypatch
):
    use_db(_gated_workspace())
    # First-ever 402 for the workspace (FakeDB.execute returns rowcount=1
    # for the paywall stamp) must fire the paywall_triggered event and still
    # return the full 402 body — this exact branch 500'd before NUM-1195.
    events: list[tuple[str, dict]] = []
    from app.services import analytics as _analytics

    monkeypatch.setattr(
        _analytics, "capture", lambda event, **props: events.append((event, props))
    )
    resp = client.post(
        "/calls/upload",
        headers={"Authorization": "Bearer override"},
        files={"file": ("test.mp3", io.BytesIO(b"\x00\x00"), "audio/mpeg")},
    )
    assert resp.status_code == 402
    paywall_events = [props for event, props in events if event == "paywall_triggered"]
    assert len(paywall_events) == 1
    assert paywall_events[0]["workspace_id"] == str(WORKSPACE_ID)
    body = resp.json()
    assert body["error"] == "quota_exceeded"
    assert body["reason"] == "calls_exceeded"
    assert isinstance(body["message"], str) and body["message"]
    # quota block
    assert body["quota"]["calls_processed"] == settings.free_tier_call_limit
    assert body["quota"]["calls_limit"] == settings.free_tier_call_limit
    assert body["quota"]["first_call_at"] == "2026-05-17T09:14:00Z"
    assert body["quota"]["trial_ends_at"] == "2026-05-24T09:14:00Z"
    # paywall block
    assert body["paywall"]["cal_link"] == settings.paywall_cal_link
    assert body["paywall"]["embed_url"].endswith("embed=true")


def test_calls_upload_402_short_circuits_before_db_write(
    use_db, override_calls_route_auth
):
    """The FakeDB asserts on .add() — reaching it means the quota gate ran
    too late and we'd risk persisting a call from a gated workspace.

    NUM-712 made the 402 path commit workspace bookkeeping stamps
    (last_quota_state / paywall_triggered_at), so a commit IS expected —
    but only UPDATEs on the workspaces table may reach the DB, never a
    staged Call row."""
    fake = use_db(_gated_workspace())
    resp = client.post(
        "/calls/upload",
        headers={"Authorization": "Bearer override"},
        files={"file": ("test.mp3", io.BytesIO(b"\x00\x00"), "audio/mpeg")},
    )
    assert resp.status_code == 402
    # Every raw statement that ran was a workspaces-table stamp (execute()
    # asserts this too); no Call was added (add() would have raised).
    assert all("UPDATE workspaces" in sql for sql in fake.executed_sql)
