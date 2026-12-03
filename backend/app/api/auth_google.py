"""app/api/auth_google.py — Google OAuth login/signup (NUM-610, NUM-1466).

Behind GOOGLE_OAUTH_ENABLED env flag; returns 404 when disabled.

GET /auth/google/start    — returns signed Google auth URL (state JWT, 10-min TTL)
GET /auth/google/callback — exchanges code, upserts user, redirects to frontend

NUM-1466 adds a *desktop* variant of the same two endpoints. When the Electron
app hands OAuth to the system browser (RFC 8252) it calls `/start?client=desktop`
with a desktop-generated `state` nonce + PKCE `code_challenge`; that endpoint
302s straight to Google (the browser, not a JSON-consuming SPA). The callback
then mints a single-use one-time code and hands it back to the app via the
`numi://auth/callback` deep-link — never a session token on the URL. To avoid
stranding the initiating browser tab on a blank page (NUM-1471), that hand-back
is a minimal HTML page that immediately location.replace()s to the deep-link
and shows a 'signed in' message, rather than a bare 302 to the custom scheme.
See app/api/auth_desktop.py.
"""
from __future__ import annotations

import hashlib
import html
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jose import JWTError
from jose import jwt as _jose_jwt
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import is_force_onboarding_email, settings, signup_mode
from app.core.database import get_db
from app.core.jwt import issue_onboarding_token
from app.models.desktop_auth_code import (
    RESULT_ONBOARDING,
    RESULT_SESSION,
    DesktopAuthCode,
)
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services.auth_session_issue import issue_workspace_session

router = APIRouter(prefix="/auth/google", tags=["auth-google"])

_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

_STATE_TTL = timedelta(minutes=10)
_STATE_TYPE = "oauth-state"

# NUM-1466 desktop flow.
_DESKTOP_CLIENT = "desktop"
_DESKTOP_CODE_TTL = timedelta(seconds=60)  # AC: one-time code TTL <= 60s
# RFC 7636: a code_challenge is 43-128 chars of the unreserved base64url
# alphabet. An S256 challenge is always exactly 43 (base64url of a 32-byte
# digest); we accept the full legal range and never DECODE it — only compare.
_PKCE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def _algo() -> str:
    return settings.jwt_algorithm or "HS256"


def _build_state_token(
    *,
    desktop_state: str | None = None,
    code_challenge: str | None = None,
) -> str:
    now = _now()
    claims = {
        "type": _STATE_TYPE,
        "nonce": secrets.token_hex(16),
        "iat": _epoch(now),
        "exp": _epoch(now + _STATE_TTL),
    }
    # Desktop leg: bind the desktop-generated state nonce and PKCE challenge
    # into the (signed) state so the callback can trust them on return. The
    # signature is what stops a caller forging desktop context.
    if desktop_state is not None:
        claims["client"] = _DESKTOP_CLIENT
        claims["dstate"] = desktop_state
        claims["cc"] = code_challenge
    return _jose_jwt.encode(claims, settings.jwt_secret, algorithm=_algo())


def _decode_state_token(state: str) -> dict:
    """Return the verified state claims, or raise HTTP 400.

    Verifies signature, exp/iat, and the fixed ``type``. Extra claims (the
    desktop context) are returned untouched for the caller to read.
    """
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
    return claims


def _verify_state_token(state: str) -> None:
    """Back-compat: validate the state JWT, discarding the claims (NUM-610)."""
    _decode_state_token(state)


def _redirect_uri() -> str:
    return f"{settings.app_base_url}/auth/google/callback"


def _flag_guard() -> None:
    if not settings.google_oauth_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")


def _google_auth_url(state: str, *, prompt: str | None = None) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
    }
    if prompt is not None:
        params["prompt"] = prompt
    return f"{_GOOGLE_AUTH_URL}?{urlencode(params)}"


def _mint_desktop_code(
    db: Session,
    *,
    user_id: uuid.UUID,
    code_challenge: str,
    result_kind: str,
    workspace_id: uuid.UUID | None,
    now: datetime,
) -> str:
    """Create a single-use one-time code row and return the plaintext code.

    Only the SHA-256 hash is stored; the plaintext is returned once, to be put
    on the numi://auth/callback deep-link and exchanged within 60s.
    """
    raw_code = secrets.token_urlsafe(32)
    db.add(
        DesktopAuthCode(
            id=uuid.uuid4(),
            code_hash=hashlib.sha256(raw_code.encode("utf-8")).hexdigest(),
            code_challenge=code_challenge,
            user_id=user_id,
            result_kind=result_kind,
            workspace_id=workspace_id,
            expires_at=now + _DESKTOP_CODE_TTL,
        )
    )
    return raw_code


def _desktop_handback(raw_code: str, desktop_state: str) -> HTMLResponse:
    # Desktop return leg (NUM-1471). A bare 302 to the custom numi:// scheme
    # leaves the initiating browser tab blank on api.numigtm.com. Instead serve
    # a minimal hand-back page that immediately location.replace()s to the
    # deep-link and shows a 'signed in' message, so the tab reads as success
    # even if the OS can't route numi:// (the manual 'Open Numi' link covers
    # that path).
    #
    # Server-side allowlist for the return leg is unchanged: the ONLY
    # custom-scheme URI we ever hand back to is the fixed, non-client-supplied
    # settings.desktop_redirect_uri. No token on the URL — only the single-use
    # one-time code (<=60s TTL, PKCE-bound) + the desktop's own state nonce
    # (which the desktop re-verifies). The code/state ride inside the deep-link
    # URL only (the link href + the location.replace target); they are never
    # rendered into the visible page body. The URL is HTML-escaped into the
    # href and read back through the DOM for location.replace(), so a hostile
    # state nonce cannot break out of the attribute or inject script.
    return _handback_page(
        params={"code": raw_code, "state": desktop_state},
        title="Signed in — Numi",
        message="Signed in. You can close this tab and return to the Numi app.",
    )


def _desktop_error_handback(error_code: str, desktop_state: str) -> HTMLResponse:
    # NUM-1489: the failure twin of _desktop_handback. When the user denies on
    # Google's consent screen (or Google reports any other error) the desktop
    # app is still waiting on its pending flow — a web redirect would strand it
    # forever on "Opening your browser…". Hand the error back over the same
    # fixed numi:// deep-link (no code, no token) so the sign-in shell can
    # reset and show a try-again message. The desktop still verifies the state
    # nonce, so a forged error deep-link cannot cancel someone else's flow.
    return _handback_page(
        params={"error": error_code, "state": desktop_state},
        title="Sign-in not completed - Numi",
        message=(
            "Sign-in was not completed. You can close this tab and try again "
            "from the Numi app."
        ),
    )


def _handback_page(*, params: dict, title: str, message: str) -> HTMLResponse:
    qs = urlencode(params)
    numi_url = f"{settings.desktop_redirect_uri}?{qs}"
    href = html.escape(numi_url, quote=True)
    body = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        "<style>\n"
        "  body { font-family: system-ui, -apple-system, sans-serif;\n"
        "         background: #fafaf8; color: #1b1814; margin: 0;\n"
        "         min-height: 100vh; display: flex; align-items: center;\n"
        "         justify-content: center; text-align: center; }\n"
        "  .card { max-width: 22rem; padding: 2rem; line-height: 1.5; }\n"
        "  a { color: #b07540; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        '  <div class="card">\n'
        f"    <p>{html.escape(message)}</p>\n"
        f'    <p><a id="numi-handback" href="{href}">Open Numi</a></p>\n'
        "  </div>\n"
        "  <script>\n"
        '    location.replace(document.getElementById("numi-handback").href);\n'
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )
    return HTMLResponse(
        content=body,
        headers={
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


class GoogleStartResponse(BaseModel):
    auth_url: str


@router.get("/start")
def google_start(
    client: str | None = Query(default=None),
    state: str | None = Query(default=None),
    code_challenge: str | None = Query(default=None),
    _guard: None = Depends(_flag_guard),
):
    # Desktop (RFC 8252): the system browser hit this URL directly, so 302
    # straight to Google rather than returning JSON for the web SPA to follow.
    if client == _DESKTOP_CLIENT:
        if not settings.desktop_oauth_enabled:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Not found."
            )
        if (
            not state
            or not code_challenge
            or not _PKCE_CHALLENGE_RE.match(code_challenge)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Desktop OAuth requires a state nonce and PKCE code_challenge.",
            )
        signed = _build_state_token(desktop_state=state, code_challenge=code_challenge)
        # NUM-1485: force the account chooser on the desktop leg. Without a
        # prompt param, an existing Google session + prior consent completes
        # the whole round-trip silently — the browser flashes and the app
        # foregrounds with no visible account selection, which users read as
        # "it never asked who I am". Desktop only; the web SPA flow keeps
        # Google's default.
        return RedirectResponse(
            url=_google_auth_url(signed, prompt="select_account"),
            status_code=status.HTTP_302_FOUND,
        )

    # Web SPA: return the signed auth URL as JSON (unchanged behaviour).
    return GoogleStartResponse(auth_url=_google_auth_url(_build_state_token()))


@router.get("/callback")
def google_callback(
    request: Request,
    state: str = Query(...),
    # NUM-1489: a denial arrives as ?error=access_denied&state=... with NO code
    # param at all — `code` must be optional or FastAPI 422s with raw JSON
    # before the error branch below ever runs.
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _guard: None = Depends(_flag_guard),
) -> Response:
    # Web paths 302 to the frontend; the desktop path serves an HTML hand-back
    # page (NUM-1471), so the annotation is the shared Response base.
    if error or not code:
        # Google's error codes are a fixed snake_case vocabulary; strip anything
        # else so an attacker-crafted ?error= can't smuggle arbitrary content
        # onto the frontend redirect or the numi:// deep-link.
        err_code = re.sub(r"[^a-z0-9_]", "", (error or "missing_code").lower())[:64]
        err_code = err_code or "unknown_error"
        # NUM-1489: a desktop-initiated flow must hear about the failure over
        # the numi:// deep-link — a web redirect leaves the app waiting forever
        # on "Opening your browser…". The state Google echoes back is our own
        # signed JWT, so on the happy-deny path it decodes fine; if it doesn't
        # (garbled/expired), fall back to the web redirect rather than 400.
        try:
            claims = _decode_state_token(state)
        except HTTPException:
            claims = {}
        if claims.get("client") == _DESKTOP_CLIENT and claims.get("dstate"):
            return _desktop_error_handback(err_code, claims["dstate"])
        return RedirectResponse(
            url=f"{settings.frontend_url}/auth/google/callback?error={err_code}",
            status_code=status.HTTP_302_FOUND,
        )

    state_claims = _decode_state_token(state)
    is_desktop = state_claims.get("client") == _DESKTOP_CLIENT
    desktop_state = state_claims.get("dstate")
    code_challenge = state_claims.get("cc")
    if is_desktop:
        # Desktop context is signed into the state; if the flag was turned off
        # mid-flight, or the state is malformed, refuse rather than fall back to
        # a web redirect that would land tokens in the wrong place.
        if not settings.desktop_oauth_enabled or not desktop_state or not code_challenge:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid desktop OAuth state.",
            )

    # Exchange code → Google access token
    try:
        with httpx.Client(timeout=10) as client:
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
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Google token exchange failed.",
        ) from exc

    if token_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Google token exchange failed.",
        )
    google_access_token = token_resp.json().get("access_token")

    # Fetch userinfo
    try:
        with httpx.Client(timeout=10) as client:
            userinfo_resp = client.get(
                _GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {google_access_token}"},
            )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to fetch Google user info.",
        ) from exc

    if userinfo_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to fetch Google user info.",
        )
    userinfo = userinfo_resp.json()

    google_subject = userinfo.get("sub")
    email = (userinfo.get("email") or "").lower().strip()
    email_verified = userinfo.get("email_verified", False)
    display_name = userinfo.get("name") or (email.split("@")[0] if email else "User")

    if not google_subject or not email or not email_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google account must have a verified email address.",
        )

    now = _now()

    # 1. Try to find existing user by google_subject (returning OAuth user)
    user = db.query(User).filter(User.google_subject == google_subject).first()

    if user is None:
        # 2. Try to find by verified email (first OAuth login for email/password account)
        existing = db.query(User).filter(User.email == email).first()
        if existing is not None:
            existing.google_subject = google_subject
            if existing.email_verified_at is None:
                existing.email_verified_at = now
            db.flush()
            user = existing
        else:
            # NUM-1400 kill switch: only NEW account creation is refused —
            # existing users (branches 1 and 2 above) keep logging in. Mirror
            # the Google-error redirect so the user lands on the FE callback
            # page with a readable error instead of a bare JSON 403.
            if signup_mode() != "open":
                # NUM-1444: same kill-switch, second surface — count it too.
                from app.services import analytics

                analytics.capture_guardrail("killswitch_blocked", surface="google_oauth")
                return RedirectResponse(
                    url=f"{settings.frontend_url}/auth/google/callback?error=signup_closed",
                    status_code=status.HTTP_302_FOUND,
                )
            # 3. Brand-new user — create the User only. Workspace + membership +
            # consent attestation are deferred to the onboarding wizard
            # (NUM-667), mirroring the email-signup flow.
            user = User(
                id=uuid.uuid4(),
                email=email,
                name=display_name,
                role="manager",
                password_hash=None,
                token_version=1,
                is_active=True,
                email_verified_at=now,
                google_subject=google_subject,
            )
            db.add(user)
            db.flush()

            # NUM-1542: fire the same account-creation event as the password
            # path (auth_signup.signup) so Google signups show up in the
            # signup funnel too. Google accounts skip email verification
            # (email_verified_at set above), so this is their first event.
            from app.services import analytics

            analytics.capture(
                "user_registered",
                workspace_id=None,
                rep_id=str(user.id),
                email=email,
                email_domain=email.split("@", 1)[1] if "@" in email else "",
                method="google",
            )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive.",
        )

    # NUM-783 test affordance: force-list emails are re-routed through the
    # onboarding wizard on every Google login, regardless of whether they
    # already have a workspace. No workspace flags are touched here.
    if is_force_onboarding_email(email):
        if is_desktop:
            raw_code = _mint_desktop_code(
                db,
                user_id=user.id,
                code_challenge=code_challenge,
                result_kind=RESULT_ONBOARDING,
                workspace_id=None,
                now=now,
            )
            db.commit()
            return _desktop_handback(raw_code, desktop_state)
        onboarding_token = issue_onboarding_token(user_id=user.id, now=now)
        db.commit()
        return RedirectResponse(
            url=(
                f"{settings.frontend_url}/auth/google/callback"
                f"?{urlencode({'onboarding_token': onboarding_token})}"
            ),
            status_code=status.HTTP_302_FOUND,
        )

    # Resolve workspace membership. Users without a workspace (brand-new
    # Google signups, or returning OAuth users who abandoned the wizard)
    # get an onboarding token instead of a full session.
    #
    # NUM-772 Bug B: prefer the user's active_workspace_id (the workspace
    # they last attested + last operated in) when they are still a member.
    # Falling back to the oldest membership routes a multi-workspace user
    # into a stale / non-attested workspace, which then trips the consent
    # gate. Mirrors onboarding / switch-workspace / webhooks, which all
    # treat active_workspace_id as the source of truth.
    membership = None
    if user.active_workspace_id is not None:
        membership = (
            db.query(WorkspaceMember)
            .filter(
                WorkspaceMember.user_id == user.id,
                WorkspaceMember.workspace_id == user.active_workspace_id,
            )
            .first()
        )
    if membership is None:
        membership = (
            db.query(WorkspaceMember)
            .filter(WorkspaceMember.user_id == user.id)
            .order_by(WorkspaceMember.created_at.asc())
            .first()
        )

    if membership is None:
        if is_desktop:
            raw_code = _mint_desktop_code(
                db,
                user_id=user.id,
                code_challenge=code_challenge,
                result_kind=RESULT_ONBOARDING,
                workspace_id=None,
                now=now,
            )
            db.commit()
            return _desktop_handback(raw_code, desktop_state)
        onboarding_token = issue_onboarding_token(user_id=user.id, now=now)
        db.commit()
        return RedirectResponse(
            url=(
                f"{settings.frontend_url}/auth/google/callback"
                f"?{urlencode({'onboarding_token': onboarding_token})}"
            ),
            status_code=status.HTTP_302_FOUND,
        )

    # Desktop: defer session minting to the exchange (so no token ever touches
    # the deep-link). Record only which workspace the session should be scoped
    # to; the exchange re-reads membership and mints via the shared path.
    if is_desktop:
        raw_code = _mint_desktop_code(
            db,
            user_id=user.id,
            code_challenge=code_challenge,
            result_kind=RESULT_SESSION,
            workspace_id=membership.workspace_id,
            now=now,
        )
        db.commit()
        return _desktop_handback(raw_code, desktop_state)

    # Web: issue session + tokens inline for users with a workspace.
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

    out_params = {
        "access_token": access_token,
        "refresh_token": raw_refresh,
    }
    return RedirectResponse(
        url=f"{settings.frontend_url}/auth/google/callback?{urlencode(out_params)}",
        status_code=status.HTTP_302_FOUND,
    )
