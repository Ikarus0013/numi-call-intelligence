"""app/services/email_loops.py — Loops transactional email sender (NUM-419).

Single dependency on Loops' transactional API:
    POST https://app.loops.so/api/v1/transactional
    Authorization: Bearer <LOOPS_API_KEY>
    Body: {"transactionalId": "...", "email": "...", "dataVariables": {...}}

The two higher-level helpers (`send_verification_email`,
`send_password_reset_email`) build the URL with FRONTEND_URL and dispatch
through `send_transactional`. They never raise: an outbound failure must not
break the auth flow, which always returns 204 to the client regardless.

No-op mode
----------
If LOOPS_API_KEY is empty (dev, tests, CI without secrets), the sender logs
the intended dispatch at INFO and returns False without making a network
call. Same behavior when the relevant transactional template id is missing.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import settings

log = logging.getLogger(__name__)

LOOPS_TRANSACTIONAL_URL = "https://app.loops.so/api/v1/transactional"
_TIMEOUT_SECONDS = 5.0


def send_transactional(
    transactional_id: str,
    email: str,
    data_variables: dict[str, Any] | None = None,
) -> bool:
    """Send a Loops transactional email. Returns True on 2xx, False otherwise.

    Never raises — callers in the auth path always respond 204 regardless.
    """
    if not settings.loops_api_key:
        log.info(
            "loops.send_transactional no-op (LOOPS_API_KEY unset): tx=%s to=%s",
            transactional_id,
            email,
        )
        return False
    if not transactional_id:
        log.warning("loops.send_transactional skipped: empty transactionalId for %s", email)
        return False

    payload: dict[str, Any] = {
        "transactionalId": transactional_id,
        "email": email,
    }
    if data_variables:
        payload["dataVariables"] = data_variables

    try:
        response = httpx.post(
            LOOPS_TRANSACTIONAL_URL,
            json=payload,
            headers={"Authorization": f"Bearer {settings.loops_api_key}"},
            timeout=_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        log.warning("loops.send_transactional transport error tx=%s err=%s", transactional_id, exc)
        return False

    if 200 <= response.status_code < 300:
        log.info("loops.send_transactional ok tx=%s to=%s", transactional_id, email)
        return True

    log.warning(
        "loops.send_transactional failed tx=%s status=%s body=%s",
        transactional_id,
        response.status_code,
        response.text[:200],
    )
    return False


def send_verification_email(email: str, raw_token: str) -> bool:
    """Dispatch the email-verification template with a magic-link URL."""
    url = f"{settings.frontend_url.rstrip('/')}/verify-email?token={raw_token}"
    return send_transactional(
        settings.loops_tx_verify_email_id,
        email,
        {"verify_url": url},
    )


def send_password_reset_email(email: str, raw_token: str) -> bool:
    """Dispatch the password-reset template with a magic-link URL."""
    url = f"{settings.frontend_url.rstrip('/')}/reset-password?token={raw_token}"
    return send_transactional(
        settings.loops_tx_password_reset_id,
        email,
        {"reset_url": url},
    )


def send_invite_email(
    email: str,
    raw_token: str,
    *,
    inviter_name: str,
    workspace_name: str,
) -> bool:
    """Dispatch the onboarding-wizard invite template (NUM-611).

    Uses the rep-invite activation URL convention so the invitee lands
    on the same activate page as direct invites do.
    """
    url = f"{settings.invite_activation_base_url}?token={raw_token}"
    return send_transactional(
        settings.loops_tx_invite_id,
        email,
        {
            "invite_url": url,
            "inviter_name": inviter_name,
            "workspace_name": workspace_name,
        },
    )


def send_export_ready_email(email: str, download_url: str) -> bool:
    """Dispatch the export-ready template with a presigned download URL."""
    return send_transactional(
        settings.loops_tx_export_ready_id,
        email,
        {"download_url": download_url},
    )


def send_deletion_scheduled_email(email: str, deletion_date: str, cancel_token: str) -> bool:
    """Dispatch the deletion-scheduled template with the scheduled date and a cancel link."""
    cancel_url = (
        f"{settings.frontend_url.rstrip('/')}/account/cancel-deletion?token={cancel_token}"
    )
    return send_transactional(
        settings.loops_tx_deletion_scheduled_id,
        email,
        {"deletion_date": deletion_date, "cancel_url": cancel_url},
    )


def send_deletion_executed_email(email: str) -> bool:
    """Dispatch the deletion-executed confirmation template."""
    return send_transactional(
        settings.loops_tx_deletion_executed_id,
        email,
    )


def send_avv_signed_email(
    email: str,
    *,
    signer_name: str,
    workspace_name: str,
    avv_version: str,
    pdf_url: str,
) -> bool:
    """Dispatch the AVV-signed template with a presigned PDF download URL (NUM-412)."""
    return send_transactional(
        settings.loops_tx_avv_signed_id,
        email,
        {
            "signer_name": signer_name,
            "workspace_name": workspace_name,
            "avv_version": avv_version,
            "pdf_url": pdf_url,
        },
    )
