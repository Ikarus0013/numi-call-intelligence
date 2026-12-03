"""app/api/auth_desktop.py — desktop OAuth code exchange (NUM-1466).

The return leg of the desktop Google-OAuth flow (RFC 8252). The desktop app,
having received `numi://auth/callback?code=<otc>&state=<nonce>` from the system
browser and verified the state nonce it generated, POSTs the one-time code plus
its PKCE `code_verifier` here over TLS. We validate single-use + TTL + PKCE,
then mint the real session (or an onboarding token) — the ONLY place a session
is issued for the desktop flow, and it never travels on a URL.

POST /api/auth/desktop/exchange  {code, code_verifier} -> session | onboarding
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import issue_onboarding_token
from app.models.desktop_auth_code import (
    RESULT_ONBOARDING,
    RESULT_SESSION,
    DesktopAuthCode,
)
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services import analytics
from app.services.auth_session_issue import issue_workspace_session

router = APIRouter(prefix="/api/auth/desktop", tags=["auth-desktop"])

# RFC 7636: code_verifier is 43-128 chars of the unreserved alphabet.
_PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


def _now():
    # Reuse the OAuth module's clock so tests can monkeypatch one place.
    from app.api.auth_google import _now as _google_now

    return _google_now()


def _s256_challenge(code_verifier: str) -> str:
    """base64url(SHA256(code_verifier)) with no padding — the S256 transform."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class DesktopExchangeRequest(BaseModel):
    code: str
    code_verifier: str


class DesktopExchangeResponse(BaseModel):
    # "session" (access_token + refresh_token) or "onboarding" (onboarding_token).
    kind: str
    access_token: str | None = None
    refresh_token: str | None = None
    onboarding_token: str | None = None


def _invalid() -> HTTPException:
    # One opaque error for every redemption failure (unknown / expired / used /
    # PKCE mismatch) so the endpoint can't be used as an oracle.
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid or expired authorization code.",
    )


@router.post("/exchange", response_model=DesktopExchangeResponse)
def desktop_exchange(
    payload: DesktopExchangeRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> DesktopExchangeResponse:
    if not settings.google_oauth_enabled or not settings.desktop_oauth_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Not found."
        )
    if not _PKCE_VERIFIER_RE.match(payload.code_verifier):
        raise _invalid()

    code_hash = hashlib.sha256(payload.code.encode("utf-8")).hexdigest()

    # Row-lock the code so two concurrent exchanges serialise: the second sees
    # used_at set and is rejected (no double-spend of a one-time code).
    row = (
        db.query(DesktopAuthCode)
        .filter(DesktopAuthCode.code_hash == code_hash)
        .with_for_update()
        .first()
    )
    if row is None:
        raise _invalid()

    now = _now()
    if row.used_at is not None or row.expires_at <= now:
        raise _invalid()

    # PKCE: prove the caller holds the verifier that produced the challenge the
    # desktop sent at /start. Constant-time to avoid a timing oracle.
    expected = _s256_challenge(payload.code_verifier)
    if not hmac.compare_digest(expected, row.code_challenge):
        raise _invalid()

    # Consume: single-use, stamped under the row lock before we mint anything.
    row.used_at = now

    user = db.get(User, row.user_id)
    if user is None:
        db.commit()
        raise _invalid()

    # NUM-1490: distinguishable on purpose, unlike the opaque redemption 400s.
    # Reaching this branch required a valid, unexpired, unused code plus the
    # matching PKCE verifier — only the legitimate desktop client holds both,
    # so telling it the account is disabled leaks nothing an attacker could
    # probe for. The desktop maps the 403 to a "deactivated" message instead
    # of mislabeling it "link expired, try again".
    if not user.is_active:
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="account_deactivated",
        )

    # NUM-1545: one-shot funnel stamp — the user's first successful desktop
    # exchange, session or onboarding kind alike. Written in the same
    # transaction as the code consumption; the PostHog event fires only after
    # commit so a rollback can never leave a phantom event.
    first_open = user.desktop_first_opened_at is None
    if first_open:
        user.desktop_first_opened_at = now

    if row.result_kind == RESULT_ONBOARDING:
        onboarding_token = issue_onboarding_token(user_id=user.id, now=now)
        db.commit()
        if first_open:
            analytics.capture(
                "desktop_app_first_opened",
                workspace_id=None,
                rep_id=str(user.id),
                consent_attested=False,
                kind="onboarding",
            )
        return DesktopExchangeResponse(kind="onboarding", onboarding_token=onboarding_token)

    if row.result_kind == RESULT_SESSION and row.workspace_id is not None:
        # Re-read membership (freshest role; guards against a membership pulled
        # between callback and exchange). If it vanished, fall back to onboarding.
        membership = (
            db.query(WorkspaceMember)
            .filter(
                WorkspaceMember.user_id == user.id,
                WorkspaceMember.workspace_id == row.workspace_id,
            )
            .first()
        )
        if membership is not None:
            # NUM-1545: free-month promo credit, once per workspace on its
            # first desktop sign-in. Timestamp doubles as the audit stamp.
            ws = db.get(Workspace, membership.workspace_id)
            if ws is not None and not ws.desktop_promo_free_month:
                ws.desktop_promo_free_month = True
                ws.desktop_promo_free_month_at = now

            ip = request.client.host if request.client else ""
            ua = request.headers.get("User-Agent")
            access_token, raw_refresh = issue_workspace_session(
                db,
                user=user,
                workspace_id=membership.workspace_id,
                role=membership.role,
                now=now,
                ip=ip,
                ua=ua,
            )
            db.commit()
            if first_open:
                analytics.capture(
                    "desktop_app_first_opened",
                    workspace_id=str(membership.workspace_id),
                    rep_id=str(user.id),
                    plan=ws.plan if ws is not None else None,
                    consent_attested=bool(ws.consent_attested) if ws is not None else False,
                    kind="session",
                )
            return DesktopExchangeResponse(
                kind="session",
                access_token=access_token,
                refresh_token=raw_refresh,
            )

    # No live membership for a session-kind code: route to onboarding rather
    # than 500. Mirrors the web callback's "abandoned wizard" fallback.
    onboarding_token = issue_onboarding_token(user_id=user.id, now=now)
    db.commit()
    if first_open:
        analytics.capture(
            "desktop_app_first_opened",
            workspace_id=None,
            rep_id=str(user.id),
            consent_attested=False,
            kind="onboarding",
        )
    return DesktopExchangeResponse(kind="onboarding", onboarding_token=onboarding_token)
