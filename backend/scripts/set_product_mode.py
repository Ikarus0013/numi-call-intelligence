#!/usr/bin/env python3
"""Product-mode admin CLI: flip a workspace between the sales-coaching app
and the dedicated meeting assistant (NUM-1152).

Background
----------
``workspaces.product_mode`` (NUM-1100, migration 0043) drives which
frontend shell a workspace loads: ``'sales'`` (the default for every new
signup) or ``'meeting'`` (the Fathom/Granola-style meeting assistant).
Nothing in the signup or onboarding flow sets ``'meeting'`` yet, so a
fresh Google/email signup always lands in the sales app. Until a proper
self-serve entry point exists, this thin CLI is the "one-command ops
step" for provisioning a demo or trial account into the meeting shell.

Usage (run inside the API container)
------------------------------------
Provision by the account's email (resolves the workspace automatically):

    docker compose exec api python scripts/set_product_mode.py \
        --email ruben@zaandata.com --mode meeting

Provision by workspace UUID (when the email maps to several workspaces):

    docker compose exec api python scripts/set_product_mode.py \
        --workspace <WORKSPACE_UUID> --mode meeting

``--mode`` defaults to ``meeting``. Pass ``--mode sales`` to flip back.

Raw-SQL fallback (no app container / psql only)
-----------------------------------------------
    UPDATE workspaces SET product_mode = 'meeting' WHERE id = '<uuid>';
    -- resolve the uuid by email first, if needed:
    SELECT w.id, w.name, w.product_mode
      FROM workspaces w
      JOIN workspace_members m ON m.workspace_id = w.id
      JOIN users u ON u.id = m.user_id
     WHERE u.email = 'ruben@zaandata.com';

Idempotency
-----------
Re-running for a workspace that is already in the requested mode is a
no-op (prints ``already`` and exits 0), so it is safe to run repeatedly.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

# Allow `python scripts/set_product_mode.py` to import the app package.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy.orm import Session  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.workspace import Workspace, WorkspaceMember  # noqa: E402

VALID_MODES = ("sales", "meeting")


class ResolveError(Exception):
    """Raised when an --email / --workspace argument cannot be resolved to a
    single workspace. Carries a human-readable message for the CLI."""


def resolve_workspace(
    db: Session,
    *,
    workspace_id: uuid.UUID | None = None,
    email: str | None = None,
) -> Workspace:
    """Resolve the target workspace from a UUID or an account email.

    UUID resolution is exact. Email resolution finds the user, then prefers
    their ``active_workspace_id`` (when they are still a member) and falls
    back to their single membership. An email that maps to several
    workspaces with no active one is ambiguous and raises ``ResolveError``
    listing the candidates, so the operator can re-run with ``--workspace``.
    """
    if (workspace_id is None) == (email is None):
        raise ResolveError("provide exactly one of workspace_id or email")

    if workspace_id is not None:
        ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if ws is None:
            raise ResolveError(f"workspace {workspace_id} not found")
        return ws

    normalized = email.strip().lower()
    user = db.query(User).filter(User.email == normalized).first()
    if user is None:
        # Emails are stored as-signed-up; fall back to a case-insensitive
        # match so operators don't have to know the exact casing.
        from sqlalchemy import func

        user = db.query(User).filter(func.lower(User.email) == normalized).first()
    if user is None:
        raise ResolveError(f"no user with email {email!r}")

    memberships = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.created_at.asc())
        .all()
    )
    if not memberships:
        raise ResolveError(
            f"user {email!r} has no workspace yet (abandoned onboarding?)"
        )

    # Prefer the user's active workspace when they are still a member of it.
    if user.active_workspace_id is not None:
        active = next(
            (m for m in memberships if m.workspace_id == user.active_workspace_id),
            None,
        )
        if active is not None:
            return db.query(Workspace).filter(
                Workspace.id == active.workspace_id
            ).first()

    if len(memberships) == 1:
        return db.query(Workspace).filter(
            Workspace.id == memberships[0].workspace_id
        ).first()

    ids = ", ".join(str(m.workspace_id) for m in memberships)
    raise ResolveError(
        f"user {email!r} belongs to multiple workspaces and has no active "
        f"one; re-run with --workspace <uuid>. Candidates: {ids}"
    )


def set_product_mode(db: Session, workspace: Workspace, mode: str) -> str:
    """Set ``workspace.product_mode`` to *mode*, returning the previous value.

    Commits the change. When the workspace is already in *mode* the value is
    unchanged and returned as-is (the caller detects the no-op by comparing
    the returned previous value to *mode*).
    """
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {VALID_MODES}, got {mode!r}")
    previous = workspace.product_mode
    if previous == mode:
        return previous
    workspace.product_mode = mode
    db.commit()
    db.refresh(workspace)
    return previous


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Set a workspace's product_mode (sales|meeting)."
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--workspace",
        type=uuid.UUID,
        help="Workspace UUID to update.",
    )
    target.add_argument(
        "--email",
        help="Account email; resolves to that user's workspace.",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="meeting",
        help="Target product mode (default: meeting).",
    )
    args = parser.parse_args()

    with SessionLocal() as db:
        try:
            ws = resolve_workspace(
                db, workspace_id=args.workspace, email=args.email
            )
        except ResolveError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

        previous = set_product_mode(db, ws, args.mode)
        if previous == args.mode:
            print(
                f"already: workspace {ws.id} ({ws.name!r}) is product_mode="
                f"{args.mode!r}; no change"
            )
            return 0

        print(
            f"OK: workspace {ws.id} ({ws.name!r}) product_mode "
            f"{previous!r} -> {args.mode!r}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
