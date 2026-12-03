"""PostHog product analytics wrapper (NUM-600).

Single source of truth for server-side event capture. Empty POSTHOG_API_KEY
puts the client in no-op mode — dev and tests never emit outbound events.

Consent gate: when ws.consent_attested is False, capture() drops PII
($ip disabled, no email in props) per NUM-571 requirements.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

import posthog

from app.core.config import settings

logger = logging.getLogger(__name__)

_ENV = os.getenv("ENV", "dev")

# Initialise once at import time. Empty key → no-op mode.
if settings.posthog_api_key:
    posthog.project_api_key = settings.posthog_api_key
    posthog.host = settings.posthog_host
    posthog.disabled = False
else:
    posthog.disabled = True


def _common_props(
    workspace_id: str | None, rep_id: str, plan: str | None
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "rep_id": rep_id,
        "plan": plan or "free",
        "app_version": settings.app_version,
        "env": _ENV,
    }
    if workspace_id:
        props["workspace_id"] = workspace_id
    return props


def capture(
    event: str,
    workspace_id: str | None,
    rep_id: str,
    plan: str | None = None,
    consent_attested: bool = True,
    **props: Any,
) -> None:
    """Fire a server-side event.

    ``workspace_id`` may be ``None`` for pre-workspace events such as
    ``signup_failed`` or ``email_verified`` — the event is captured
    without a workspace group in that case.

    Pass consent_attested=False to strip PII before sending.
    """
    if posthog.disabled:
        return

    merged = {**_common_props(workspace_id, rep_id, plan), **props}

    if not consent_attested:
        # Strip PII: no $ip, remove any email that callers might have included.
        merged.pop("email", None)
        merged.pop("$ip", None)
        merged["$ip"] = "0"  # tell PostHog not to geolocate

    try:
        kwargs: dict[str, Any] = {
            "distinct_id": rep_id,
            "event": event,
            "properties": merged,
        }
        if workspace_id:
            kwargs["groups"] = {"workspace": workspace_id}
        posthog.capture(**kwargs)
    except Exception:
        logger.exception("PostHog capture failed for event %s", event)


def capture_guardrail(
    event: str,
    *,
    workspace_id: str | None = None,
    distinct_id: str = "anonymous",
    **props: Any,
) -> None:
    """Server-side guardrail / abuse-observability event (NUM-1444).

    Fires when a gate-6 open-signup guardrail trips (kill switch, signup
    rate limit, per-workspace meeting quota) or when a user hits the calendar
    pilot gate. These power the Launch abuse/demand dashboard and often fire
    *pre-account*, so there is no rep identity and no user consent to gate on.
    They carry no PII — callers pass hashed IPs (never raw) and email domains
    (never addresses) — so they are always safe to send. No-op when disabled.
    """
    if posthog.disabled:
        return

    merged = {"app_version": settings.app_version, "env": _ENV, **props}
    try:
        kwargs: dict[str, Any] = {
            "distinct_id": distinct_id,
            "event": event,
            "properties": merged,
        }
        if workspace_id:
            kwargs["groups"] = {"workspace": workspace_id}
        posthog.capture(**kwargs)
    except Exception:
        logger.exception("PostHog guardrail capture failed for event %s", event)


def sync_workspace_props(ws: Any) -> None:
    """Push all 10 workspace group properties to PostHog.

    Caller is responsible for passing the ORM workspace object. Fields that
    do not yet exist on the model are omitted gracefully (future migrations).
    """
    if posthog.disabled:
        return

    workspace_id = str(ws.id)

    age_days: int | None = None
    created_at: datetime | None = getattr(ws, "created_at", None)
    if created_at is not None:
        now = datetime.now(timezone.utc)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        age_days = (now - created_at).days

    def _iso(val: datetime | None) -> str | None:
        if val is None:
            return None
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val.isoformat()

    props: dict[str, Any] = {
        "plan": getattr(ws, "plan", "free"),
        "calls_processed": getattr(ws, "calls_processed", 0),
        "signup_source": getattr(ws, "signup_source", None),
        "consent_attested": getattr(ws, "consent_attested", False),
        "created_at": _iso(getattr(ws, "created_at", None)),
        "last_active_at": _iso(getattr(ws, "last_active_at", None)),
        "first_call_at": _iso(getattr(ws, "first_call_at", None)),
        "activated_at": _iso(getattr(ws, "activated_at", None)),
        "paywall_unlocked_at": _iso(getattr(ws, "paywall_unlocked_at", None)),
        "team_size": getattr(ws, "team_size", None),
        "workspace_age_days": age_days,
    }
    # Remove None values — PostHog treats missing keys as unset (no overwrite).
    props = {k: v for k, v in props.items() if v is not None}

    try:
        posthog.group_identify("workspace", workspace_id, props)
    except Exception:
        logger.exception("PostHog group_identify failed for workspace %s", workspace_id)


def sync_rep_props(rep: Any) -> None:
    """Push rep-level identity traits.

    Minimal set per NUM-423 section 5: role, locale, signup_completed_at.
    """
    if posthog.disabled:
        return

    def _iso(val: datetime | None) -> str | None:
        if val is None:
            return None
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val.isoformat()

    props: dict[str, Any] = {}
    role = getattr(rep, "role", None)
    locale = getattr(rep, "locale", None)
    signup_completed_at = _iso(getattr(rep, "created_at", None))

    if role is not None:
        props["role"] = role
    if locale is not None:
        props["locale"] = locale
    if signup_completed_at is not None:
        props["signup_completed_at"] = signup_completed_at

    if not props:
        return

    try:
        posthog.set(distinct_id=str(rep.id), properties=props)
    except Exception:
        logger.exception("PostHog set failed for rep %s", rep.id)
