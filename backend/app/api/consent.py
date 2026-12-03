"""app/api/consent.py — workspace consent attestation (NUM-583, NUM-413).

Owners attest to a versioned data-processing copy before any
workspace-scoped route returns 200. The attestation is captured both
on the workspace (read-hot for the gate middleware in
:mod:`app.core.consent_gate`) and as an append-only ledger row
(`consent_attestations`) for audit / right-to-erasure response.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.consent_attestation import ConsentAttestation
from app.models.workspace import Workspace

# Authoritative consent copy version, surfaced via /me as
# `consentRequiredCopyVersion`. Bump when the displayed copy changes.
#
# LOCKSTEP (NUM-1455): this MUST equal CONSENT_TEXT_VERSION in the frontend's
# components/consent/consentCopy.ts — the single source of truth for the copy
# both the onboarding wizard and the post-login AttestationModal render. The
# 2026-08-12 bump folds in the one-time recorder-responsibility clause
# (NUM-1451, NUM-1449 revised ruling). Existing attestations are NOT
# invalidated: the consent gate keys on the `consent_attested` boolean, not on
# a version match, so bumping this never forces anyone to re-attest.
CONSENT_COPY_VERSION = "consent.v2.2026-08-12"

router = APIRouter(prefix="/api/workspaces", tags=["consent"])


class AttestConsentRequest(BaseModel):
    copyVersion: str = Field(min_length=1, max_length=64)
    locale: str = Field(min_length=2, max_length=16)


class WorkspaceConsentOut(BaseModel):
    id: str
    name: str
    consent_attested: bool
    consent_attested_at: datetime | None
    consent_copy_version: str | None


def _client_ip(request: Request) -> str | None:
    # Trust the immediate hop in dev; the production ingress strips
    # external X-Forwarded-For headers and sets its own.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


@router.post(
    "/{workspace_id}/consent",
    response_model=WorkspaceConsentOut,
    status_code=status.HTTP_200_OK,
)
def attest_consent(
    workspace_id: uuid.UUID,
    body: AttestConsentRequest,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> WorkspaceConsentOut:
    """Record consent attestation for the workspace.

    Owner-only. Writes the ledger row and flips the denormalised
    workspace flags in a single transaction so the gate middleware
    never sees a half-applied attestation.
    """
    # The principal's workspace_id is authoritative; the URL must match
    # so we can never attest on behalf of a workspace the caller is not
    # actively scoped to.
    if workspace_id != principal.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot attest consent for a workspace you are not scoped to",
        )
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a workspace manager can attest consent",
        )

    workspace = (
        db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    )
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found"
        )

    now = datetime.now(timezone.utc)
    attestation = ConsentAttestation(
        workspace_id=workspace.id,
        user_id=principal.user_id,
        attested_at=now,
        copy_version=body.copyVersion,
        locale=body.locale,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    db.add(attestation)

    workspace.consent_attested = True
    workspace.consent_attested_at = now
    workspace.consent_attested_by_user_id = principal.user_id
    workspace.consent_copy_version = body.copyVersion

    db.commit()
    db.refresh(workspace)

    return WorkspaceConsentOut(
        id=str(workspace.id),
        name=workspace.name,
        consent_attested=workspace.consent_attested,
        consent_attested_at=workspace.consent_attested_at,
        consent_copy_version=workspace.consent_copy_version,
    )
