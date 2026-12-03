"""app/api/auth_v2.py — Auth endpoints v2 (NUM-458, plan §2 + §8).

Endpoints
---------
POST /auth/v2/register         Create user + workspace, queue verify email.
POST /auth/v2/login            Argon2id verify + bcrypt re-hash, rate-limit.
POST /auth/v2/refresh          Rotate session: revoke old, issue new tokens.
POST /auth/v2/logout           Revoke current session.
POST /auth/v2/switch-workspace Re-issue access token for a different workspace.

All endpoints that mutate session state use the synchronous SQLAlchemy
session (:func:`app.core.database.get_db`) for consistency with the rest
of the app.

Workspace-scope guard notes
----------------------------
``app.core.scope.with_unscoped()`` is used *only* in :func:`_refresh` when
looking up an :class:`AuthSession` by ``refresh_token_hash`` before the
workspace_id is known.  Every other query either targets non-scoped tables
(``users``, ``workspaces``, ``workspace_members``) or has the
``workspace_id`` filter supplied by the resolved :class:`Principal`.

This file is therefore listed in ``app/core/scope_allowlist.txt``.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core import rate_limit as rl
from app.core.config import is_force_onboarding_email, settings
from app.core.database import get_db
from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    TokenError,
    decode_refresh_token,
    hash_refresh_token,
    issue_access_token,
    issue_onboarding_token,
    issue_refresh_token,
)
from app.core.passwords import dummy_verify, hash_password, verify_password
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.auth_session import AuthSession, EmailVerificationToken
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/v2", tags=["auth-v2"])

# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    workspace_name: str
    name: str | None = None

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("password must be at least 8 characters")
        return v

    @field_validator("workspace_name")
    @classmethod
    def workspace_name_nonempty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("workspace_name must not be blank")
        return v.strip()


class LoginRequest(BaseModel):
    email: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    pass  # auth comes from the access token via Depends(current_principal)


class SwitchWorkspaceRequest(BaseModel):
    workspace_id: uuid.UUID


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    # NUM-783 test affordance: when set, the caller is routed through the
    # onboarding wizard on every login (access/refresh are empty in this
    # case). Drives the Bug-2 loop described in NUM-781.
    onboarding_token: str | None = None
    # NUM-1343: unverified-email signal for the login surface. `/login` does
    # NOT hard-block unverified users (register creates a workspace+membership
    # inline with email_verified_at=None, so blocking would lock out existing
    # accounts — a migration risk). Instead we allow the login and hand the FE
    # a flag so it can auto-surface the verification-resend affordance
    # (NUM-1330 A4) instead of silently dropping the user into the app.
    # None on the onboarding-token / test-affordance path where it is moot.
    email_verified: bool | None = None


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _to_429(exc: rl.RateLimitExceeded) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests — please try again later.",
        headers={"Retry-After": str(exc.retry_after)},
    )


def _caller_ip(request: Request) -> str:
    """Extract the client IP, falling back to '0.0.0.0' when unavailable."""
    if request.client:
        return request.client.host
    # Behind proxy: try X-Forwarded-For (first hop only)
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return "0.0.0.0"


def _issue_email_verification_token(
    db: Session, user_id: uuid.UUID
) -> str:
    """Generate and persist an email verification token; return the raw value."""
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    now = _now()
    token = EmailVerificationToken(
        user_id=user_id,
        token_hash=token_hash,
        expires_at=now + timedelta(hours=24),
    )
    db.add(token)
    return raw


def _create_session(
    db: Session,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    token_version: int,
    ip: str,
    ua: str | None,
) -> tuple[AuthSession, str, str]:
    """Create an auth_sessions row; return (session, raw_refresh, access_token)."""
    session_id = uuid.uuid4()
    now = _now()

    raw_refresh = issue_refresh_token(
        user_id=user_id,
        session_id=session_id,
        token_version=token_version,
        now=now,
    )
    refresh_hash = hash_refresh_token(raw_refresh)

    # Look up membership role for the access token.
    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
        .first()
    )
    role = member.role if member else "member"

    auth_session = AuthSession(
        id=session_id,
        user_id=user_id,
        workspace_id=workspace_id,
        refresh_token_hash=refresh_hash,
        ip=ip,
        ua=ua,
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(auth_session)

    access_token = issue_access_token(
        user_id=user_id,
        workspace_id=workspace_id,
        role=role,
        session_id=session_id,
        token_version=token_version,
        now=now,
    )
    return auth_session, raw_refresh, access_token


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/register", status_code=status.HTTP_204_NO_CONTENT)
def register(body: RegisterRequest, db: Session = Depends(get_db)) -> Response:
    """Create user + workspace + manager membership; issue verification token.

    Returns 204 No Content. The caller must verify their email separately.
    """
    # Duplicate email check (users is not workspace-scoped — no bypass needed).
    existing = db.query(User).filter(User.email == body.email).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    now = _now()
    user_id = uuid.uuid4()

    # Derive display name from email if not provided.
    display_name = (body.name or body.email.split("@")[0]).strip() or body.email

    user = User(
        id=user_id,
        email=body.email,
        name=display_name,
        role="manager",  # workspace creator → manager by convention
        password_hash=hash_password(body.password),
        token_version=1,
        email_verified_at=None,
    )
    db.add(user)
    db.flush()  # populate user.id before FK references

    workspace = Workspace(
        id=uuid.uuid4(),
        name=body.workspace_name,
        # NUM-1164: land new signups in the configured default surface
        # (meeting assistant by default). Reversible via DEFAULT_PRODUCT_MODE.
        product_mode=settings.default_product_mode,
        # NUM-772 Bug C: explicit — mirrors onboarding's signup-then-attest
        # flow. Workspaces start unattested; the owner attests after
        # signup via POST /api/workspaces/{id}/consent.
        consent_attested=False,
    )
    db.add(workspace)
    db.flush()

    member = WorkspaceMember(
        workspace_id=workspace.id,
        user_id=user_id,
        role="manager",
    )
    db.add(member)
    db.flush()

    raw_token = _issue_email_verification_token(db, user_id)

    db.commit()

    from app.core.posthog_client import capture as _posthog_capture
    from app.services.email_loops import send_verification_email

    send_verification_email(body.email, raw_token)
    _posthog_capture(
        distinct_id=user_id,
        event="user_registered",
        properties={"email": body.email, "workspace_id": str(workspace.id)},
    )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/login", response_model=TokenResponse)
def login(
    body: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Email + password login with argon2id verify and Redis rate-limiting.

    Rate-limit order (plan §8):
    1. Increment IP bucket (every attempt).
    2. Read email bucket (read-only pre-check).
    Both must pass before any DB or crypto work.

    Constant-time: the user-not-found path calls ``dummy_verify()`` so
    timing cannot distinguish "wrong password" from "unknown user".
    """
    ip = _caller_ip(request)

    # --- Rate-limit gate (plan §8) ---
    try:
        rl.check_ip(ip)
    except rl.RateLimitExceeded as exc:
        raise _to_429(exc)

    try:
        rl.check_email_limit(body.email)
    except rl.RateLimitExceeded as exc:
        raise _to_429(exc)

    # --- User lookup ---
    user = db.query(User).filter(User.email == body.email).first()

    if user is None:
        dummy_verify()  # constant-time: burn CPU as if verifying
        rl.record_email_failure(body.email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.password_hash:
        # Account exists but has no local password (SSO-only or not yet set).
        dummy_verify()
        rl.record_email_failure(body.email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        dummy_verify()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive.",
        )

    # --- Password verify ---
    ok, needs_rehash = verify_password(body.password, user.password_hash)
    if not ok:
        rl.record_email_failure(body.email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Success — reset email failure bucket.
    rl.reset_email_bucket(body.email)

    # Optional re-hash (bcrypt upgrade or param drift).
    if needs_rehash:
        try:
            user.password_hash = hash_password(body.password)
            db.flush()
        except Exception:
            log.exception("re-hash failed for user %s — continuing", user.id)

    # NUM-783 test affordance: force a configured email back through the
    # onboarding wizard on every login. We've already verified the password,
    # so the caller is genuinely this user — we just hand them an onboarding
    # token instead of a workspace session. No workspace flags are touched,
    # so toggling the env var off restores normal behaviour.
    if is_force_onboarding_email(user.email):
        if needs_rehash:
            db.commit()
        onboarding_token = issue_onboarding_token(user_id=user.id, now=_now())
        return TokenResponse(
            access_token="",
            refresh_token="",
            onboarding_token=onboarding_token,
        )

    # --- Workspace resolution ---
    # NUM-772 Bug B: prefer the user's active_workspace_id (the workspace
    # they last attested + last operated in) when they are still a member.
    # Falling back to the oldest membership routes a multi-workspace user
    # into a stale / non-attested workspace, which then trips the consent
    # gate. Mirrors onboarding / switch-workspace / webhooks, which all
    # treat active_workspace_id as the source of truth.
    member = None
    if user.active_workspace_id is not None:
        member = (
            db.query(WorkspaceMember)
            .filter(
                WorkspaceMember.user_id == user.id,
                WorkspaceMember.workspace_id == user.active_workspace_id,
            )
            .first()
        )
    if member is None:
        member = (
            db.query(WorkspaceMember)
            .filter(WorkspaceMember.user_id == user.id)
            .order_by(WorkspaceMember.created_at.asc())
            .first()
        )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User has no workspace membership.",
        )

    # --- Create session and issue tokens ---
    ua = request.headers.get("User-Agent")
    _, raw_refresh, access_token = _create_session(
        db,
        user_id=user.id,
        workspace_id=member.workspace_id,
        token_version=user.token_version,
        ip=ip,
        ua=ua,
    )

    # NUM-711: emit `app_first_opened` once per rep, gated on the atomic
    # CAS over users.first_session_at. Workspace is resolved from the
    # membership we just looked up so the event ships with the workspace
    # group + consent flag.
    from app.models.workspace import Workspace
    from app.services.activation import stamp_first_session

    ws = db.get(Workspace, member.workspace_id)
    if ws is not None:
        stamp_first_session(
            db,
            user_id=user.id,
            workspace_id=member.workspace_id,
            plan=ws.plan,
            consent_attested=bool(ws.consent_attested),
        )

    db.commit()

    # NUM-1343: surface verification state so the FE can auto-open the
    # resend affordance for unverified users without a second round-trip.
    return TokenResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        email_verified=user.email_verified_at is not None,
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh(
    body: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Rotate a refresh token: revoke old session, issue new session + tokens.

    The old refresh token becomes invalid immediately.  Presenting a revoked
    refresh token returns 401.

    ``with_unscoped()`` is used to look up the session before the
    workspace_id is known.
    """
    # 1. Decode and validate the refresh JWT.
    try:
        claims = decode_refresh_token(body.refresh_token)
    except TokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        session_id = uuid.UUID(claims["session_id"])
        user_id = uuid.UUID(claims["sub"])
        token_version = int(claims["token_version"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token is missing required claims.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 2. Look up session by id + hash.  Needs with_unscoped() because we
    #    do not yet know workspace_id (not in refresh JWT).
    token_hash = hash_refresh_token(body.refresh_token)

    with with_unscoped():
        old_session = (
            db.query(AuthSession)
            .filter(
                AuthSession.id == session_id,
                AuthSession.refresh_token_hash == token_hash,
            )
            .first()
        )

    if old_session is None or old_session.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked or does not exist.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if old_session.expires_at <= _now():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 3. Validate token_version (revocation on password change).
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or user.token_version != token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 3b. NUM-1490: a deactivated account must not keep rotating sessions —
    # without this check a user with is_active=False could refresh forever
    # while every API call 403s. Machine-readable detail: the web app maps it
    # to the "deactivated" sign-out reason the desktop shell surfaces.
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="account_deactivated",
        )

    # 4. Revoke old session atomically before creating the new one.
    old_session.revoked_at = _now()
    db.flush()

    # 5. Create new session in the same workspace.
    workspace_id = old_session.workspace_id
    ua = request.headers.get("User-Agent")
    ip = _caller_ip(request)
    _, raw_refresh, access_token = _create_session(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        token_version=token_version,
        ip=ip,
        ua=ua,
    )
    db.commit()

    return TokenResponse(access_token=access_token, refresh_token=raw_refresh)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> Response:
    """Revoke the current session.  Requires a valid access token."""
    auth_session = (
        db.query(AuthSession)
        .filter(
            AuthSession.id == principal.session_id,
            AuthSession.workspace_id == principal.workspace_id,
        )
        .first()
    )

    if auth_session is not None and auth_session.revoked_at is None:
        auth_session.revoked_at = _now()
        db.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/switch-workspace", response_model=AccessTokenResponse)
def switch_workspace(
    body: SwitchWorkspaceRequest,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> AccessTokenResponse:
    """Re-issue access token scoped to a different workspace.

    The caller must be a member of the target workspace.  The refresh token
    is unchanged; only the access token (and the session's workspace_id) are
    updated.
    """
    # 1. Verify membership in the target workspace.
    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == body.workspace_id,
            WorkspaceMember.user_id == principal.user_id,
        )
        .first()
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not a member of the requested workspace.",
        )

    # 2. Update session's workspace_id so the new access token passes
    #    the current_principal workspace-match check.
    auth_session = (
        db.query(AuthSession)
        .filter(
            AuthSession.id == principal.session_id,
            AuthSession.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if auth_session is None or auth_session.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session is no longer valid.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_session.workspace_id = body.workspace_id
    db.flush()

    # 3. Re-issue access token with new workspace scope; keep session_id.
    user = db.query(User).filter(User.id == principal.user_id).first()
    token_version = user.token_version if user else principal.session_id  # fallback

    access_token = issue_access_token(
        user_id=principal.user_id,
        workspace_id=body.workspace_id,
        role=member.role,
        session_id=principal.session_id,
        token_version=user.token_version if user else 1,
    )

    db.commit()

    return AccessTokenResponse(access_token=access_token)
