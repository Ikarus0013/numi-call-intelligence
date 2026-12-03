#!/usr/bin/env python3
"""Mint a read-only meeting API token (NUM-1066).

Creates a long-lived, workspace-scoped, read-only ``numi_ro_`` bearer token for
the sovereign meeting read surface (`/mcp/v1/...` + the MCP server) and prints
the plaintext **once** — only its SHA-256 hash is persisted, so a lost token is
re-minted, never recovered.

Resolve the workspace by id, slug, or (exact) name. For the QA bundle this is
the seeded "Acme Demo" workspace that ``scripts/seed_staging_demo.py`` /
``scripts/seed_meetings.py`` provision:

    # on staging (inside the api container)
    docker compose exec -T api python scripts/mint_meeting_api_token.py \
        --workspace-name "Acme Demo" --name "QA / Claude"

    # or by slug / id
    python scripts/mint_meeting_api_token.py --workspace-slug acme-demo --name "QA"

List / revoke existing tokens:

    python scripts/mint_meeting_api_token.py --list --workspace-name "Acme Demo"
    python scripts/mint_meeting_api_token.py --revoke <token-id>
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import datetime, timezone

from app.core.api_token import (
    SCOPE_READ,
    SCOPE_WRITE,
    display_prefix,
    generate_token,
    hash_token,
)
from app.core.database import SessionLocal
from app.models.meeting_api_token import MeetingApiToken
from app.models.user import User
from app.models.workspace import Workspace


def _resolve_user(db, args):
    """Resolve the owning user for a write token (required for write scope)."""
    q = db.query(User)
    if args.user_id:
        return q.filter(User.id == args.user_id).first()
    if args.user_email:
        return q.filter(User.email == args.user_email).first()
    return None


def _resolve_workspace(db, args) -> Workspace:
    q = db.query(Workspace)
    if args.workspace_id:
        ws = q.filter(Workspace.id == args.workspace_id).first()
    elif args.workspace_slug:
        ws = q.filter(Workspace.slug == args.workspace_slug).first()
    elif args.workspace_name:
        ws = q.filter(Workspace.name == args.workspace_name).first()
    else:
        print("error: one of --workspace-id / --workspace-slug / --workspace-name is required", file=sys.stderr)
        sys.exit(2)
    if ws is None:
        print("error: workspace not found", file=sys.stderr)
        sys.exit(1)
    return ws


def _cmd_list(db, args) -> None:
    ws = _resolve_workspace(db, args)
    rows = (
        db.query(MeetingApiToken)
        .filter(MeetingApiToken.workspace_id == ws.id)
        .order_by(MeetingApiToken.created_at.desc())
        .all()
    )
    print(f"tokens for workspace {ws.name} ({ws.id}):")
    if not rows:
        print("  (none)")
    for r in rows:
        state = "REVOKED" if r.revoked_at else "active"
        last = r.last_used_at.isoformat() if r.last_used_at else "never"
        print(f"  {r.id}  {r.token_prefix}…  [{r.scope}/{state}]  name={r.name!r}  last_used={last}")


def _cmd_revoke(db, args) -> None:
    row = db.query(MeetingApiToken).filter(MeetingApiToken.id == args.revoke).first()
    if row is None:
        print("error: token not found", file=sys.stderr)
        sys.exit(1)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()
    print(f"revoked {row.id} ({row.token_prefix}…)")


def _cmd_mint(db, args) -> None:
    ws = _resolve_workspace(db, args)

    scope = args.scope
    created_by_user_id = None
    if scope == SCOPE_WRITE:
        # A write token attributes every uploaded meeting to a real user
        # (meetings.uploaded_by_user_id FK), so an owner is mandatory.
        user = _resolve_user(db, args)
        if user is None:
            print(
                "error: write scope requires --user-email or --user-id "
                "(the user uploads are attributed to)",
                file=sys.stderr,
            )
            sys.exit(2)
        created_by_user_id = user.id

    token = generate_token(scope)
    row = MeetingApiToken(
        workspace_id=ws.id,
        name=args.name,
        token_prefix=display_prefix(token),
        token_hash=hash_token(token),
        scope=scope,
        created_by_user_id=created_by_user_id,
    )
    db.add(row)
    db.commit()

    label = "Write-capable" if scope == SCOPE_WRITE else "Read-only"
    print("=" * 68)
    print(f"{label} meeting API token minted (SHOWN ONCE — copy it now):")
    print()
    print(f"  {token}")
    print()
    print(f"  token id   : {row.id}")
    print(f"  workspace  : {ws.name} ({ws.id})")
    print(f"  scope      : {scope}")
    print(f"  owner      : {created_by_user_id or '(none)'}")
    print(f"  name       : {args.name!r}")
    print("=" * 68)
    print("Use it as:  Authorization: Bearer <token>")
    if scope == SCOPE_WRITE:
        print("Against  :  POST /meetings/upload  (capture bot, NUM-1118)")
    else:
        print("Against  :  GET /mcp/v1/meetings ,  /mcp/v1/meetings/{id}/summary , …")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace-id")
    p.add_argument("--workspace-slug")
    p.add_argument("--workspace-name")
    p.add_argument("--name", default=None, help="human label for the token")
    p.add_argument(
        "--scope",
        choices=[SCOPE_READ, SCOPE_WRITE],
        default=SCOPE_READ,
        help="read (numi_ro_, MCP read surface) or write (numi_rw_, capture-bot upload)",
    )
    p.add_argument("--user-email", help="owning user for a write token")
    p.add_argument("--user-id", help="owning user id for a write token")
    p.add_argument("--list", action="store_true", help="list tokens for the workspace")
    p.add_argument("--revoke", metavar="TOKEN_ID", help="revoke a token by id")
    args = p.parse_args()

    db = SessionLocal()
    try:
        if args.revoke:
            _cmd_revoke(db, args)
        elif args.list:
            _cmd_list(db, args)
        else:
            _cmd_mint(db, args)
    finally:
        db.close()


if __name__ == "__main__":
    main()
