"""app/core/posthog_client.py — PostHog Cloud EU server-side client (NUM-533).

A thin wrapper around the posthog Python SDK that gates init + capture on
POSTHOG_API_KEY. Empty key → no-op mode (logs intended event at INFO, returns
silently) so dev and tests never make outbound HTTP. Host is fixed to
POSTHOG_HOST (defaults to https://eu.i.posthog.com).

The SDK client is lazily constructed on first capture() so that import-time
behavior stays cheap and tests can run without any PostHog setup.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.core.config import settings

log = logging.getLogger(__name__)

_client: Any | None = None
_init_attempted: bool = False


def _get_client() -> Any | None:
    """Return the lazily-initialised Posthog client, or None in no-op mode."""
    global _client, _init_attempted
    if _init_attempted:
        return _client
    _init_attempted = True

    if not settings.posthog_api_key:
        return None

    try:
        from posthog import Posthog
    except ImportError:
        log.warning("posthog SDK not installed; capture() will no-op")
        return None

    _client = Posthog(
        project_api_key=settings.posthog_api_key,
        host=settings.posthog_host,
    )
    return _client


def capture(
    distinct_id: str | UUID,
    event: str,
    properties: dict[str, Any] | None = None,
) -> None:
    """Send a server-side event to PostHog Cloud EU.

    Never raises — analytics must not break the auth/business flow.
    No-ops when POSTHOG_API_KEY is unset.
    """
    client = _get_client()
    if client is None:
        log.info(
            "posthog.capture no-op (POSTHOG_API_KEY unset): event=%s distinct_id=%s",
            event,
            distinct_id,
        )
        return

    try:
        client.capture(
            distinct_id=str(distinct_id),
            event=event,
            properties=properties or {},
        )
    except Exception:
        log.exception("posthog.capture failed: event=%s", event)
