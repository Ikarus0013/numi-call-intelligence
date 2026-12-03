"""app/api/me.py — protected identity + workspace routes (NUM-456, NUM-461).

Demonstrates the auth contract: the handler depends on
:func:`current_principal` and reads workspace context *only* from the
resolved :class:`Principal`, never from the URL or request body.

v2 endpoint (`/auth/v2/me`) returns the authenticated user's name/email
and the full list of workspaces they belong to, so the frontend workspace
switcher can be populated without a separate query.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.consent import CONSENT_COPY_VERSION
from app.api.deps import current_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.principal import Principal
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services import billing as billing_service

router = APIRouter()

# NUM-1332: NL pilots need Dutch as a real UI locale (the meeting sidebar and
# message bundles already ship nl). Keep this in lockstep with the Settings
# locale toggle and messages/{de,en,nl}.json.
_SUPPORTED_LOCALES = {"de", "en", "nl"}


# ---------------------------------------------------------------------------
# Legacy /me — kept for backwards compat while the frontend migrates
# ---------------------------------------------------------------------------


@router.get("/me")
def read_me(principal: Annotated[Principal, Depends(current_principal)]) -> dict:
    """Return the caller's identity and active workspace from the Principal."""
    return {
        "user_id": str(principal.user_id),
        "workspace_id": str(principal.workspace_id),
        "role": principal.role,
        "session_id": str(principal.session_id),
    }


# ---------------------------------------------------------------------------
# v2 /auth/v2/me — richer response used by frontend AuthContext
# ---------------------------------------------------------------------------


class WorkspaceInfo(BaseModel):
    id: str
    name: str
    role: str


class MeResponse(BaseModel):
    user_id: str
    name: str
    email: str
    locale: str | None
    workspace_id: str
    role: str
    session_id: str
    workspaces: list[WorkspaceInfo]
    consentAttested: bool
    consentRequiredCopyVersion: str
    # NUM-1100: 'sales' | 'meeting' — drives the (meet) frontend shell.
    productMode: str
    # NUM-1520: mirror of the backend SALES_SURFACE_ENABLED kill switch.
    # False means the legacy sales routers are unmounted, so the frontend
    # must keep every session in the (meet) shell regardless of productMode.
    salesSurfaceEnabled: bool
    # NUM-1739: the workspace's Paddle billing posture, resolved through the
    # SAME check the hard gate uses (app.services.billing). Inlined here
    # rather than left to a separate GET /billing/subscription so the shell
    # can decide whether to paint the checkout gate on its first paint,
    # with no flash of product surface the gate would then 402.
    billing: dict


@router.get("/auth/v2/me", response_model=MeResponse)
def read_me_v2(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> MeResponse:
    """Return the caller's full identity, active workspace, and workspace list.

    Used by the frontend :class:`AuthContext` after login/refresh to populate
    user info and the workspace-switcher dropdown without an extra round-trip.
    """
    user = db.query(User).filter(User.id == principal.user_id).first()
    if user is None:
        # Should never happen — current_principal already validated the user.
        from fastapi import HTTPException, status
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    # Fetch all workspace memberships for the user, joined to the workspace name.
    memberships = (
        db.query(WorkspaceMember, Workspace)
        .join(Workspace, WorkspaceMember.workspace_id == Workspace.id)
        .filter(WorkspaceMember.user_id == principal.user_id)
        .all()
    )

    workspaces = [
        WorkspaceInfo(id=str(wm.workspace_id), name=ws.name, role=wm.role)
        for wm, ws in memberships
    ]

    active_workspace = next(
        (ws for wm, ws in memberships if wm.workspace_id == principal.workspace_id),
        None,
    )
    consent_attested = bool(
        active_workspace is not None and active_workspace.consent_attested
    )
    product_mode = (
        active_workspace.product_mode
        if active_workspace is not None
        else settings.default_product_mode
    )

    billing_state = billing_service.resolve_billing_state(db, principal.workspace_id)

    return MeResponse(
        user_id=str(principal.user_id),
        name=user.name or user.email.split("@")[0],
        email=user.email,
        locale=user.locale,
        workspace_id=str(principal.workspace_id),
        role=principal.role,
        session_id=str(principal.session_id),
        workspaces=workspaces,
        consentAttested=consent_attested,
        consentRequiredCopyVersion=CONSENT_COPY_VERSION,
        productMode=product_mode,
        salesSurfaceEnabled=settings.sales_surface_enabled,
        billing=billing_service.billing_block(billing_state),
    )


# ---------------------------------------------------------------------------
# PATCH /users/me — Profile updates (NUM-756)
# ---------------------------------------------------------------------------


class UpdateMeRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    locale: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return v
        stripped = v.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped

    @field_validator("locale")
    @classmethod
    def locale_supported(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in _SUPPORTED_LOCALES:
            raise ValueError("locale must be one of: de, en, nl")
        return v


class UpdateMeResponse(BaseModel):
    user_id: str
    name: str
    email: str
    locale: str | None


@router.patch("/users/me", response_model=UpdateMeResponse)
def update_me(
    body: UpdateMeRequest,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> UpdateMeResponse:
    """Update the authenticated user's profile (name and/or locale).

    Email is intentionally not editable here — it is the auth identity
    and changing it would require a verification flow (out of scope for
    NUM-756). The 3 fields the Settings → Profile section can touch are
    name, locale, and (implicitly via /auth/password/change) password.
    """
    if body.name is None and body.locale is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one of `name` or `locale` must be provided.",
        )

    user = db.query(User).filter(User.id == principal.user_id).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if body.name is not None:
        user.name = body.name
    if body.locale is not None:
        user.locale = body.locale

    db.commit()
    db.refresh(user)

    return UpdateMeResponse(
        user_id=str(user.id),
        name=user.name,
        email=user.email,
        locale=user.locale,
    )
