import logging
import os
import re
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import app.core.scope  # noqa: F401 — registers workspace scope guard on Session
import app.models  # noqa: F401 — registers all ORM models with Base.metadata
from app.core.config import settings

_sentry_dsn = os.getenv("SENTRY_DSN_BACKEND", "").strip()
if _sentry_dsn:
    import sentry_sdk

    sentry_sdk.init(
        dsn=_sentry_dsn,
        environment=os.getenv("ENV", "development"),
        traces_sample_rate=0.0,
        send_default_pii=False,
    )


_NON_PROD_ENVS = {"dev", "development", "test", "testing", "local"}


def _assert_invite_email_configured() -> None:
    """NUM-784: in staging/prod, the invite-email transport (Loops) must be
    fully configured. Without a key + template id, send_invite_email returns
    False silently, so the API would happily 200 a Team-page invite while the
    invitee never sees an email — the original NUM-781(3) bug. Fail at boot
    instead, with a clear error pointing at the missing env."""
    env = os.getenv("ENV", "development").strip().lower()
    if env in _NON_PROD_ENVS:
        return
    missing: list[str] = []
    if not settings.loops_api_key:
        missing.append("LOOPS_API_KEY")
    if not settings.loops_tx_invite_id:
        missing.append("LOOPS_TX_INVITE_ID")
    if missing:
        raise RuntimeError(
            "Invite email transport is not configured for ENV="
            f"{env!r}: missing {', '.join(missing)}. "
            "Set these in the API .env so /api/invites and /onboarding/invites "
            "actually deliver mail instead of silently no-opping."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.services.startup_recovery import sweep_orphaned_pipeline_rows
    from app.services.transcription import init_whisper_model

    _assert_invite_email_configured()
    init_whisper_model()
    # NUM-1536: requeue meetings/calls a previous process left mid-pipeline
    # (a deploy mid-burst orphaned rows in `transcribing` forever). After the
    # Whisper pool init so the requeued jobs have a worker to land on; never
    # raises, so a sweep hiccup cannot block boot.
    sweep_orphaned_pipeline_rows()
    # NUM-1740: hourly lifecycle-email tick, only when the flag is on. The
    # send-log UNIQUE constraint makes concurrent workers/restarts safe, so
    # a plain background task (no scheduler dependency) is enough here.
    lifecycle_task = None
    if settings.lifecycle_emails_enabled:
        import asyncio

        from app.services.lifecycle_emails import run_loop

        lifecycle_task = asyncio.create_task(run_loop())
    yield
    if lifecycle_task is not None:
        lifecycle_task.cancel()


app = FastAPI(title="CC Intelligence API", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(self), geolocation=()"
    return response


_cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
# Print to stderr directly: at module import time uvicorn hasn't configured
# its loggers yet, so logging.info(...) gets silently dropped. stderr is
# always captured by docker logs.
print(f"[CORS] allow_origins={_cors_origins}", file=sys.stderr, flush=True)
# NUM-772 Bug A: CORSMiddleware is added LAST (after the consent gate
# below) so it sits outermost in Starlette's stack. Otherwise the gate's
# 403 `consent_required` response is returned with no
# Access-Control-Allow-Origin header and the browser reports a CORS
# failure instead of surfacing the body to the frontend.

from app.api.account_export import router as account_export_router  # noqa: E402
from app.api.admin import router as admin_router  # noqa: E402
from app.api.anchor_labeler import router as anchor_labeler_router  # noqa: E402
from app.api.audit import router as audit_router  # noqa: E402
from app.api.auth import router as auth_router  # noqa: E402
from app.api.billing import router as billing_router  # noqa: E402
from app.api.billing import webhook_router as paddle_webhook_router  # noqa: E402
from app.api.auth_desktop import router as auth_desktop_router  # noqa: E402
from app.api.auth_google import router as auth_google_router  # noqa: E402
from app.api.auth_google_calendar import router as auth_google_calendar_router  # noqa: E402
from app.api.auth_signup import router as auth_signup_router  # noqa: E402
from app.api.auth_v2 import router as auth_v2_router  # noqa: E402
from app.api.auth_verify import router as auth_verify_router  # noqa: E402
from app.api.calendar_control import router as calendar_control_router  # noqa: E402
from app.api.calendar_dispatch import router as calendar_dispatch_router  # noqa: E402
from app.api.calls import router as calls_router  # noqa: E402
from app.api.chat import router as chat_router  # noqa: E402
from app.api.local_recorder import router as local_recorder_router  # noqa: E402
from app.api.coaching_settings import router as coaching_settings_router  # noqa: E402
from app.api.dashboard import router as dashboard_router  # noqa: E402
from app.api.deals import router as deals_router  # noqa: E402
from app.api.bot_invite import router as bot_invite_router  # noqa: E402
from app.api.consent import router as consent_router  # noqa: E402
from app.api.insights import router as insights_router  # noqa: E402
from app.api.integration_requests import router as integration_requests_router  # noqa: E402
from app.api.invites import public_router as invite_public_router  # noqa: E402
from app.api.invites import router as invites_router  # noqa: E402
from app.api.workspace_invites import router as workspace_invites_router  # noqa: E402
from app.api.lifecycle import router as lifecycle_router  # noqa: E402
from app.api.live_coaching import router as live_coaching_router  # noqa: E402
from app.api.me import router as me_router  # noqa: E402
from app.api.mcp_read import router as mcp_read_router  # noqa: E402
from app.api.meetings import router as meetings_router  # noqa: E402
from app.api.meeting_sharing import router as meeting_sharing_router  # noqa: E402
from app.api.onboarding import router as onboarding_router  # noqa: E402
from app.api.performance import router as performance_router  # noqa: E402
from app.api.pilot_metrics import router as pilot_metrics_router  # noqa: E402
from app.api.practice import router as practice_router  # noqa: E402
from app.api.quota import router as quota_router  # noqa: E402
from app.api.training import router as training_router  # noqa: E402
from app.api.triage import router as triage_router  # noqa: E402
from app.api.webhooks import hubspot_router as hubspot_webhook_router  # noqa: E402
from app.api.webhooks import router as webhooks_router  # noqa: E402
from app.core.billing_gate import BillingGateMiddleware  # noqa: E402
from app.core.consent_gate import ConsentGateMiddleware  # noqa: E402
from app.core.model_vendors import probe_vendors  # noqa: E402
from app.core.rate_limit import RateLimitExceeded  # noqa: E402
from app.services.meeting_quota import MeetingQuotaExceeded  # noqa: E402


@app.exception_handler(MeetingQuotaExceeded)
async def _meeting_quota_handler(
    request: Request, exc: MeetingQuotaExceeded
) -> JSONResponse:
    # NUM-1400: one handler for both gated entry points (bot dispatch + human
    # upload). No Retry-After — the window is "next calendar month", not
    # seconds. `error` is the machine-readable code; `detail` is what the
    # upload modal and InviteNumi panel render verbatim.
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "detail": (
                f"This workspace has reached its monthly meeting limit "
                f"({exc.used}/{exc.limit}). The counter resets at the start "
                f"of next month."
            ),
            "error": "meeting_quota_exceeded",
            "quota": {"used": exc.used, "limit": exc.limit},
        },
    )


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    try:
        import sentry_sdk

        sentry_sdk.capture_event(
            {
                "message": "auth_rate_limited",
                "level": "warning",
                "tags": {"rate_limited": "true"},
                "extra": {"path": request.url.path, "method": request.method},
            }
        )
    except Exception:
        pass
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": "Too many requests — please try again later."},
        headers={"Retry-After": str(exc.retry_after)},
    )


app.include_router(auth_router)
app.include_router(auth_desktop_router)
app.include_router(auth_google_router)
app.include_router(auth_google_calendar_router)
app.include_router(auth_signup_router)
app.include_router(auth_v2_router)
app.include_router(auth_verify_router)
# me_router before admin_router: both register PATCH routes under /users, and
# Starlette matches in registration order. With admin first, its
# PATCH /users/{rep_id} captured "me", so PATCH /users/me (profile save,
# NUM-756) 404'd for managers and 403'd for reps from the day it shipped —
# caught when NUM-1195 put the settings-profile tests under CI.
app.include_router(me_router)
app.include_router(admin_router)
# bot_invite_router before meetings_router for the same reason (NUM-1547):
# meetings_router's GET /meetings/{meeting_id} (uuid.UUID) captured the static
# GET /meetings/invite list route, so every invite-list poll 422'd and the
# InviteNumi status card never refreshed.
app.include_router(bot_invite_router)
app.include_router(meetings_router)
app.include_router(meeting_sharing_router)
app.include_router(local_recorder_router)
app.include_router(calendar_dispatch_router)
app.include_router(calendar_control_router)
app.include_router(mcp_read_router)
app.include_router(invites_router)
app.include_router(invite_public_router)
app.include_router(lifecycle_router)
app.include_router(workspace_invites_router)
app.include_router(consent_router)
app.include_router(onboarding_router)
app.include_router(quota_router)
app.include_router(webhooks_router)
app.include_router(pilot_metrics_router)
app.include_router(integration_requests_router)
app.include_router(audit_router)
app.include_router(account_export_router)
# NUM-1739: Paddle billing. Both routers are mounted UNCONDITIONALLY (no
# feature flag) — with BILLING_ENFORCED=false they are harmless read
# surfaces, and the webhook receiver must be reachable before the gate is
# ever switched on so the subscription projection is already warm and the
# endpoint can be verified in the Paddle dashboard.
app.include_router(billing_router)
app.include_router(paddle_webhook_router)

# NUM-1520: the legacy sales-coaching surface is mounted ONLY when
# SALES_SURFACE_ENABLED=true (default false). With the flag off every legacy
# path — /calls, /dashboard (+ /reps), /deals, /performance, /insights,
# /triage, /practice, /training, /coaching, /anchor-labeler,
# /webhooks/hubspot and the /ws/live websocket — 404s because the routers
# are simply absent from the app (same contract as chat_enabled below).
# Nothing is deleted; flipping the env var brings the sales product back.
# /webhooks/cal stays on the unconditional webhooks_router above.
if settings.sales_surface_enabled:
    app.include_router(calls_router)
    app.include_router(coaching_settings_router)
    app.include_router(dashboard_router)
    app.include_router(performance_router)
    app.include_router(practice_router)
    app.include_router(training_router)
    app.include_router(triage_router)
    app.include_router(deals_router)
    app.include_router(insights_router)
    app.include_router(live_coaching_router)
    app.include_router(anchor_labeler_router)
    app.include_router(hubspot_webhook_router)

# NUM-1369: flagship Chat surface. Mounted ONLY when CHAT_ENABLED=true so the
# day-1 contract holds — with the flag off (default) every /chat/* path 404s
# because the router is simply absent from the app.
if settings.chat_enabled:
    app.include_router(chat_router)

# NUM-1739: hard subscription gate. 402s workspace-scoped paths while the
# workspace has no usable Paddle subscription. Inert unless
# BILLING_ENFORCED=true, which is read per-request so the ops kill switch
# needs no rebuild.
#
# Added BEFORE the consent gate on purpose. Starlette's add_middleware
# prepends, so last-added = outermost = runs first: this ordering puts the
# consent gate ahead of the billing gate on the request path. A workspace
# that is both unattested and unsubscribed must be told to attest first —
# the consent gate enforces a legal requirement (TKG §98 / GDPR Art.
# 6(1)(a)) and we should not be collecting a card from someone who has not
# yet consented to the processing they are paying for.
app.add_middleware(BillingGateMiddleware)

# NUM-583: workspace consent gate. Registered after routers so the
# middleware sits outside them in the stack; runs on every request and
# 403s workspace-scoped paths until the workspace has attested.
app.add_middleware(ConsentGateMiddleware)

# NUM-772 Bug A: CORS MUST be the OUTERMOST middleware so it wraps the
# consent gate above and stamps Access-Control-Allow-Origin on the gate's
# 403 responses. Starlette: last-added = outermost.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Access-log path scrubber (NUM-563)
# `/api/invites/preview/{token}` carries the raw invite token in the URL.
# Replace it with `<redacted>` on every uvicorn.access log record so the
# secret never lands in logs / Sentry breadcrumbs / log shippers.
# `POST /api/invites/activate` is also redacted as a defensive measure even
# though the token there only ever travels in the request body.
# ---------------------------------------------------------------------------


_INVITE_TOKEN_PATH_RE = re.compile(r"/api/invites/preview/[^/?\s\"']+")
_INVITE_ACTIVATE_PATH_RE = re.compile(r"/api/invites/activate[^\s\"']*")
_PUBLIC_INVITE_TOKEN_PATH_RE = re.compile(r"(?<!/api)/invites/[^/?\s\"']+")


class _InviteTokenScrubber(logging.Filter):
    """Redact invite tokens from access-log messages and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            try:
                record.args = tuple(self._scrub(a) for a in record.args)
            except Exception:  # never break logging
                pass
        if isinstance(record.msg, str):
            record.msg = self._scrub_str(record.msg)
        return True

    @classmethod
    def _scrub(cls, value):
        if isinstance(value, str):
            return cls._scrub_str(value)
        return value

    @staticmethod
    def _scrub_str(text: str) -> str:
        text = _INVITE_TOKEN_PATH_RE.sub("/api/invites/preview/<redacted>", text)
        text = _INVITE_ACTIVATE_PATH_RE.sub("/api/invites/activate", text)
        text = _PUBLIC_INVITE_TOKEN_PATH_RE.sub("/invites/<redacted>", text)
        return text


_invite_scrubber = _InviteTokenScrubber()
for _logger_name in ("uvicorn.access", "gunicorn.access"):
    logging.getLogger(_logger_name).addFilter(_invite_scrubber)

logger = logging.getLogger(__name__)


@app.get("/health")
@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/healthz/model-vendors")
def model_vendors_health(response: Response):
    """Liveness of the external model vendors (NUM-1699).

    Deliberately NOT folded into `/healthz`: that endpoint gates the deploy
    smoke check (`.github/workflows/build-staging-images.yml`), and a Mistral
    outage must never fail our deploy or restart loop. This is a separate path
    so vendor health can be alerted on independently - 503 when a configured
    vendor is unreachable or rejects our credentials, 200 otherwise.

    The consumer is `.github/workflows/num1743-vendor-health-monitor.yml`
    (NUM-1743). Note that it does NOT alert on the status code alone, and a
    plain HTTP monitor here would be insufficient: an *unconfigured* vendor
    returns 200 + `"ok"` (see below) while every call to it fails, so the
    monitor reads the per-vendor `ok`/`configured` fields too.

    An *unconfigured* endpoint is reported but does not fail the check: the
    embeddings path has always been inert-by-default (empty EMBEDDINGS_BASE_URL
    raises at the call site, NUM-1049) and must stay deployable that way.
    """
    statuses = probe_vendors()
    degraded = [s for s in statuses if s.configured and not s.ok]
    if degraded:
        response.status_code = 503
        logger.warning(
            "model-vendor health degraded: %s",
            "; ".join(f"{s.name}: {s.detail}" for s in degraded),
        )
    return {
        "status": "degraded" if degraded else "ok",
        "vendors": [s.as_dict() for s in statuses],
    }
