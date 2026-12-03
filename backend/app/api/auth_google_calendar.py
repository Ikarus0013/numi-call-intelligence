"""app/api/auth_google_calendar.py — Google Calendar connect flow (NUM-1248).

A **separate** OAuth surface from login (:mod:`app.api.auth_google`). Login is
frictionless and online (`openid email profile`, token discarded). This flow is
an explicit, authenticated opt-in that requests the sensitive
``calendar.events.readonly`` scope **offline** to obtain a **refresh token**,
then stores it reversibly encrypted on a :class:`GoogleCalendarConnection` row.
That token is what lets the auto-join dispatcher (NUM-1251) learn *when* a
meeting starts — Numi reads calendar metadata (titles, times, the Meet link),
never meeting content, which stays end-to-end on the EU stack.

    GET /auth/google/calendar/start     — (authed) signed Google auth URL, offline
    GET /auth/google/calendar/callback  — Google redirect; stores encrypted token

The callback carries no Bearer header (Google redirects the browser), so the
initiating principal (workspace_id + user_id) is carried in the signed, short-TTL
state JWT minted at ``/start`` — the same CSRF pattern as login, extended to bind
the connection to the user who started it.

Behind ``GOOGLE_CALENDAR_CONNECT_ENABLED`` (404 when off). The Google project
stays in Testing mode for the whitelisted pilot; ``CALENDAR_CONNECT_ALLOWLIST``
is the optional app-level guard on top of Google's test-user list.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from jose import JWTError
from jose import jwt as _jose_jwt
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.auth import Principal, get_principal
from app.core.config import is_calendar_connect_allowed, settings
from app.core.database import get_db
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.services import lifecycle_events

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/google/calendar", tags=["auth-google-calendar"])

_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# The minimum scope that returns event titles + conferenceData (the Meet link).
# `freebusy.readonly` is non-sensitive but returns only busy/free blocks (no
# titles, no links) so it does not work for us; this sensitive scope is
# unavoidable (NUM-1245 §2.1).
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"

_PROVIDER = "google"
_STATE_TTL = timedelta(minutes=10)
_STATE_TYPE = "gcal-connect-state"
_HTTP_TIMEOUT = 10.0

# NUM-1340: the signed state JWT binds the *initiating Numi principal*, but on its
# own nothing binds it to the *browser* that redeems it — an attacker could mint
# state carrying their own workspace/user and get a victim to complete the Google
# consent, landing the victim's refresh token in the attacker's connection row.
# So /start also drops an HttpOnly SameSite=Lax cookie carrying the state's nonce;
# the callback requires it to match and deletes it on use (single-use), which also
# closes the replay window the unread nonce left open.
_STATE_COOKIE = "numi_gcal_state"
# Scope the cookie to this OAuth surface only — it is never useful elsewhere.
_STATE_COOKIE_PATH = "/auth/google/calendar"
_STATE_COOKIE_MAX_AGE = int(_STATE_TTL.total_seconds())


def _cookie_secure() -> bool:
    """Set ``Secure`` only when we serve over HTTPS (prod). Off for local http /
    tests so the browser (and the test client) will actually store the cookie."""
    return settings.app_base_url.lower().startswith("https")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def _algo() -> str:
    return settings.jwt_algorithm or "HS256"


def _redirect_uri() -> str:
    return f"{settings.app_base_url}/auth/google/calendar/callback"


def _frontend_redirect(**params: str) -> RedirectResponse:
    """Redirect the browser back to the Integrations page (child 5 consumes).

    Every callback exit flows through here, so this is also where the single-use
    state cookie is cleared (NUM-1340): once a callback has run — success or
    failure — the browser binding is spent and must not be replayable.
    """
    query = f"?{urlencode(params)}" if params else ""
    resp = RedirectResponse(
        url=f"{settings.frontend_url}/meet/integrations{query}",
        status_code=status.HTTP_302_FOUND,
    )
    resp.delete_cookie(_STATE_COOKIE, path=_STATE_COOKIE_PATH)
    return resp


def _flag_guard() -> None:
    """404 when the connect surface is disabled or the OAuth client is unset."""
    if not (
        settings.google_calendar_connect_enabled
        and settings.google_client_id
        and settings.google_client_secret
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")


def _build_state_token(
    workspace_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[str, str]:
    """Return ``(state_jwt, nonce)``. The nonce is echoed into the browser-bound
    cookie so the callback can prove the redeeming browser is the one that started
    the flow (NUM-1340)."""
    now = _now()
    nonce = secrets.token_hex(16)
    claims = {
        "type": _STATE_TYPE,
        "nonce": nonce,
        "ws": str(workspace_id),
        "uid": str(user_id),
        "iat": _epoch(now),
        "exp": _epoch(now + _STATE_TTL),
    }
    token = _jose_jwt.encode(claims, settings.jwt_secret, algorithm=_algo())
    return token, nonce


def _verify_state_token(state: str) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Return (workspace_id, user_id, nonce) from a valid state JWT, else HTTP 400."""
    try:
        claims = _jose_jwt.decode(
            state,
            settings.jwt_secret,
            algorithms=[_algo()],
            options={"require_exp": True, "require_iat": True, "leeway": 5},
        )
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state.",
        ) from exc
    if claims.get("type") != _STATE_TYPE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state type.",
        )
    try:
        nonce = claims["nonce"]
        if not isinstance(nonce, str) or not nonce:
            raise KeyError("nonce")
        return uuid.UUID(claims["ws"]), uuid.UUID(claims["uid"]), nonce
    except (KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed OAuth state.",
        ) from exc


class CalendarConnectStartResponse(BaseModel):
    auth_url: str


@router.get("/start", response_model=CalendarConnectStartResponse)
def calendar_connect_start(
    response: Response,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> CalendarConnectStartResponse:
    """Return the signed Google auth URL for an offline calendar connect."""
    # Refuse to begin a flow we cannot finish safely: if there is no encryption
    # key we would have to store the refresh token in plaintext at callback time.
    if not crypto.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Calendar connect isn't available in this environment yet.",
        )

    # App-level pilot allowlist (belt-and-braces over Google's test-user list).
    if settings.calendar_connect_allowlist:
        user = db.query(User).filter(User.id == principal.user_id).first()
        email = user.email if user else None
        if not is_calendar_connect_allowed(email):
            # NUM-1444: measure demand pressure on the calendar path while it is
            # gated to whitelisted pilots (unblocks at Google verification,
            # NUM-1253). Validates the scarcity-funnel thesis for launch v1.
            from app.services import analytics

            email_domain = email.split("@", 1)[1] if email and "@" in email else ""
            analytics.capture_guardrail(
                "calendar_connect_gated",
                workspace_id=str(principal.workspace_id),
                distinct_id=str(principal.user_id),
                email_domain=email_domain,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Calendar connect is limited to pilot users right now.",
            )

    state, nonce = _build_state_token(principal.workspace_id, principal.user_id)
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(),
        "response_type": "code",
        "scope": f"openid email {CALENDAR_SCOPE}",
        "state": state,
        # offline + consent are what force Google to return a refresh_token every
        # time (not just on the very first grant) — the whole point of this flow.
        "access_type": "offline",
        "prompt": "consent",
        # NUM-1340: include_granted_scopes dropped. This flow does not use
        # incremental auth, and keeping it meant the stored refresh token silently
        # carried the union of every scope this client_id was ever granted — a
        # scope broadens the moment any other surface on this client adds one.
    }
    # Bind the browser to this state: the callback requires this cookie's value to
    # match the state's nonce (NUM-1340). HttpOnly (no JS read), SameSite=Lax (sent
    # on Google's top-level redirect back, withheld from cross-site subrequests).
    response.set_cookie(
        key=_STATE_COOKIE,
        value=nonce,
        max_age=_STATE_COOKIE_MAX_AGE,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        path=_STATE_COOKIE_PATH,
    )
    return CalendarConnectStartResponse(
        auth_url=f"{_GOOGLE_AUTH_URL}?{urlencode(params)}"
    )


@router.get("/callback")
def calendar_connect_callback(
    request: Request,
    state: str = Query(...),
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> RedirectResponse:
    """Exchange the code for an offline grant and persist the encrypted token."""
    if error:
        return _frontend_redirect(calendar_error=error)
    if not code:
        return _frontend_redirect(calendar_error="missing_code")

    workspace_id, user_id, nonce = _verify_state_token(state)

    # NUM-1340: the state JWT proves *who minted it*, not *who is redeeming it*.
    # Require the browser to present the binding cookie dropped at /start and
    # require it to match this state's nonce. Without this a harvested state lets
    # an attacker land a victim's Google grant in the attacker's own connection
    # row. constant-time compare; missing/mismatched cookie is rejected.
    cookie_nonce = request.cookies.get(_STATE_COOKIE)
    if not cookie_nonce or not secrets.compare_digest(cookie_nonce, nonce):
        logger.warning(
            "calendar connect callback rejected: state not bound to this browser"
        )
        return _frontend_redirect(calendar_error="state_binding_failed")

    # Defense in depth: never store a token we cannot protect.
    if not crypto.is_configured():
        logger.error("calendar connect callback with no CALENDAR_TOKEN_ENC_KEY set")
        return _frontend_redirect(calendar_error="unavailable")

    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
            token_resp = client.post(
                _GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": _redirect_uri(),
                    "grant_type": "authorization_code",
                },
            )
    except httpx.RequestError as exc:
        logger.warning("calendar token exchange transport error: %s", exc)
        return _frontend_redirect(calendar_error="token_exchange_failed")

    if token_resp.status_code != 200:
        logger.warning(
            "calendar token exchange non-200: %s", token_resp.status_code
        )
        return _frontend_redirect(calendar_error="token_exchange_failed")

    payload = token_resp.json()
    refresh_token = payload.get("refresh_token")
    granted_scopes = payload.get("scope") or ""

    # The grant must actually include the calendar scope, or the connection is
    # useless — surface that honestly rather than storing a token that can't read
    # the calendar.
    if CALENDAR_SCOPE not in granted_scopes.split():
        return _frontend_redirect(calendar_error="scope_not_granted")

    existing = (
        db.query(GoogleCalendarConnection)
        .filter(
            GoogleCalendarConnection.workspace_id == workspace_id,
            GoogleCalendarConnection.user_id == user_id,
            GoogleCalendarConnection.provider == _PROVIDER,
        )
        .first()
    )

    if not refresh_token:
        # prompt=consent should force a refresh_token every time. If Google still
        # omits it (a rare edge, e.g. an old grant with consent suppressed) and
        # we already hold one, keep it and just refresh the grant metadata.
        # Otherwise we have nothing usable — tell the user to reconnect.
        if existing is None:
            return _frontend_redirect(calendar_error="no_refresh_token")
        existing.scopes = granted_scopes
        existing.status = "connected"
        db.commit()
        lifecycle_events.record_calendar_connected(
            db, workspace_id, user_id, reconnect=True
        )
        return _frontend_redirect(connected=_PROVIDER)

    ciphertext = crypto.encrypt(refresh_token)
    now = _now()

    if existing is None:
        db.add(
            GoogleCalendarConnection(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                user_id=user_id,
                provider=_PROVIDER,
                refresh_token_ciphertext=ciphertext,
                scopes=granted_scopes,
                status="connected",
                created_at=now,
                updated_at=now,
            )
        )
    else:
        existing.refresh_token_ciphertext = ciphertext
        existing.scopes = granted_scopes
        existing.status = "connected"
        existing.updated_at = now

    db.commit()
    # NUM-1740: lifecycle activation event, after the commit so the event can
    # never fire for a connection that failed to persist. Best-effort inside.
    lifecycle_events.record_calendar_connected(
        db, workspace_id, user_id, reconnect=existing is not None
    )
    return _frontend_redirect(connected=_PROVIDER)
