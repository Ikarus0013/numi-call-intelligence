"""app/api/invites.py — Rep invite endpoints (NUM-563 / NUM-401 / NUM-620).

Endpoints
---------
POST   /api/invites              (manager) create / re-issue an invite
GET    /api/invites?status=...   (manager) list invites for the workspace
DELETE /api/invites/{id}         (manager) revoke an invite
GET    /api/invites/preview/{token}  (public) verify token, return email+role
POST   /api/invites/activate     (public) consume token, create Rep + session
GET    /api/invites/{token}      (public, NUM-754) invite details for accept UI
POST   /api/invites/{token}/accept  (public, NUM-754) accept invite, create Rep + session
GET    /invites/{token}          (public, NUM-620, back-compat) details alias
POST   /invites/{token}/accept   (public, NUM-620, back-compat) accept alias

Security
--------
* HMAC-SHA256 suffix on tokens — cheap pre-DB signature gate, checked with
  :func:`hmac.compare_digest`.
* ``SELECT ... FOR UPDATE`` on the invite row during activate/accept to
  serialize concurrent calls so a single-use token cannot be consumed twice.
* IP rate-limit: 10 POST /api/invites/activate (and /invites/{token}/accept)
  per IP per 15 minutes.
* No user enumeration on ``POST /api/invites`` — if the email is already a
  registered user the route returns 200 silently and never writes a row.
* Accept endpoints return 409 if the email is taken before the invite is
  accepted (race window between issuance and activation).
* Activation password policy enforced in
  :func:`app.services.invite.validate_activation_password`.

Workspace resolution
--------------------
``workspace_id`` is stored on the invite row at creation time
(``principal.workspace_id`` from the inviting manager). The accept flow
uses it directly without re-resolving from the inviter's memberships.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core import rate_limit as rl
from app.core.database import get_db
from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)
from app.core.passwords import hash_password
from app.core.principal import Principal
from app.models.auth_session import AuthSession
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services.email_loops import send_invite_email
from app.services.invite import (
    InvitePasswordError,
    generate_invite_token,
    hash_invite_token,
    resolve_invite,
    validate_activation_password,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/invites", tags=["invites"])
public_router = APIRouter(prefix="/invites", tags=["invites"])

_INVITE_TTL = timedelta(days=14)
_ALLOWED_ROLES: frozenset[str] = frozenset({"rep", "manager"})


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class CreateInviteRequest(BaseModel):
    email: EmailStr
    role: Literal["rep", "manager"] | None = None


class InviteOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    status: Literal["active", "revoked", "accepted", "expired"]
    invited_by_rep_id: uuid.UUID
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class PreviewInviteOut(BaseModel):
    email: str
    role: str


class InviteDetailsOut(BaseModel):
    workspace_name: str
    inviter_name: str
    email: str


class ActivateInviteRequest(BaseModel):
    token: str
    password: str
    name: str


class AcceptInviteRequest(BaseModel):
    password: str
    name: str


class ActivateInviteResponse(BaseModel):
    access_token: str
    refresh_token: str
    role: str
    rep_id: uuid.UUID
    name: str
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _caller_ip(request: Request) -> str:
    if request.client:
        return request.client.host
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return "0.0.0.0"


def _require_manager(principal: Principal) -> None:
    """403 unless the caller is a manager in their active workspace."""
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager role required.",
        )


def _to_429(exc: rl.RateLimitExceeded) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests — please try again later.",
        headers={"Retry-After": str(exc.retry_after)},
    )


def _derive_status(
    invite: RepInvite, *, now: datetime
) -> Literal["active", "revoked", "accepted", "expired"]:
    if invite.revoked_at is not None:
        return "revoked"
    if invite.accepted_at is not None:
        return "accepted"
    if invite.expires_at <= now:
        return "expired"
    return "active"


def _to_out(invite: RepInvite, *, now: datetime) -> InviteOut:
    return InviteOut(
        id=invite.id,
        email=invite.email,
        role=invite.role,
        status=_derive_status(invite, now=now),
        invited_by_rep_id=invite.invited_by_rep_id,
        expires_at=invite.expires_at,
        accepted_at=invite.accepted_at,
        revoked_at=invite.revoked_at,
        created_at=invite.created_at,
    )


# ---------------------------------------------------------------------------
# POST /api/invites
# ---------------------------------------------------------------------------


@router.post("", response_model=InviteOut)
def create_invite(
    body: CreateInviteRequest,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> InviteOut:
    """Create or re-issue an invite. Manager-only.

    * No user enumeration: if the email is already a registered user, return
      200 silently with a sentinel-style empty payload-shaped response. The
      caller cannot tell the email is taken.
    * Idempotent on re-invite: any existing live invite for the email is
      revoked, then a fresh invite is created. End result is exactly one
      live invite per email.
    """
    _require_manager(principal)

    email_lower = body.email.lower()
    role = body.role or "rep"
    if role not in _ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="role must be 'rep' or 'manager'.",
        )

    # --- Silent no-op when email is already a registered user ---
    existing_user = (
        db.query(User).filter(User.email == email_lower).first()
    )
    if existing_user is not None:
        now = _now()
        # Return a synthetic "active" payload so callers cannot enumerate.
        return InviteOut(
            id=uuid.uuid4(),
            email=email_lower,
            role=role,
            status="active",
            invited_by_rep_id=principal.user_id,
            expires_at=now + _INVITE_TTL,
            accepted_at=None,
            revoked_at=None,
            created_at=now,
        )

    now = _now()

    # --- Revoke any prior live invite for this email (idempotent re-invite) ---
    prior = (
        db.query(RepInvite)
        .filter(
            RepInvite.email == email_lower,
            RepInvite.accepted_at.is_(None),
            RepInvite.revoked_at.is_(None),
        )
        .first()
    )
    if prior is not None:
        prior.revoked_at = now
        db.flush()  # release the partial unique index slot before inserting

    # --- Create new invite ---
    raw_token = generate_invite_token()
    token_hash = hash_invite_token(raw_token)

    invite = RepInvite(
        id=uuid.uuid4(),
        email=email_lower,
        role=role,
        invited_by_rep_id=principal.user_id,
        workspace_id=principal.workspace_id,
        token_hash=token_hash,
        expires_at=now + _INVITE_TTL,
        created_at=now,
    )
    db.add(invite)
    db.flush()

    db.commit()

    # --- Send activation email via Loops (NUM-784) ---
    # Same transport as onboarding-wizard invites (loops_tx_invite_id), so
    # there is one transactional vendor across all invite flows.
    inviter = db.query(User).filter(User.id == principal.user_id).first()
    inviter_name = (inviter.name if inviter else None) or "A Numi user"
    workspace = (
        db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    )
    workspace_name = workspace.name if workspace else "Numi"
    try:
        send_invite_email(
            email_lower,
            raw_token,
            inviter_name=inviter_name,
            workspace_name=workspace_name,
        )
    except Exception:  # pragma: no cover — never let email failure 500 the API
        log.exception("invite email send failed for %s", email_lower)

    return _to_out(invite, now=now)


# ---------------------------------------------------------------------------
# GET /api/invites
# ---------------------------------------------------------------------------


@router.get("", response_model=list[InviteOut])
def list_invites(
    principal: Annotated[Principal, Depends(current_principal)],
    invite_status: Annotated[
        Literal["active", "all"], Query(alias="status")
    ] = "active",
    db: Session = Depends(get_db),
) -> list[InviteOut]:
    """List invites issued by the calling manager.

    ``status=active`` (default) filters to invites that are not revoked,
    not consumed, and not expired. ``status=all`` returns the full history.
    """
    _require_manager(principal)
    now = _now()

    q = db.query(RepInvite).filter(
        RepInvite.invited_by_rep_id == principal.user_id
    )
    if invite_status == "active":
        q = q.filter(
            RepInvite.accepted_at.is_(None),
            RepInvite.revoked_at.is_(None),
            RepInvite.expires_at > now,
        )

    rows = q.order_by(RepInvite.created_at.desc()).all()
    return [_to_out(r, now=now) for r in rows]


# ---------------------------------------------------------------------------
# DELETE /api/invites/{id}
# ---------------------------------------------------------------------------


@router.delete("/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invite(
    invite_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> Response:
    """Revoke an invite. Manager-only and scoped to invites the caller issued."""
    _require_manager(principal)

    invite = (
        db.query(RepInvite)
        .filter(
            RepInvite.id == invite_id,
            RepInvite.invited_by_rep_id == principal.user_id,
        )
        .first()
    )
    if invite is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    if invite.revoked_at is None and invite.accepted_at is None:
        invite.revoked_at = _now()
        db.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# GET /api/invites/preview/{token}  (public)
# ---------------------------------------------------------------------------


@router.get("/preview/{token}", response_model=PreviewInviteOut)
def preview_invite(token: str, db: Session = Depends(get_db)) -> PreviewInviteOut:
    """Public: verify a token and return ``{email, role}`` for the invitee UI."""
    resolution = resolve_invite(db, token)
    if not resolution.ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )
    invite = resolution.invite  # type: ignore[assignment]
    return PreviewInviteOut(email=invite.email, role=invite.role)


# ---------------------------------------------------------------------------
# POST /api/invites/activate  (public)
# ---------------------------------------------------------------------------


@router.post("/activate", response_model=ActivateInviteResponse)
def activate_invite(
    body: ActivateInviteRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ActivateInviteResponse:
    """Public: consume an invite and create the Rep User + session.

    All DB work runs in a single transaction with ``SELECT ... FOR UPDATE``
    on the invite row so two concurrent activates cannot both succeed.
    """
    ip = _caller_ip(request)
    try:
        rl.check_invite_activate_ip(ip)
    except rl.RateLimitExceeded as exc:
        raise _to_429(exc)

    # --- Pre-DB signature gate ---
    from app.services.invite import verify_invite_signature

    if not verify_invite_signature(body.token):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    token_hash = hash_invite_token(body.token)

    # --- Lock the invite row for the duration of the activate tx ---
    invite = (
        db.query(RepInvite)
        .filter(RepInvite.token_hash == token_hash)
        .with_for_update()
        .first()
    )
    now = _now()
    if (
        invite is None
        or invite.revoked_at is not None
        or invite.accepted_at is not None
        or invite.expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    # --- Password policy ---
    try:
        validate_activation_password(body.password, email=invite.email)
    except InvitePasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

    # --- Race: email already a registered user ---
    existing = db.query(User).filter(User.email == invite.email).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    workspace_id = invite.workspace_id

    # --- Create Rep User + workspace membership ---
    name = body.name.strip() or invite.email.split("@", 1)[0]
    user_id = uuid.uuid4()
    user = User(
        id=user_id,
        email=invite.email,
        name=name,
        role=invite.role,
        password_hash=hash_password(body.password),
        token_version=1,
        email_verified_at=now,
        active_workspace_id=workspace_id,
    )
    db.add(user)
    db.flush()

    member_role = "manager" if invite.role == "manager" else "member"
    membership = WorkspaceMember(
        workspace_id=workspace_id,
        user_id=user_id,
        role=member_role,
    )
    db.add(membership)

    # --- Mark invite accepted (same tx as the user insert) ---
    invite.accepted_at = now
    db.flush()

    # --- Issue session ---
    session_id = uuid.uuid4()
    raw_refresh = issue_refresh_token(
        user_id=user_id,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )
    refresh_hash = hash_refresh_token(raw_refresh)
    auth_session = AuthSession(
        id=session_id,
        user_id=user_id,
        workspace_id=workspace_id,
        refresh_token_hash=refresh_hash,
        ip=ip,
        ua=request.headers.get("User-Agent"),
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(auth_session)

    access_token = issue_access_token(
        user_id=user_id,
        workspace_id=workspace_id,
        role=member_role,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )

    db.commit()

    return ActivateInviteResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        role=invite.role,
        rep_id=user_id,
        name=name,
    )


# ---------------------------------------------------------------------------
# GET /api/invites/{token}  +  /invites/{token}  (public, NUM-620 / NUM-754)
# ---------------------------------------------------------------------------


@router.get("/{token}", response_model=InviteDetailsOut)
@public_router.get("/{token}", response_model=InviteDetailsOut)
def get_invite(token: str, db: Session = Depends(get_db)) -> InviteDetailsOut:
    """Public: verify a token and return workspace name, inviter name, and invitee email."""
    resolution = resolve_invite(db, token)
    if not resolution.ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )
    invite = resolution.invite  # type: ignore[assignment]

    inviter = db.query(User).filter(User.id == invite.invited_by_rep_id).first()
    workspace = db.query(Workspace).filter(Workspace.id == invite.workspace_id).first()

    return InviteDetailsOut(
        workspace_name=workspace.name if workspace else "Unknown",
        inviter_name=inviter.name if inviter else "A Numi user",
        email=invite.email,
    )


# ---------------------------------------------------------------------------
# POST /api/invites/{token}/accept  +  /invites/{token}/accept  (NUM-620 / NUM-754)
# ---------------------------------------------------------------------------


@router.post("/{token}/accept", response_model=ActivateInviteResponse)
@public_router.post("/{token}/accept", response_model=ActivateInviteResponse)
def accept_invite(
    token: str,
    body: AcceptInviteRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ActivateInviteResponse:
    """Public: accept an invite and create the Rep User + session.

    Token is in the URL path. All DB work runs in a single transaction with
    ``SELECT ... FOR UPDATE`` so two concurrent accepts cannot both succeed.
    Sets ``active_workspace_id`` on the newly-created user.
    """
    ip = _caller_ip(request)
    try:
        rl.check_invite_activate_ip(ip)
    except rl.RateLimitExceeded as exc:
        raise _to_429(exc)

    from app.services.invite import verify_invite_signature

    if not verify_invite_signature(token):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    token_hash = hash_invite_token(token)

    invite = (
        db.query(RepInvite)
        .filter(RepInvite.token_hash == token_hash)
        .with_for_update()
        .first()
    )
    now = _now()
    if (
        invite is None
        or invite.revoked_at is not None
        or invite.accepted_at is not None
        or invite.expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    try:
        validate_activation_password(body.password, email=invite.email)
    except InvitePasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

    existing = db.query(User).filter(User.email == invite.email).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    workspace_id = invite.workspace_id

    name = body.name.strip() or invite.email.split("@", 1)[0]
    user_id = uuid.uuid4()
    user = User(
        id=user_id,
        email=invite.email,
        name=name,
        role=invite.role,
        password_hash=hash_password(body.password),
        token_version=1,
        email_verified_at=now,
        active_workspace_id=workspace_id,
    )
    db.add(user)
    db.flush()

    member_role = "manager" if invite.role == "manager" else "member"
    membership = WorkspaceMember(
        workspace_id=workspace_id,
        user_id=user_id,
        role=member_role,
    )
    db.add(membership)

    invite.accepted_at = now
    db.flush()

    session_id = uuid.uuid4()
    raw_refresh = issue_refresh_token(
        user_id=user_id,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )
    refresh_hash = hash_refresh_token(raw_refresh)
    auth_session = AuthSession(
        id=session_id,
        user_id=user_id,
        workspace_id=workspace_id,
        refresh_token_hash=refresh_hash,
        ip=ip,
        ua=request.headers.get("User-Agent"),
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(auth_session)

    access_token = issue_access_token(
        user_id=user_id,
        workspace_id=workspace_id,
        role=member_role,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )

    db.commit()

    return ActivateInviteResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        role=invite.role,
        rep_id=user_id,
        name=name,
    )
