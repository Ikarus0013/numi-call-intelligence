"""Workspace-scoped Transcript repo helpers (NUM-396).

`transcripts` carries the full call text, so every read must be filtered
by ``workspace_id``. The scope guard in :mod:`app.core.scope` enforces
this; these helpers are the sanctioned read path for request handlers
that have a :class:`~app.core.auth.Principal`. Background jobs that
legitimately have no workspace context use the scope-guard bypass
instead (see ``scope_allowlist.txt``).
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.models.transcript import Transcript


def get_by_call_id(
    workspace_id: uuid.UUID, call_id: uuid.UUID, db: Session
) -> Transcript | None:
    """Return the transcript for ``call_id`` within this workspace, or None.

    A cross-tenant call_id (belonging to another workspace) returns None —
    an empty result, never an error or another tenant's row.
    """
    return (
        db.query(Transcript)
        .filter(
            Transcript.workspace_id == workspace_id,
            Transcript.call_id == call_id,
        )
        .first()
    )


def get(
    workspace_id: uuid.UUID, transcript_id: uuid.UUID, db: Session
) -> Transcript | None:
    """Return a transcript by id within this workspace, or None."""
    return (
        db.query(Transcript)
        .filter(
            Transcript.workspace_id == workspace_id,
            Transcript.id == transcript_id,
        )
        .first()
    )
