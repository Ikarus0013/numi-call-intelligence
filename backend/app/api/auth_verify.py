"""app/api/auth_verify.py — Email verification + password reset endpoints (NUM-459).

Endpoints
---------
POST /auth/verify-email              Consume email verification token.
POST /auth/verify-email/resend       Re-issue verification email (always 204).
POST /auth/password/reset/request    Request password reset (always 204, no enumeration).
POST /auth/password/reset/confirm    Consume reset token, set new password, revoke all
                                     sessions, issue fresh session.

Security notes
--------------
* Tokens stored only as sha256(raw_token) — raw never persists in the DB.
* Token comparison uses hmac.compare_digest for constant-time safety.
* Password reset confirm bumps token_version → invalidates all existing JWT pairs.
* All auth_sessions deleted before issuing the new session.
  Requires with_unscoped() because auth_sessions is workspace-scoped;
  deletion must span all workspaces for the user.
* New password validation: min 12 chars + zxcvbn score ≥ 3.
* verify-email/resend and password/reset/request always return 204 regardless of
  whether the email exists (anti-enumeration).

Rate-limits (verify-email/resend)
----------------------------------
1 per 60 s and 5 per 24 h per email address.
Excess requests are silently discarded — the response is always 204 so callers
cannot distinguish "rate-limited" from "ok".

This file is listed in app/core/scope_allowlist.txt.
"""

from __future__ import annotations

import hashlib
import hmac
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
from app.core.database import get_db
from app.core.jwt import REFRESH_TOKEN_TTL, hash_refresh_token, issue_access_token, issue_onboarding_token, issue_refresh_token
from app.core.passwords import hash_password, verify_password
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.auth_session import AuthSession, EmailVerificationToken, PasswordResetToken
from app.models.user import User
from app.models.workspace import WorkspaceMember

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth-verify"])

_EMAIL_VERIFY_EXPIRY = timedelta(hours=24)
_PASSWORD_RESET_EXPIRY = timedelta(hours=1)


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class VerifyEmailRequest(BaseModel):
    token: str


class ResendVerifyEmailRequest(BaseModel):
    email: EmailStr


class PasswordResetRequestBody(BaseModel):
    email: EmailStr


class PasswordResetConfirmRequest(BaseModel):
    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 12:
            raise ValueError("password must be at least 12 characters")
        return v


class PasswordChangeRequest(BaseModel):
    """Body for POST /auth/password/change (NUM-756).

    Used by the Settings → Security section. The caller is already
    authenticated, so we require the *current* password as a freshness
    check (not as identity proof — the JWT is the identity).
    """

    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 12:
            raise ValueError("password must be at least 12 characters")
        return v


class OnboardingTokenResponse(BaseModel):
    onboarding_token: str
    token_type: str = "bearer"


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _caller_ip(request: Request) -> str:
    """Extract the client IP, falling back to '0.0.0.0' when unavailable."""
    if request.client:
        return request.client.host
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return "0.0.0.0"


def _invalid_token_error(detail: str = "Invalid or expired token.") -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


# ---------------------------------------------------------------------------
# POST /auth/verify-email
# ---------------------------------------------------------------------------


@router.post("/verify-email", response_model=OnboardingTokenResponse)
def verify_email(body: VerifyEmailRequest, db: Session = Depends(get_db)) -> OnboardingTokenResponse:
    """Consume an email verification token; return a 15-min onboarding JWT.

    Computes sha256 of the submitted token, looks up by hash, validates expiry
    and used_at, sets users.email_verified_at, marks the token row as used.
    Returns an onboarding token (purpose=onboarding) scoped to the user only —
    no workspace yet at this stage of the sign-up flow.
    """
    token_hash = _sha256_hex(body.token)
    now = _now()

    token_row = (
        db.query(EmailVerificationToken)
        .filter(EmailVerificationToken.token_hash == token_hash)
        .first()
    )

    if token_row is None:
        raise _invalid_token_error("Invalid or expired verification token.")

    # Belt-and-suspenders constant-time compare (DB already matched by index).
    if not hmac.compare_digest(token_row.token_hash, token_hash):
        raise _invalid_token_error("Invalid or expired verification token.")

    if token_row.used_at is not None:
        raise _invalid_token_error("Verification token has already been used.")

    if token_row.expires_at <= now:
        raise _invalid_token_error("Verification token has expired.")

    user = db.query(User).filter(User.id == token_row.user_id).first()
    if user is None:
        raise _invalid_token_error("Invalid or expired verification token.")

    token_row.used_at = now
    user.email_verified_at = now
    db.commit()

    # NUM-603 §1 `email_verified` [S] — track time-to-verify so funnel
    # alerts can catch inboxes that delay delivery.
    from app.services import analytics

    created_at = user.created_at
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    time_to_verify_seconds = (
        int((now - created_at).total_seconds()) if created_at is not None else None
    )
    analytics.capture(
        "email_verified",
        workspace_id=None,
        rep_id=str(user.id),
        time_to_verify_seconds=time_to_verify_seconds,
    )

    onboarding_token = issue_onboarding_token(user_id=user.id, now=now)
    return OnboardingTokenResponse(onboarding_token=onboarding_token)


# ---------------------------------------------------------------------------
# POST /auth/verify-email/resend
# ---------------------------------------------------------------------------


@router.post("/verify-email/resend", status_code=status.HTTP_204_NO_CONTENT)
def resend_verify_email(
    body: ResendVerifyEmailRequest, db: Session = Depends(get_db)
) -> Response:
    """Re-issue a verification email.

    Always returns 204 regardless of whether the email is known, to prevent
    enumeration. Rate-limited: 1/min and 5/24 h per email address (silently
    enforced — the response is still 204 when rate-limited).
    """
    email_lower = body.email.lower()

    # Silent rate-limit check: consume quota or bail early (still 204).
    if not rl.check_verify_email_resend(email_lower):
        log.info("verify-email resend silently rate-limited for %s", email_lower)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    user = db.query(User).filter(User.email == email_lower).first()
    if user is None or user.email_verified_at is not None:
        # Unknown address or already verified — silent.
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    raw = secrets.token_urlsafe(32)
    token_hash = _sha256_hex(raw)
    now = _now()
    token = EmailVerificationToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=now + _EMAIL_VERIFY_EXPIRY,
    )
    db.add(token)
    db.commit()

    from app.services.email_loops import send_verification_email

    send_verification_email(email_lower, raw)

    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# POST /auth/password/reset/request
# ---------------------------------------------------------------------------


@router.post("/password/reset/request", status_code=status.HTTP_204_NO_CONTENT)
def password_reset_request(
    body: PasswordResetRequestBody,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Initiate a password reset.

    Always returns 204 (no enumeration). If a matching user is found:
    - All prior *unused* reset tokens for that user are invalidated.
    - A fresh token (sha256 stored, raw in email only) is created with 1h expiry.
    """
    email_lower = body.email.lower()
    ip = _caller_ip(request)
    ua = request.headers.get("User-Agent")

    user = db.query(User).filter(User.email == email_lower).first()
    if user is None:
        # No enumeration — return silently.
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    now = _now()

    # Invalidate all prior unused tokens for this user.
    prior_tokens = (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .all()
    )
    for t in prior_tokens:
        t.used_at = now  # marks as consumed / invalid

    # Issue new reset token.
    raw = secrets.token_urlsafe(32)
    token_hash = _sha256_hex(raw)
    reset_token = PasswordResetToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=now + _PASSWORD_RESET_EXPIRY,
        requested_ip=ip,
        requested_ua=ua,
    )
    db.add(reset_token)
    db.commit()

    from app.core.posthog_client import capture as _posthog_capture
    from app.services.email_loops import send_password_reset_email

    send_password_reset_email(email_lower, raw)
    _posthog_capture(distinct_id=user.id, event="password_reset_requested")

    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# POST /auth/password/reset/confirm
# ---------------------------------------------------------------------------


@router.post("/password/reset/confirm", response_model=TokenResponse)
def password_reset_confirm(
    body: PasswordResetConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Consume a password reset token and set a new password.

    Steps
    -----
    1. Validate token (exists, not used, not expired).
    2. Validate new_password (min 12 chars via Pydantic; zxcvbn score ≥ 3).
    3. Hash new password with argon2id.
    4. Increment users.token_version — invalidates all existing JWT pairs.
    5. Mark reset token as used.
    6. Delete all existing auth_sessions for the user (cross-workspace, needs
       with_unscoped()).
    7. Issue a fresh session and return access + refresh tokens.
    """
    from zxcvbn import zxcvbn as _zxcvbn  # lazy import — optional dev dep

    # zxcvbn strength gate (Pydantic already checked min length).
    zx_result = _zxcvbn(body.new_password)
    if zx_result["score"] < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password is too weak. Choose a longer or more varied password.",
        )

    token_hash = _sha256_hex(body.token)
    now = _now()

    token_row = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.token_hash == token_hash)
        .first()
    )

    if token_row is None:
        raise _invalid_token_error("Invalid or expired reset token.")

    # Constant-time compare (belt-and-suspenders).
    if not hmac.compare_digest(token_row.token_hash, token_hash):
        raise _invalid_token_error("Invalid or expired reset token.")

    if token_row.used_at is not None:
        raise _invalid_token_error("Reset token has already been used.")

    if token_row.expires_at <= now:
        raise _invalid_token_error("Reset token has expired.")

    user = db.query(User).filter(User.id == token_row.user_id).first()
    if user is None:
        raise _invalid_token_error("Invalid or expired reset token.")

    # --- Atomic password + version update ---
    user.password_hash = hash_password(body.new_password)
    new_token_version = (user.token_version or 1) + 1
    user.token_version = new_token_version
    token_row.used_at = now
    db.flush()

    # --- Delete all existing sessions (cross-workspace) ---
    # auth_sessions is workspace-scoped; we need with_unscoped() to delete
    # across all workspaces in a single statement.
    with with_unscoped():
        db.query(AuthSession).filter(
            AuthSession.user_id == user.id
        ).delete(synchronize_session=False)
    db.flush()

    # --- Resolve workspace for new session ---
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

    # --- Issue fresh session ---
    ip = _caller_ip(request)
    ua = request.headers.get("User-Agent")
    session_id = uuid.uuid4()

    raw_refresh = issue_refresh_token(
        user_id=user.id,
        session_id=session_id,
        token_version=new_token_version,
        now=now,
    )
    refresh_hash = hash_refresh_token(raw_refresh)

    new_session = AuthSession(
        id=session_id,
        user_id=user.id,
        workspace_id=member.workspace_id,
        refresh_token_hash=refresh_hash,
        ip=ip,
        ua=ua,
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(new_session)

    access_token = issue_access_token(
        user_id=user.id,
        workspace_id=member.workspace_id,
        role=member.role,
        session_id=session_id,
        token_version=new_token_version,
        now=now,
    )

    db.commit()

    from app.core.posthog_client import capture as _posthog_capture

    _posthog_capture(distinct_id=user.id, event="password_reset_completed")

    return TokenResponse(access_token=access_token, refresh_token=raw_refresh)


# ---------------------------------------------------------------------------
# POST /auth/password/change — authenticated change-password (NUM-756)
# ---------------------------------------------------------------------------


@router.post("/password/change", response_model=TokenResponse)
def password_change(
    body: PasswordChangeRequest,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Change the authenticated user's password.

    Requires ``current_password`` as a freshness check (defends against
    a hijacked session being used to lock out the real owner). Once the
    new password is set we:

    * Bump ``users.token_version`` so every outstanding JWT is invalid.
    * Delete every ``AuthSession`` for the user across all workspaces
      (with_unscoped, same pattern as the reset-confirm flow).
    * Issue a fresh session for the current workspace so the caller
      stays signed in seamlessly.
    """
    from zxcvbn import zxcvbn as _zxcvbn

    user = db.query(User).filter(User.id == principal.user_id).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found"
        )

    if not user.password_hash:
        # OAuth-only accounts have no password set yet — the password
        # reset flow (email token) is the correct path to add one.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account has no password yet. Use the password reset flow.",
        )

    ok, _ = verify_password(body.current_password, user.password_hash)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )

    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must differ from the current password.",
        )

    zx_result = _zxcvbn(body.new_password)
    if zx_result["score"] < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password is too weak. Choose a longer or more varied password.",
        )

    now = _now()

    user.password_hash = hash_password(body.new_password)
    new_token_version = (user.token_version or 1) + 1
    user.token_version = new_token_version
    db.flush()

    with with_unscoped():
        db.query(AuthSession).filter(
            AuthSession.user_id == user.id
        ).delete(synchronize_session=False)
    db.flush()

    ip = _caller_ip(request)
    ua = request.headers.get("User-Agent")
    session_id = uuid.uuid4()

    raw_refresh = issue_refresh_token(
        user_id=user.id,
        session_id=session_id,
        token_version=new_token_version,
        now=now,
    )
    refresh_hash = hash_refresh_token(raw_refresh)

    new_session = AuthSession(
        id=session_id,
        user_id=user.id,
        workspace_id=principal.workspace_id,
        refresh_token_hash=refresh_hash,
        ip=ip,
        ua=ua,
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(new_session)

    access_token = issue_access_token(
        user_id=user.id,
        workspace_id=principal.workspace_id,
        role=principal.role,
        session_id=session_id,
        token_version=new_token_version,
        now=now,
    )

    db.commit()

    from app.core.posthog_client import capture as _posthog_capture

    _posthog_capture(distinct_id=user.id, event="password_changed")

    return TokenResponse(access_token=access_token, refresh_token=raw_refresh)
