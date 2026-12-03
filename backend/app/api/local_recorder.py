"""Local tab-recorder presence signal (NUM-1251, back-off half of NUM-1104).

NUM-1104's browser recorder produces no server-side row until it uploads (after
it stops), so the auto-dispatch poller had no way to know a human was already
recording a workspace's meeting locally. These two JWT-authed endpoints let the
recorder announce that it is live, so the poller backs off (local recorder wins,
NUM-1251):

  POST /meetings/local-recorder/heartbeat   {client_session_id}
      upsert a live session for the caller's workspace; call on record-start and
      then every ~30s while recording. The dispatcher treats a workspace with a
      recently-heartbeated, non-ended session as covered.
  POST /meetings/local-recorder/end         {client_session_id}
      mark the session ended (record stop/cancel). Idempotent — a missing or
      already-ended session is a no-op, and a stale heartbeat expires the session
      on its own if the tab dies without ever calling this.

The row is workspace-scoped; the poller's suppression is workspace-wide (it
cannot correlate a browser recording to a specific calendar event, so a live
local recording protects the whole workspace's near-term events for its window).
"""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth import get_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.local_recorder_session import LocalRecorderSession

router = APIRouter(prefix="/meetings/local-recorder", tags=["local-recorder"])


class RecorderSessionRef(BaseModel):
    # A stable, browser-minted id (e.g. crypto.randomUUID()) for one recording.
    client_session_id: str


class RecorderSessionView(BaseModel):
    client_session_id: str
    active: bool


def _clean_id(raw: str) -> str:
    return (raw or "").strip()[:200]


@router.post("/heartbeat", response_model=RecorderSessionView)
def heartbeat(
    body: RecorderSessionRef,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Register or refresh a live local-recorder session for this workspace."""
    now = datetime.now(timezone.utc)
    client_id = _clean_id(body.client_session_id)
    row = (
        db.query(LocalRecorderSession)
        .filter(
            LocalRecorderSession.workspace_id == principal.workspace_id,
            LocalRecorderSession.client_session_id == client_id,
        )
        .first()
    )
    if row is None:
        row = LocalRecorderSession(
            workspace_id=principal.workspace_id,
            user_id=principal.user_id,
            client_session_id=client_id,
            started_at=now,
            heartbeat_at=now,
        )
        db.add(row)
    else:
        # A heartbeat resurrects a session the user restarted under the same id.
        row.heartbeat_at = now
        row.ended_at = None
    db.commit()
    return RecorderSessionView(client_session_id=client_id, active=True)


@router.post("/end", response_model=RecorderSessionView)
def end(
    body: RecorderSessionRef,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Mark the local-recorder session ended (stop/cancel). Idempotent."""
    now = datetime.now(timezone.utc)
    client_id = _clean_id(body.client_session_id)
    row = (
        db.query(LocalRecorderSession)
        .filter(
            LocalRecorderSession.workspace_id == principal.workspace_id,
            LocalRecorderSession.client_session_id == client_id,
        )
        .first()
    )
    if row is not None and row.ended_at is None:
        row.ended_at = now
        db.commit()
    return RecorderSessionView(client_session_id=client_id, active=False)
