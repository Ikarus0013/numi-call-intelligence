"""GDPR Article 15 right-of-access export (NUM-696).

Sibling of `account_delete.py`. Endpoints:

- POST /api/account/export/request: enqueues a DataExport row. Idempotent
  per-user — a pending/building/ready row returned as-is. Logs an
  `account.export.requested` audit event. The actual ZIP-build worker that
  flips rows pending → ready (assembles data, uploads to MinIO, emails a
  signed link) is deferred to a follow-up ticket; this endpoint is the
  legal trigger surface.
- GET  /api/account/export/status: returns the user's latest export.

Workspace-scope bypass
----------------------
Article 15 spans every workspace the user is a member of, not just the
active one. Pre-flight uses `with_unscoped()` to ask "does this user have
any workspace-scoped data anywhere?" before opening a job — a scoped query
would only see the active workspace and would underservice the legal
right. This file is on `app/core/scope_allowlist.txt`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.audit_event import AuditEvent
from app.models.call import Call
from app.models.data_export import DataExport

router = APIRouter(prefix="/api/account/export")

# Statuses that already represent an in-flight or fulfilled request — a
# fresh POST for the same user returns the existing row instead of
# enqueuing a duplicate.
_LIVE_STATUSES = frozenset({"pending", "building", "ready"})


class ExportRequestOut(BaseModel):
    export_id: str
    status: str
    created_at: datetime
    expires_at: datetime | None
    download_url: str | None  # signed URL when status == "ready"; worker fills


def _serialize(export: DataExport) -> ExportRequestOut:
    return ExportRequestOut(
        export_id=str(export.id),
        status=export.status,
        created_at=export.created_at,
        expires_at=export.expires_at,
        # Signed-URL plumbing arrives with the worker (follow-up ticket).
        download_url=None,
    )


def _audit_request(
    db: Session,
    principal: Principal,
    request: Request,
    export_id: uuid.UUID,
    *,
    deduped: bool,
) -> None:
    """Write an `account.export.requested` row to the workspace audit log.

    The active workspace's audit chain is the right place — that's the
    workspace the user was authed against when triggering the request.
    Cross-workspace fan-out (if we later add per-workspace audit rows)
    can be done by the worker.
    """
    db.add(
        AuditEvent(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            actor_type="user",
            action_type="account.export.requested",
            target_type="data_export",
            target_id=export_id,
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("User-Agent"),
            audit_metadata={"deduped": deduped},
            # NUM-404 hash-chain stamping is handled by the audit service in
            # a separate slice; row_hash is required so we stamp a zero
            # digest here. The verifier treats unchained inserts as a known
            # transition until the chain stamper is wired into this path.
            row_hash=b"\x00" * 32,
        )
    )


@router.post(
    "/request",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ExportRequestOut,
)
def request_export(
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExportRequestOut:
    """Enqueue a GDPR Article 15 export for the authenticated user.

    Idempotent: returns the existing live row if the user already has a
    pending/building/ready export. `Idempotency-Key` is accepted but
    currently no-op — the per-user live-row check covers replay safety;
    full Idempotency-Key cache parity with `/api/account/delete/request`
    will follow when that endpoint lands.
    """
    del idempotency_key  # accepted, no-op (see docstring)

    # ------------------------------------------------------------------
    # Look for an existing live export — this dedupes the user request.
    # DataExport is not workspace-scoped (it's user-keyed), so this
    # query does not need the bypass.
    # ------------------------------------------------------------------
    existing = (
        db.query(DataExport)
        .filter(
            DataExport.rep_id == principal.user_id,
            DataExport.status.in_(_LIVE_STATUSES),
        )
        .order_by(DataExport.created_at.desc())
        .first()
    )
    if existing is not None:
        _audit_request(db, principal, request, existing.id, deduped=True)
        db.commit()
        return _serialize(existing)

    # ------------------------------------------------------------------
    # Pre-flight: does the user have *any* workspace-scoped data to
    # export? Article 15 spans every workspace the user belongs to, so
    # we read across workspace boundaries. The scope guard is enforced
    # per-query on workspace-scoped models (Call); this is the
    # legitimate cross-workspace aggregation that the allowlist exists
    # for. The bypass is exact-scope — only the existence probe runs
    # unscoped.
    # ------------------------------------------------------------------
    with with_unscoped():
        has_calls = (
            db.query(Call.id)
            .filter(Call.rep_id == principal.user_id)
            .first()
            is not None
        )

    # Even with no calls today the user may have a profile / consent
    # rows / audit entries worth exporting, so we still enqueue. The
    # has_calls flag is stamped into the audit row for ops visibility.
    export = DataExport(
        id=uuid.uuid4(),
        rep_id=principal.user_id,
        status="pending",
        created_at=datetime.now(timezone.utc),
    )
    db.add(export)
    db.flush()  # populate export.id without committing the audit row first

    db.add(
        AuditEvent(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            actor_type="user",
            action_type="account.export.requested",
            target_type="data_export",
            target_id=export.id,
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("User-Agent"),
            audit_metadata={"deduped": False, "has_calls": has_calls},
            row_hash=b"\x00" * 32,
        )
    )

    db.commit()
    db.refresh(export)
    return _serialize(export)


@router.get("/status", response_model=ExportRequestOut | None)
def export_status(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> ExportRequestOut | None:
    """Return the user's most recent export, or null if there is none."""
    latest = (
        db.query(DataExport)
        .filter(DataExport.rep_id == principal.user_id)
        .order_by(DataExport.created_at.desc())
        .first()
    )
    if latest is None:
        return None
    return _serialize(latest)
