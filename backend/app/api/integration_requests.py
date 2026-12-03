"""app/api/integration_requests.py — Discover-catalog demand capture (NUM-1364).

The /meet/integrations Discover grid shows Request (never Connect) buttons:
we build integrations after members ask for them. Every workspace member may
read and write; counts are workspace-scoped.

Contract
--------
* ``POST /integrations/requests`` with ``{"tool_key": ...}`` — 201 on first
  request, 200 on repeat (idempotent no-op; the unique constraint is the
  backstop against races). Un-requesting is a separate
  ``DELETE /integrations/requests/{tool_key}`` — 204 whether or not a row
  existed, so the toggle is also idempotent.
* ``POST /integrations/requests`` with ``{"other_url": ...}`` — 201; every
  submission is a new row. The URL must be http(s) and ≤ 2048 chars; it is
  stored raw and never echoed back in list responses (untrusted input).
* ``POST /integrations/requests`` is rate-limited to 20/hour per user
  (429 + ``Retry-After``); the sliding window lives in Redis
  (``app.core.rate_limit``).
* ``GET /integrations/requests`` — ``{"requests": [...], "other_count": n}``.
  Only tool_keys with at least one request appear; the frontend merges the
  list into its catalog and defaults missing keys to zero.
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core import rate_limit as rl
from app.core.database import get_db
from app.core.principal import Principal
from app.models.integration_request import IntegrationRequest

router = APIRouter(prefix="/integrations", tags=["integration-requests"])

# Server-side copy of the Discover catalog (frontend: IntegrationsDiscover.tsx
# keeps the display names + one-liners). Unknown keys are rejected so counts
# can't be polluted; anything off-catalog goes through other_url instead.
TOOL_KEYS: frozenset[str] = frozenset(
    {
        "outline",
        "google_docs",
        "google_drive",
        "slack",
        "hubspot",
        "salesforce",
        "zoom_capture",
        "outlook_calendar",
        "teams_delivery",
        "notion",
    }
)

OTHER_URL_MAX_LEN = 2048


class IntegrationRequestIn(BaseModel):
    tool_key: str | None = None
    other_url: str | None = None


def _validate_other_url(raw: str) -> str:
    url = raw.strip()
    if not url or len(url) > OTHER_URL_MAX_LEN:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"other_url must be 1-{OTHER_URL_MAX_LEN} characters",
        )
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="other_url must be an http(s) URL",
        )
    return url


def _tool_count(db: Session, workspace_id, tool_key: str) -> int:
    return (
        db.query(func.count(IntegrationRequest.id))
        .filter(
            IntegrationRequest.workspace_id == workspace_id,
            IntegrationRequest.tool_key == tool_key,
        )
        .scalar()
        or 0
    )


@router.get("/requests")
def list_requests(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> dict:
    rows = (
        db.query(
            IntegrationRequest.tool_key,
            func.count(IntegrationRequest.id).label("count"),
            func.bool_or(IntegrationRequest.user_id == principal.user_id).label(
                "requested_by_me"
            ),
        )
        .filter(
            IntegrationRequest.workspace_id == principal.workspace_id,
            IntegrationRequest.tool_key.isnot(None),
        )
        .group_by(IntegrationRequest.tool_key)
        .all()
    )
    other_count = (
        db.query(func.count(IntegrationRequest.id))
        .filter(
            IntegrationRequest.workspace_id == principal.workspace_id,
            IntegrationRequest.other_url.isnot(None),
        )
        .scalar()
        or 0
    )
    return {
        "requests": [
            {
                "tool_key": r.tool_key,
                "count": r.count,
                "requested_by_me": bool(r.requested_by_me),
            }
            for r in rows
        ],
        "other_count": other_count,
    }


@router.post("/requests")
def create_request(
    body: IntegrationRequestIn,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
):
    # Per-user sliding window (20/h) — the Other card would otherwise accept
    # unbounded 2 KB rows from any member. 429 + Retry-After via the global
    # RateLimitExceeded handler.
    rl.check_integration_request_user(str(principal.user_id))

    if (body.tool_key is None) == (body.other_url is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide exactly one of tool_key or other_url",
        )

    if body.other_url is not None:
        url = _validate_other_url(body.other_url)
        db.add(
            IntegrationRequest(
                workspace_id=principal.workspace_id,
                user_id=principal.user_id,
                other_url=url,
            )
        )
        db.commit()
        return JSONResponse(
            status_code=status.HTTP_201_CREATED, content={"recorded": True}
        )

    tool_key = body.tool_key
    if tool_key not in TOOL_KEYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unknown tool_key",
        )

    existing = (
        db.query(IntegrationRequest)
        .filter(
            IntegrationRequest.workspace_id == principal.workspace_id,
            IntegrationRequest.user_id == principal.user_id,
            IntegrationRequest.tool_key == tool_key,
        )
        .first()
    )
    created = False
    if existing is None:
        db.add(
            IntegrationRequest(
                workspace_id=principal.workspace_id,
                user_id=principal.user_id,
                tool_key=tool_key,
            )
        )
        try:
            db.commit()
            created = True
        except IntegrityError:
            # Raced a concurrent identical request — idempotent 200.
            db.rollback()

    return JSONResponse(
        status_code=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        content={
            "tool_key": tool_key,
            "count": _tool_count(db, principal.workspace_id, tool_key),
            "requested_by_me": True,
        },
    )


@router.delete("/requests/{tool_key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_request(
    tool_key: str,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> None:
    db.query(IntegrationRequest).filter(
        IntegrationRequest.workspace_id == principal.workspace_id,
        IntegrationRequest.user_id == principal.user_id,
        IntegrationRequest.tool_key == tool_key,
    ).delete()
    db.commit()
