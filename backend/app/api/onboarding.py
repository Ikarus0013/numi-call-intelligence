"""app/api/onboarding.py — Onboarding wizard endpoints (NUM-611).

All endpoints require an onboarding JWT (purpose=onboarding) issued by
:mod:`app.api.auth_verify` after the user verifies their email. The token
carries no workspace claim — these handlers stamp ``users.active_workspace_id``
and issue the first full session at /onboarding/workspace.

Endpoints
---------
POST /onboarding/workspace    Create workspace + member + session JWT.
POST /onboarding/invites      Issue invite rows + send loops emails (skippable).
GET  /onboarding/call-sources List supported sources (aircall / hubspot_calls / manual_upload).
POST /onboarding/call-source  Store connection intent (OAuth → redirect URL).
POST /onboarding/integration-interest  Record step-5 integration-interest chips (NUM-816).
POST /onboarding/complete     Stamp workspaces.onboarded_at; return redirect to /dashboard.

Paywall (NUM-399 plan §6 wiring slice)
--------------------------------------
At workspace creation, three columns are always set:

* ``paywall_enabled = true``
* ``calls_processed = 0``
* ``first_call_at = NULL``

Enforcement lives in a separate future ticket. ``FREE_TIER_CALL_LIMIT``
is exposed in :mod:`app.core.config` for that ticket to consume.

Consent
-------
The wizard step that creates the workspace also captures the user's TKG
§98 / GDPR Art. 6(1)(a) attestation. The handler refuses to proceed if
``consent_attested`` is false; both the denormalised workspace flags and
a row in ``consent_attestations`` are written in the same transaction
so the workspace cannot reach an "attested but no ledger row" state.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_onboarding_user_id
from app.core.config import is_force_onboarding_email, settings
from app.core.database import get_db
from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)
from app.legal.avv import AVV_DOCUMENT
from app.models.auth_session import AuthSession
from app.models.avv_signature import AVVSignature
from app.models.consent_attestation import ConsentAttestation
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.models.workspace_integration_interest import WorkspaceIntegrationInterest
from app.services.email_loops import send_avv_signed_email, send_invite_email
from app.services.invite import generate_invite_token, hash_invite_token

log = logging.getLogger(__name__)

router = APIRouter(prefix="/onboarding", tags=["onboarding"])

_INVITE_TTL = timedelta(days=14)
_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Per NUM-611 spec the manager role is the source of truth for the
# workspace creator. The string is kept here so future changes touch a
# single constant rather than five literals scattered across handlers.
_CREATOR_ROLE = "manager"

# Per the issue: supported call sources at wizard step 4.
_OAUTH_SOURCES: frozenset[str] = frozenset({"aircall", "hubspot_calls"})
_NON_OAUTH_SOURCES: frozenset[str] = frozenset({"manual_upload"})
_ALL_SOURCES: frozenset[str] = _OAUTH_SOURCES | _NON_OAUTH_SOURCES

# NUM-816: frozen analytics keys for the step-5 integration-interest chip
# grid. Do NOT rename — demand ranking counts distinct workspaces per slug.
_INTEREST_SLUGS: frozenset[str] = frozenset(
    {
        "ms-teams",
        "zoom",
        "google-meet",
        "sipgate",
        "placetel",
        "aircall",
        "cloudtalk",
        "hubspot",
        "pipedrive",
        "gong",
        "local-files",
        "other",
    }
)


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    consent_attested: bool
    consent_text_version: str = Field(min_length=1, max_length=64)
    locale: str = Field(default="de", min_length=2, max_length=16)


class WorkspaceOut(BaseModel):
    id: str
    name: str
    slug: str
    paywall_enabled: bool
    calls_processed: int
    first_call_at: datetime | None
    consent_attested_at: datetime
    consent_text_version: str


class CreateWorkspaceResponse(BaseModel):
    workspace: WorkspaceOut
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    # NUM-1166: the wizard branches the remaining steps + final redirect on
    # this. Meeting-mode signups (default via NUM-1164) skip the sales-only
    # call-source/rubric steps and land in /meetings instead of /dashboard.
    product_mode: str


class InviteRow(BaseModel):
    email: EmailStr
    role: Literal["rep", "manager"] = "rep"


class CreateInvitesRequest(BaseModel):
    invites: list[InviteRow] = Field(default_factory=list, max_length=25)


class InviteOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    expires_at: datetime


class CreateInvitesResponse(BaseModel):
    invites: list[InviteOut]


class CallSourceInfo(BaseModel):
    id: str
    name: str
    auth: Literal["oauth", "none"]


class CallSourcesResponse(BaseModel):
    sources: list[CallSourceInfo]


class CallSourceRequest(BaseModel):
    source_type: Literal["aircall", "hubspot_calls", "manual_upload"]


class CallSourceResponse(BaseModel):
    source_type: str
    redirect_url: str | None = None
    completed: bool


class IntegrationInterestRequest(BaseModel):
    tools: list[str] = Field(min_length=1, max_length=12)
    # Free text for the "other" chip. Stored as-is (max 100 chars) and
    # NEVER interpolated into an LLM prompt (NUM-746).
    other_text: str | None = Field(default=None, max_length=100)


class IntegrationInterestResponse(BaseModel):
    recorded: list[str]


class CompleteResponse(BaseModel):
    redirect_url: str


class AVVDocResponse(BaseModel):
    version: str
    provider_name: str
    provider_address: str
    body_de: str
    body_en: str


class SignAVVRequest(BaseModel):
    locale: Literal["de", "en"] = "de"
    avv_version: str = Field(min_length=1, max_length=64)


class AVVSignatureOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    signed_at: datetime
    avv_version: str
    locale: str


class SignAVVResponse(BaseModel):
    signature: AVVSignatureOut


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _slugify(name: str) -> str:
    """Best-effort slug derivation. Collisions are handled by the caller."""
    base = _SLUG_RE.sub("-", name.lower().strip()).strip("-")
    return base or "workspace"


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


def _get_active_user(db: Session, user_id: uuid.UUID) -> User:
    """Re-fetch the verified onboarding user; raise 401 if it vanished."""
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Onboarding user not found.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _resolve_active_workspace(db: Session, user_id: uuid.UUID) -> Workspace:
    """Look up the workspace the onboarding JWT user is scoped into.

    The four post-workspace endpoints (invites / call-sources / complete)
    operate on the user's ``active_workspace_id`` rather than taking the
    workspace_id from the request body. This avoids a second authorization
    surface for the same scope.
    """
    user = _get_active_user(db, user_id)
    if user.active_workspace_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a workspace before continuing onboarding.",
        )
    workspace = (
        db.query(Workspace).filter(Workspace.id == user.active_workspace_id).first()
    )
    if workspace is None:  # pragma: no cover — referential integrity
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Active workspace is no longer reachable.",
        )
    return workspace


# ---------------------------------------------------------------------------
# POST /onboarding/workspace
# ---------------------------------------------------------------------------


@router.post(
    "/workspace",
    response_model=CreateWorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_workspace(
    body: CreateWorkspaceRequest,
    request: Request,
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> CreateWorkspaceResponse:
    """Create the workspace, attest consent, and return a full session JWT pair.

    Single transaction:

    1. Insert ``workspaces`` with paywall trio set + consent flags.
    2. Insert ``workspace_members`` with role=manager for the creator.
    3. Stamp ``users.active_workspace_id``.
    4. Insert ``consent_attestations`` ledger row.
    5. Insert ``auth_sessions`` + return access/refresh tokens.

    The handler refuses to proceed unless ``consent_attested=true`` —
    the workspace must never exist without the German TKG §98 / GDPR
    attestation rendering on the screen at creation time.
    """
    if not body.consent_attested:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Consent attestation is required to create a workspace.",
        )

    user = _get_active_user(db, user_id)
    if user.email_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email must be verified before creating a workspace.",
        )

    now = _now()

    # NUM-783 test affordance: force-list users who already have a workspace
    # re-enter the wizard against their existing workspace instead of
    # accumulating orphan workspaces on every login. Returns a fresh session
    # against the existing workspace, leaving consent_attested / onboarded_at
    # / consent_copy_version untouched so the test workspace stays stable.
    if (
        is_force_onboarding_email(user.email)
        and user.active_workspace_id is not None
    ):
        existing = (
            db.query(Workspace)
            .filter(Workspace.id == user.active_workspace_id)
            .first()
        )
        if existing is not None:
            session_id = uuid.uuid4()
            raw_refresh = issue_refresh_token(
                user_id=user.id,
                session_id=session_id,
                token_version=user.token_version,
                now=now,
            )
            auth_session = AuthSession(
                id=session_id,
                user_id=user.id,
                workspace_id=existing.id,
                refresh_token_hash=hash_refresh_token(raw_refresh),
                ip=_client_ip(request) or "0.0.0.0",
                ua=request.headers.get("user-agent"),
                expires_at=now + REFRESH_TOKEN_TTL,
            )
            db.add(auth_session)

            existing_member = (
                db.query(WorkspaceMember)
                .filter(
                    WorkspaceMember.workspace_id == existing.id,
                    WorkspaceMember.user_id == user.id,
                )
                .first()
            )
            member_role = existing_member.role if existing_member else _CREATOR_ROLE
            access_token = issue_access_token(
                user_id=user.id,
                workspace_id=existing.id,
                role=member_role,
                session_id=session_id,
                token_version=user.token_version,
                now=now,
            )
            db.commit()
            db.refresh(existing)
            return CreateWorkspaceResponse(
                workspace=WorkspaceOut(
                    id=str(existing.id),
                    name=existing.name,
                    slug=existing.slug or "",
                    paywall_enabled=existing.paywall_enabled,
                    calls_processed=existing.calls_processed,
                    first_call_at=existing.first_call_at,
                    consent_attested_at=existing.consent_attested_at or now,
                    consent_text_version=(
                        existing.consent_copy_version or body.consent_text_version
                    ),
                ),
                access_token=access_token,
                refresh_token=raw_refresh,
                product_mode=existing.product_mode or "sales",
            )

    base_slug = _slugify(body.name)
    # Inline a couple of fallbacks before falling back to a uuid suffix —
    # avoids hitting the integrity error path on the common case where
    # two users pick the same workspace name.
    candidates = [base_slug, f"{base_slug}-{uuid.uuid4().hex[:6]}"]

    workspace: Workspace | None = None
    for slug in candidates:
        workspace = Workspace(
            id=uuid.uuid4(),
            name=body.name.strip(),
            slug=slug,
            # NUM-1164: default new signups to the configured product surface
            # (meeting assistant by default). Reversible via DEFAULT_PRODUCT_MODE.
            product_mode=settings.default_product_mode,
            paywall_enabled=True,
            calls_processed=0,
            first_call_at=None,
            consent_attested=True,
            consent_attested_at=now,
            consent_attested_by_user_id=user.id,
            consent_copy_version=body.consent_text_version,
        )
        db.add(workspace)
        try:
            db.flush()
            break
        except IntegrityError:
            db.rollback()
            workspace = None
            continue

    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workspace slug already exists; please choose a different name.",
        )

    member = WorkspaceMember(
        workspace_id=workspace.id,
        user_id=user.id,
        role=_CREATOR_ROLE,
    )
    db.add(member)

    user.active_workspace_id = workspace.id

    attestation = ConsentAttestation(
        workspace_id=workspace.id,
        user_id=user.id,
        attested_at=now,
        copy_version=body.consent_text_version,
        locale=body.locale,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    db.add(attestation)

    # Issue full session — refresh token persists hashed; access carries
    # the new workspace scope so the FE drops the onboarding token now.
    session_id = uuid.uuid4()
    raw_refresh = issue_refresh_token(
        user_id=user.id,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )
    auth_session = AuthSession(
        id=session_id,
        user_id=user.id,
        workspace_id=workspace.id,
        refresh_token_hash=hash_refresh_token(raw_refresh),
        ip=_client_ip(request) or "0.0.0.0",
        ua=request.headers.get("user-agent"),
        expires_at=now + REFRESH_TOKEN_TTL,
    )
    db.add(auth_session)

    access_token = issue_access_token(
        user_id=user.id,
        workspace_id=workspace.id,
        role=_CREATOR_ROLE,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )

    # NUM-711: workspace creation mints the rep's very first session right
    # after email verify, so this is the natural fire-site for the
    # email/password signup funnel. stamp_first_session does an atomic
    # CAS on users.first_session_at so a flaky-network retry that races
    # /auth/v2/login cannot double-emit.
    from app.services.activation import stamp_first_session

    stamp_first_session(
        db,
        user_id=user.id,
        workspace_id=workspace.id,
        plan=workspace.plan,
        consent_attested=bool(workspace.consent_attested),
    )

    db.commit()
    db.refresh(workspace)

    # NUM-603 §1 `signup_completed` [S] — fired when the Rep + Workspace
    # rows both exist. Bumps the workspace group properties + rep traits
    # so subsequent events inherit signup_source / consent_attested / role.
    from app.core.config import signup_mode
    from app.services import analytics

    email_lower = (user.email or "").lower()
    email_domain = email_lower.split("@", 1)[1] if "@" in email_lower else ""
    analytics.sync_workspace_props(workspace)
    analytics.sync_rep_props(user)
    analytics.capture(
        "signup_completed",
        workspace_id=str(workspace.id),
        rep_id=str(user.id),
        plan=workspace.plan,
        consent_attested=bool(workspace.consent_attested),
        signup_source=getattr(workspace, "signup_source", None),
        email_domain=email_domain,
        # NUM-1444: segment the open-beta cohort from the prior invite cohort.
        signup_mode=signup_mode(),
    )

    return CreateWorkspaceResponse(
        workspace=WorkspaceOut(
            id=str(workspace.id),
            name=workspace.name,
            slug=workspace.slug or "",
            paywall_enabled=workspace.paywall_enabled,
            calls_processed=workspace.calls_processed,
            first_call_at=workspace.first_call_at,
            consent_attested_at=workspace.consent_attested_at or now,
            consent_text_version=workspace.consent_copy_version or body.consent_text_version,
        ),
        access_token=access_token,
        refresh_token=raw_refresh,
        product_mode=workspace.product_mode or "sales",
    )


# ---------------------------------------------------------------------------
# POST /onboarding/invites
# ---------------------------------------------------------------------------


@router.post("/invites", response_model=CreateInvitesResponse)
def create_invites(
    body: CreateInvitesRequest,
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> CreateInvitesResponse:
    """Issue invite rows + dispatch loops invite emails. Skippable.

    Posting an empty list is allowed and returns ``{"invites": []}`` — the
    FE wizard sends an empty body when the user clicks "Skip for now".
    Emails already registered as users are silently dropped so the wizard
    cannot enumerate the user database.
    """
    workspace = _resolve_active_workspace(db, user_id)
    inviter = _get_active_user(db, user_id)

    if not body.invites:
        return CreateInvitesResponse(invites=[])

    # Deduplicate the incoming list (case-insensitive) before any DB hit.
    seen: set[str] = set()
    rows_to_send: list[tuple[InviteRow, str]] = []  # (row, lowercased email)
    for row in body.invites:
        email_lower = str(row.email).lower()
        if email_lower in seen:
            continue
        seen.add(email_lower)
        rows_to_send.append((row, email_lower))

    if not rows_to_send:
        return CreateInvitesResponse(invites=[])

    existing_emails = {
        e.lower()
        for (e,) in db.query(User.email).filter(
            User.email.in_([email for _, email in rows_to_send])
        )
    }

    now = _now()
    created: list[tuple[RepInvite, str]] = []  # (row, raw_token)
    for row, email_lower in rows_to_send:
        if email_lower in existing_emails:
            continue  # silently skip — no enumeration leak

        raw_token = generate_invite_token()
        invite = RepInvite(
            id=uuid.uuid4(),
            email=email_lower,
            role=row.role,
            invited_by_rep_id=inviter.id,
            workspace_id=workspace.id,
            token_hash=hash_invite_token(raw_token),
            expires_at=now + _INVITE_TTL,
            created_at=now,
        )
        db.add(invite)
        created.append((invite, raw_token))

    db.flush()
    db.commit()

    # Dispatch outside the transaction — loops failures must not roll
    # back the persisted invite rows.
    for invite, raw_token in created:
        try:
            send_invite_email(
                invite.email,
                raw_token,
                inviter_name=inviter.name or inviter.email,
                workspace_name=workspace.name,
            )
        except Exception:  # pragma: no cover — loops outage must not 500 the wizard
            log.exception("loops invite email failed for %s", invite.email)

    return CreateInvitesResponse(
        invites=[
            InviteOut(
                id=invite.id,
                email=invite.email,
                role=invite.role,
                expires_at=invite.expires_at,
            )
            for invite, _ in created
        ]
    )


# ---------------------------------------------------------------------------
# GET /onboarding/call-sources
# ---------------------------------------------------------------------------


@router.get("/call-sources", response_model=CallSourcesResponse)
def list_call_sources(
    _user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
) -> CallSourcesResponse:
    """Static list of supported call sources for the wizard's source picker."""
    return CallSourcesResponse(
        sources=[
            CallSourceInfo(id="aircall", name="Aircall", auth="oauth"),
            CallSourceInfo(id="hubspot_calls", name="HubSpot Calls", auth="oauth"),
            CallSourceInfo(id="manual_upload", name="Manual upload", auth="none"),
        ]
    )


# ---------------------------------------------------------------------------
# POST /onboarding/call-source
# ---------------------------------------------------------------------------


@router.post("/call-source", response_model=CallSourceResponse)
def select_call_source(
    body: CallSourceRequest,
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> CallSourceResponse:
    """Persist the chosen source on the workspace; surface OAuth URL when needed."""
    workspace = _resolve_active_workspace(db, user_id)

    if body.source_type not in _ALL_SOURCES:  # pragma: no cover — pydantic guards
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported call source.",
        )

    workspace.pending_call_source = body.source_type
    db.commit()

    if body.source_type in _OAUTH_SOURCES:
        # OAuth URLs are deferred to the source-specific implementations.
        # We surface a stable connect-redirect that the FE follows; the
        # backend route that finalises the OAuth handshake will land in a
        # future ticket alongside the actual ingestion code path.
        query = urlencode(
            {"source": body.source_type, "workspace_id": str(workspace.id)}
        )
        redirect_url = (
            f"{settings.app_base_url.rstrip('/')}/integrations/{body.source_type}/start?{query}"
        )
        return CallSourceResponse(
            source_type=body.source_type,
            redirect_url=redirect_url,
            completed=False,
        )

    return CallSourceResponse(
        source_type=body.source_type,
        redirect_url=None,
        completed=True,
    )


# ---------------------------------------------------------------------------
# POST /onboarding/integration-interest
# ---------------------------------------------------------------------------


@router.post("/integration-interest", response_model=IntegrationInterestResponse)
def record_integration_interest(
    body: IntegrationInterestRequest,
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> IntegrationInterestResponse:
    """Persist step-5 interest chips: one row per (workspace, tool slug).

    The wizard treats this as fire-and-forget — a failure here must never
    block onboarding. Duplicate (workspace, slug) pairs are skipped so
    retries stay idempotent and the distinct-workspace demand ranking is
    unaffected.
    """
    workspace = _resolve_active_workspace(db, user_id)

    deduped: list[str] = []
    for slug in body.tools:
        if slug not in _INTEREST_SLUGS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Unknown tool slug: {slug}",
            )
        if slug not in deduped:
            deduped.append(slug)

    existing = {
        row.tool_slug
        for row in db.query(WorkspaceIntegrationInterest)
        .filter(WorkspaceIntegrationInterest.workspace_id == workspace.id)
        .all()
    }

    other_text = (body.other_text or "").strip() or None

    recorded: list[str] = []
    for slug in deduped:
        if slug in existing:
            continue
        db.add(
            WorkspaceIntegrationInterest(
                id=uuid.uuid4(),
                workspace_id=workspace.id,
                tool_slug=slug,
                other_text=other_text if slug == "other" else None,
            )
        )
        recorded.append(slug)

    db.commit()
    return IntegrationInterestResponse(recorded=recorded)


# ---------------------------------------------------------------------------
# POST /onboarding/complete
# ---------------------------------------------------------------------------


@router.post("/complete", response_model=CompleteResponse)
def complete_onboarding(
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> CompleteResponse:
    """Stamp ``workspaces.onboarded_at`` and return the post-wizard redirect."""
    workspace = _resolve_active_workspace(db, user_id)
    if workspace.onboarded_at is None:
        workspace.onboarded_at = _now()
        db.commit()

    # NUM-1166: keep the server-side redirect consistent with the FE branch —
    # meeting-mode workspaces land in /meetings, not the sales dashboard.
    # NUM-1520: with the sales surface killed, /dashboard is unmounted, so
    # the sales landing exists only while SALES_SURFACE_ENABLED is true.
    base = settings.frontend_url.rstrip("/")
    landing = (
        "/dashboard"
        if settings.sales_surface_enabled and workspace.product_mode == "sales"
        else "/meetings"
    )
    return CompleteResponse(redirect_url=f"{base}{landing}")


# ---------------------------------------------------------------------------
# GET /onboarding/avv   — fetch the current AVV body (both DE + EN)
# POST /onboarding/avv/sign — record the workspace's AVV signature
# ---------------------------------------------------------------------------


_AVV_BUCKET = "avv-records"
_AVV_PDF_PRESIGN_TTL = timedelta(days=7)


@router.get("/avv", response_model=AVVDocResponse)
def get_avv_document(
    _user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
) -> AVVDocResponse:
    """Return the current AVV body in both languages plus the version slug.

    Onboarding sends both bodies so the user can toggle between DE and EN
    without a second round-trip. The signing endpoint validates the version
    the client read against ``AVV_VERSION`` to guard against stale clients.
    """
    return AVVDocResponse(
        version=AVV_DOCUMENT.version,
        provider_name=AVV_DOCUMENT.provider_name,
        provider_address=AVV_DOCUMENT.provider_address,
        body_de=AVV_DOCUMENT.body_de,
        body_en=AVV_DOCUMENT.body_en,
    )


def _build_and_email_avv_pdf(
    signature_id: uuid.UUID,
    workspace_id: uuid.UUID,
    workspace_name: str,
    signer_email: str,
    signer_name: str | None,
    signed_at: datetime,
    locale: str,
    ip_address: str | None,
    user_agent: str | None,
) -> None:
    """Render the signed AVV to PDF, push to MinIO, email a presigned URL.

    Runs in FastAPI BackgroundTasks (in-process). Same scope as
    :func:`app.api.account_export.build_account_export` — flagged for queue
    migration when the worker infra lands. Failures are logged but never
    raised: the API has already returned 200 with the signature row.
    """
    import hashlib
    import io as _io

    from app.core.database import SessionLocal
    from app.services.avv_pdf import render_signed_avv_pdf

    db = SessionLocal()
    try:
        try:
            pdf_bytes = render_signed_avv_pdf(
                signature_id=signature_id,
                workspace_id=workspace_id,
                workspace_name=workspace_name,
                signer_email=signer_email,
                signer_name=signer_name,
                signed_at=signed_at,
                locale=locale,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        except Exception:
            log.exception(
                "avv_pdf: render failed for signature %s — email step skipped",
                signature_id,
            )
            return

        from minio import Minio
        from minio.error import S3Error

        minio = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key,
            secure=False,
        )
        object_key = f"avv/{workspace_id}/{signature_id}.pdf"
        pdf_url: str | None = None
        try:
            if not minio.bucket_exists(_AVV_BUCKET):
                minio.make_bucket(_AVV_BUCKET)
            minio.put_object(
                _AVV_BUCKET,
                object_key,
                _io.BytesIO(pdf_bytes),
                len(pdf_bytes),
                content_type="application/pdf",
            )
            pdf_url = minio.presigned_get_object(
                _AVV_BUCKET, object_key, expires=_AVV_PDF_PRESIGN_TTL
            )
        except S3Error:
            log.exception(
                "avv_pdf: MinIO upload failed for signature %s", signature_id
            )

        sig = db.query(AVVSignature).filter(AVVSignature.id == signature_id).first()
        if sig is not None:
            sig.pdf_object_key = object_key if pdf_url else None
            sig.pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
            db.commit()

        if pdf_url:
            try:
                send_avv_signed_email(
                    signer_email,
                    signer_name=signer_name or signer_email,
                    workspace_name=workspace_name,
                    avv_version=AVV_DOCUMENT.version,
                    pdf_url=pdf_url,
                )
            except Exception:
                log.exception(
                    "avv_pdf: send email failed for signature %s", signature_id
                )
    finally:
        db.close()


@router.post("/avv/sign", response_model=SignAVVResponse, status_code=status.HTTP_201_CREATED)
def sign_avv(
    body: SignAVVRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    user_id: Annotated[uuid.UUID, Depends(current_onboarding_user_id)],
    db: Session = Depends(get_db),
) -> SignAVVResponse:
    """Record the AVV signature against the active workspace.

    Idempotent on (workspace, version): a re-POST during the same wizard
    session returns the existing row instead of writing a duplicate. Stores
    the version the client read and pins it against
    :data:`app.legal.avv.AVV_VERSION` — mismatches return 409 so a stale tab
    cannot lock in an outdated AVV.
    """
    if body.avv_version != AVV_DOCUMENT.version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"AVV version mismatch: client read {body.avv_version}, "
                f"current is {AVV_DOCUMENT.version}. Reload the page."
            ),
        )

    user = _get_active_user(db, user_id)
    workspace = _resolve_active_workspace(db, user_id)

    existing = (
        db.query(AVVSignature)
        .filter(
            AVVSignature.workspace_id == workspace.id,
            AVVSignature.avv_version == AVV_DOCUMENT.version,
        )
        .order_by(AVVSignature.signed_at.desc())
        .first()
    )
    if existing is not None:
        return SignAVVResponse(
            signature=AVVSignatureOut(
                id=existing.id,
                workspace_id=existing.workspace_id,
                signed_at=existing.signed_at,
                avv_version=existing.avv_version,
                locale=existing.locale,
            )
        )

    now = _now()
    signature = AVVSignature(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        user_id=user.id,
        signed_at=now,
        avv_version=AVV_DOCUMENT.version,
        locale=body.locale,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    db.add(signature)

    workspace.avv_signed_at = now
    workspace.avv_signed_version = AVV_DOCUMENT.version
    workspace.avv_signed_by_user_id = user.id

    db.commit()
    db.refresh(signature)

    background_tasks.add_task(
        _build_and_email_avv_pdf,
        signature.id,
        workspace.id,
        workspace.name,
        user.email,
        user.name,
        signature.signed_at,
        signature.locale,
        signature.ip_address,
        signature.user_agent,
    )

    return SignAVVResponse(
        signature=AVVSignatureOut(
            id=signature.id,
            workspace_id=signature.workspace_id,
            signed_at=signature.signed_at,
            avv_version=signature.avv_version,
            locale=signature.locale,
        )
    )
