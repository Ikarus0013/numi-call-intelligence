"""app/api/lifecycle.py — lifecycle email opt-out (NUM-1740).

One unauthenticated GET: the one-click unsubscribe link carried in every
lifecycle send. The principal rides in a signed single-purpose token
(audience ``lifecycle-unsubscribe``), same pattern as email verification:
the recipient clicks from their mail client, there is no session.

Idempotent: a second click (or a mail-scanner prefetch re-hitting the URL)
lands on the already-stamped column and still renders the confirmation.
GET-with-side-effect is accepted here deliberately — RFC 8058 style
one-click flows work this way, and scanners triggering an opt-out is the
safe failure direction for a nurture sequence.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.scope import with_unscoped
from app.services import lifecycle_emails

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/lifecycle", tags=["lifecycle"])

_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title>{title}</title>
    <style>
      body {{ font-family: -apple-system, system-ui, sans-serif;
             background: #fafaf8; color: #1b1814; display: flex;
             justify-content: center; padding: 4rem 1.5rem; }}
      main {{ max-width: 26rem; }}
      h1 {{ font-size: 1.1rem; }}
      p {{ color: #6b6358; font-size: 0.95rem; line-height: 1.5; }}
    </style>
  </head>
  <body><main><h1>{title}</h1><p>{body}</p></main></body>
</html>"""


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe(
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    user_id = lifecycle_emails.verify_unsubscribe_token(token)
    if user_id is None:
        return HTMLResponse(
            _PAGE.format(
                title="This link has expired",
                body=(
                    "The unsubscribe link is invalid or too old. Reply to "
                    "any of our emails and we will take you off the list "
                    "by hand."
                ),
            ),
            status_code=400,
        )

    with with_unscoped():
        lifecycle_emails.opt_out(db, user_id)

    return HTMLResponse(
        _PAGE.format(
            title="You are unsubscribed",
            body=(
                "No more setup emails from Numi. Account emails like "
                "password resets still arrive. Changed your mind? Just "
                "reply to any earlier email."
            ),
        )
    )
