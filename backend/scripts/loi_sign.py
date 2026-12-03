#!/usr/bin/env python3
"""LOI admin CLI: stamp ``workspaces.loi_signed_at`` and fire ``loi_signed``.

Run inside the API container once a Letter of Intent comes back signed:

    docker compose exec api python scripts/loi_sign.py \
        --workspace <WORKSPACE_UUID> \
        --doc-url https://docs.example.com/loi-<id>.pdf

The full LOI workflow (NUM-712 §4) is deferred until the LOI product
flow lands. This thin CLI exists so the analytics event fires correctly
once an LOI is actually counter-signed — until then it's the same
"manual SQL + a comment" pattern we use for one-off ops.

Idempotency
-----------
The UPDATE carries a ``WHERE loi_signed_at IS NULL`` guard. Re-running
the script for an already-signed workspace exits non-zero with a clear
message and does NOT re-fire the event.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa

# Allow `python scripts/loi_sign.py` to import the app package.
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.database import SessionLocal  # noqa: E402
from app.models.workspace import Workspace  # noqa: E402
from app.services import analytics  # noqa: E402


def _resolve_rep_id(db, workspace_id: uuid.UUID) -> str:
    """Pick a rep_id for the PostHog event.

    The event is workspace-scoped — the distinct_id is mostly cosmetic.
    We surface the earliest WorkspaceMember so the event has a stable
    actor identity in PostHog. Returns the literal "system" if no
    members exist (an LOI on a member-less workspace shouldn't really
    happen, but we don't want to crash on it).
    """
    row = db.execute(
        sa.text(
            """
            SELECT user_id
              FROM workspace_members
             WHERE workspace_id = :ws_id
             ORDER BY created_at ASC
             LIMIT 1
            """
        ),
        {"ws_id": workspace_id},
    ).first()
    return str(row[0]) if row else "system"


def main() -> int:
    parser = argparse.ArgumentParser(description="Mark a workspace's LOI as signed.")
    parser.add_argument(
        "--workspace",
        required=True,
        type=uuid.UUID,
        help="Workspace UUID whose LOI was counter-signed.",
    )
    parser.add_argument(
        "--doc-url",
        required=True,
        help="Public/storage URL of the signed LOI PDF.",
    )
    args = parser.parse_args()

    workspace_id: uuid.UUID = args.workspace
    doc_url: str = args.doc_url

    with SessionLocal() as db:
        ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if ws is None:
            print(f"ERROR: workspace {workspace_id} not found", file=sys.stderr)
            return 1

        # Idempotency guard: WHERE loi_signed_at IS NULL means rerunning
        # for an already-signed workspace is a no-op (rowcount 0).
        result = db.execute(
            sa.text(
                """
                UPDATE workspaces
                   SET loi_signed_at = NOW(),
                       loi_doc_url = :doc_url
                 WHERE id = :ws_id
                   AND loi_signed_at IS NULL
                """
            ),
            {"ws_id": workspace_id, "doc_url": doc_url},
        )
        if result.rowcount != 1:
            print(
                f"ERROR: workspace {workspace_id} already has loi_signed_at set "
                f"({ws.loi_signed_at!r}). Refusing to re-fire loi_signed.",
                file=sys.stderr,
            )
            return 2

        db.commit()
        db.refresh(ws)

        rep_id = _resolve_rep_id(db, workspace_id)
        signed_at_iso = (
            ws.loi_signed_at.astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
            if ws.loi_signed_at
            else datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )

        analytics.capture(
            "loi_signed",
            workspace_id=str(workspace_id),
            rep_id=rep_id,
            plan=ws.plan,
            consent_attested=ws.consent_attested,
            loi_doc_url=doc_url,
            signed_at=signed_at_iso,
        )

        print(
            f"OK: workspace {workspace_id} loi_signed_at={signed_at_iso} "
            f"loi_doc_url={doc_url}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
