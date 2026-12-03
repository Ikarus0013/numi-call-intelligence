"""app/api/auth_signup.py — Public sign-up + resend-verification (NUM-608).

Endpoints
---------
POST /auth/signup              Create user (no workspace yet), send verify email.
POST /auth/resend-verification Re-send verification email, rate-limited 1/min/email.

Both endpoints are idempotent / always-204 to prevent email enumeration.

Password policy (plan §4)
--------------------------
* Minimum 12 characters.
* At least 3 of 4 character classes: lowercase, uppercase, digit, special.
* Hash scheme: argon2id (existing app.core.passwords.hash_password).
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.orm import Session

from app.core import rate_limit as rl
from app.core.config import signup_mode
from app.core.database import get_db
from app.core.passwords import hash_password
from app.models.auth_session import EmailVerificationToken
from app.models.user import User
from app.services import analytics

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth-signup"])

_EMAIL_VERIFY_EXPIRY = timedelta(hours=24)

_CHAR_CLASS_PATTERNS = [
    re.compile(r"[a-z]"),        # lowercase
    re.compile(r"[A-Z]"),        # uppercase
    re.compile(r"[0-9]"),        # digit
    re.compile(r"[^a-zA-Z0-9]"), # special
]


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class SignupRequest(BaseModel):
    email: EmailStr
    password: str
    name: str | None = None

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 12:
            raise ValueError("password must be at least 12 characters")
        classes_matched = sum(1 for rx in _CHAR_CLASS_PATTERNS if rx.search(v))
        if classes_matched < 3:
            raise ValueError(
                "password must contain at least 3 of: lowercase letter, uppercase letter, digit, special character"
            )
        return v


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class SignupStatusResponse(BaseModel):
    mode: str  # "open" | "invite_only"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _hash_ip(ip: str) -> str:
    """One-way, non-reversible fingerprint of an IP for abuse-dashboard
    counting. Never store or emit the raw IP (NUM-1444 guardrail events)."""
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]


def _caller_ip(request: Request) -> str:
    """Extract the client IP, falling back to '0.0.0.0' when unavailable."""
    if request.client:
        return request.client.host
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return "0.0.0.0"


def _issue_and_send_verification(db: Session, user_id: uuid.UUID, email: str) -> None:
    raw = secrets.token_urlsafe(32)
    token = EmailVerificationToken(
        user_id=user_id,
        token_hash=_sha256_hex(raw),
        expires_at=_now() + _EMAIL_VERIFY_EXPIRY,
    )
    db.add(token)
    db.commit()
    from app.services.email_loops import send_verification_email
    send_verification_email(email, raw)


# ---------------------------------------------------------------------------
# GET /auth/signup/status
# ---------------------------------------------------------------------------


@router.get("/signup/status", response_model=SignupStatusResponse)
def signup_status() -> SignupStatusResponse:
    """Public, unauthenticated: the current signup mode.

    Read live from ``signup_mode()`` so a kill-switch flip is reflected with
    no redeploy. The signup page reads this to stamp the ``signup_mode``
    property on ``signup_started`` (NUM-1444), so the open-beta cohort is
    segmentable from the prior invite cohort in PostHog.
    """
    return SignupStatusResponse(mode=signup_mode())


# ---------------------------------------------------------------------------
# POST /auth/signup
# ---------------------------------------------------------------------------


@router.post("/signup", status_code=status.HTTP_204_NO_CONTENT)
def signup(
    body: SignupRequest, request: Request, db: Session = Depends(get_db)
) -> Response:
    """Create a new user and send a verification email.

    Idempotent on email: if the address is already registered the response
    is still 204 to prevent enumeration. For unverified duplicates a fresh
    token is re-issued (subject to the same 1/min resend rate limit).
    The workspace is created later during the onboarding flow after the
    user verifies their email and receives an onboarding JWT.
    """
    # NUM-1400 kill switch: refused before any lookup or bucket consumption.
    # The 403 leaks nothing about accounts — it fires for every caller alike.
    if signup_mode() != "open":
        # NUM-1444: surface the emergency brake on the Launch abuse dashboard.
        analytics.capture_guardrail("killswitch_blocked", surface="password_signup")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Signup is currently invite-only. Ask your workspace manager "
                "for an invite link."
            ),
        )
    caller_ip = _caller_ip(request)
    try:
        rl.check_signup_ip(caller_ip)
    except rl.RateLimitExceeded:
        # NUM-1444: measure signup abuse pressure (hashed IP, never raw).
        analytics.capture_guardrail(
            "signup_rate_limited", ip_hash=_hash_ip(caller_ip), surface="password_signup"
        )
        raise

    email_lower = body.email.lower()
    email_domain = email_lower.split("@", 1)[1] if "@" in email_lower else ""
    existing = db.query(User).filter(User.email == email_lower).first()

    if existing is not None:
        if existing.email_verified_at is None:
            # Resend to unverified duplicate, respecting the rate limit.
            if rl.check_verify_email_resend(email_lower):
                _issue_and_send_verification(db, existing.id, email_lower)
        # NUM-603 §1: track the failed-from-the-user's-perspective duplicate
        # attempt. Anti-enumeration response stays 204; this only fires
        # server-side, never leaks to the caller.
        analytics.capture(
            "signup_failed",
            workspace_id=None,
            rep_id=str(existing.id),
            reason="duplicate_email",
            email_domain=email_domain,
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # New user — create account without workspace (workspace created during onboarding).
    user_id = uuid.uuid4()
    display_name = (body.name or email_lower.split("@")[0]).strip() or email_lower
    user = User(
        id=user_id,
        email=email_lower,
        name=display_name,
        role="manager",
        password_hash=hash_password(body.password),
        token_version=1,
        email_verified_at=None,
    )
    db.add(user)
    db.flush()

    _issue_and_send_verification(db, user_id, email_lower)

    # NUM-1542: the password path fired no event on success, so a new signup
    # was invisible in PostHog until email_verified. Mirror the Google path
    # (auth_v2.register → user_registered) so both routes hit the same funnel
    # step at account creation.
    analytics.capture(
        "user_registered",
        workspace_id=None,
        rep_id=str(user_id),
        email=email_lower,
        email_domain=email_domain,
        method="password",
    )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# POST /auth/resend-verification
# ---------------------------------------------------------------------------


@router.post("/resend-verification", status_code=status.HTTP_204_NO_CONTENT)
def resend_verification(
    body: ResendVerificationRequest, db: Session = Depends(get_db)
) -> Response:
    """Re-send a verification email.

    Always returns 204 regardless of whether the address is known, to
    prevent enumeration. Rate-limited: 1/min and 5/24 h per email address
    (silently enforced — still returns 204 when rate-limited).
    """
    email_lower = body.email.lower()

    if not rl.check_verify_email_resend(email_lower):
        log.info("resend-verification silently rate-limited for %s", email_lower)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    user = db.query(User).filter(User.email == email_lower).first()
    if user is None or user.email_verified_at is not None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    _issue_and_send_verification(db, user.id, email_lower)

    return Response(status_code=status.HTTP_204_NO_CONTENT)
