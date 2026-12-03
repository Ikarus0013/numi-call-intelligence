"""Behavior-triggered lifecycle email engine (NUM-1740).

Every signup gets approached based on what they do in the product, until
they book a call with Ron. Four sequences, each sent AT MOST ONCE per user
(UNIQUE send-log row reserved before dispatch):

* ``no_calendar_24h`` — signed up >24h ago, workspace has no calendar
  connection and no meeting yet: nudge to connect.
* ``no_meeting_3d``   — calendar connected >3 days ago but no meeting
  recorded yet: explain auto-join / invite paths.
* ``first_summary_cta`` — the workspace's first summary landed: 'book
  15 min with Ron' CTA.
* ``winback_5d``      — signed up >5 days ago and nothing happened at all
  (no connection, no meeting): honest win-back.

Delivery goes through ONE generic plain-text Loops transactional template
(:mod:`app.services.email_loops`, data variables ``subject`` + ``body``) so
copy lives in this file, in git, and is unit-testable. Loops transactional
deliberately ignores contact subscription state, so the engine enforces its
own opt-out: every body ends with a signed one-click unsubscribe link that
stamps ``users.lifecycle_emails_opt_out_at``.

Hard gates, all evaluated server-side in SQL against live state:

* global flag ``LIFECYCLE_EMAILS_ENABLED`` + template id configured;
* email verified, not opted out;
* fixture/QA addresses excluded (``.test`` / ``example.com`` domains);
* signup younger than ``ELIGIBILITY_WINDOW_DAYS`` — so flipping the flag
  on an existing install can never blast the historical user base;
* booking-link sequences skip while ``LIFECYCLE_BOOKING_URL`` is empty.

Timestamp comparisons happen in the database (``NOW() - INTERVAL``): the
``users.created_at`` column is timezone-naive and Python-side arithmetic
has already produced CEST off-by-two bugs elsewhere (see
test_activation notes in the backend testing runbook).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from jose import JWTError
from jose import jwt as _jose_jwt
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.lifecycle_email_send import LifecycleEmailSend
from app.services import email_loops

logger = logging.getLogger(__name__)

# Flag-flip safety: only users who signed up inside this window are ever
# considered. Old accounts never get a "you signed up yesterday" email.
ELIGIBILITY_WINDOW_DAYS = 14

SEQ_NO_CALENDAR_24H = "no_calendar_24h"
SEQ_NO_MEETING_3D = "no_meeting_3d"
SEQ_FIRST_SUMMARY_CTA = "first_summary_cta"
SEQ_WINBACK_5D = "winback_5d"

_UNSUB_AUDIENCE = "lifecycle-unsubscribe"
_UNSUB_TTL_DAYS = 90


@dataclass(frozen=True)
class DueSend:
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    email: str
    name: str
    sequence_key: str


# ---------------------------------------------------------------------------
# Copy. Plain text, founder voice, one idea per mail, no em-dashes.
# ---------------------------------------------------------------------------


def _first_name(name: str) -> str:
    return (name or "").strip().split(" ")[0] or "there"


def _footer(unsubscribe_url: str) -> str:
    return (
        "\n\n--\n"
        "You get these short setup emails because you created a Numi "
        "account. If you don't want them, one click stops them: "
        f"{unsubscribe_url}"
    )


def render_sequence(
    sequence_key: str, *, name: str, unsubscribe_url: str
) -> tuple[str, str]:
    """Return (subject, body) for a sequence. Raises KeyError on unknown key."""
    first = _first_name(name)
    app_url = settings.frontend_url.rstrip("/")
    booking = settings.lifecycle_booking_url

    if sequence_key == SEQ_NO_CALENDAR_24H:
        subject = "quick question about your Numi setup"
        body = (
            f"Hi {first},\n\n"
            "you created a Numi workspace yesterday. The fastest way to see "
            "it do something useful is to connect your calendar: Numi then "
            "joins your next meeting by itself and the summary is waiting "
            "for you afterwards.\n\n"
            f"Takes about 30 seconds: {app_url}/meet/integrations\n\n"
            "If something got in the way or felt unclear, just reply. I "
            "read every answer myself.\n\n"
            "Ron"
        )
    elif sequence_key == SEQ_NO_MEETING_3D:
        subject = "Numi is armed, it just needs a meeting"
        body = (
            f"Hi {first},\n\n"
            "your calendar is connected, so the setup part is done. Numi "
            "joins your next Google Meet or Teams call automatically and "
            "the summary lands in your workspace a few minutes after it "
            "ends.\n\n"
            "If you don't want to wait for the next real meeting, start a "
            f"short test call and invite the notetaker from {app_url}.\n\n"
            "Anything unclear, just reply.\n\n"
            "Ron"
        )
    elif sequence_key == SEQ_FIRST_SUMMARY_CTA:
        subject = "your first summary, and a question"
        body = (
            f"Hi {first},\n\n"
            "your first meeting summary just landed in your workspace. I "
            "hope it felt useful; if it didn't, I want to know exactly "
            "why.\n\n"
            "I'm the founder and I still talk to every early user. If you "
            "have 15 minutes this week, pick a slot that suits you: "
            f"{booking}\n\n"
            "You get a say in what we build next; I get honest feedback. "
            "Fair trade.\n\n"
            "Ron"
        )
    elif sequence_key == SEQ_WINBACK_5D:
        subject = "still there?"
        body = (
            f"Hi {first},\n\n"
            "you created a Numi workspace a few days ago and then life "
            "happened, which is fair.\n\n"
            "If you tell me what you were hoping it would do, I'll tell "
            "you honestly whether Numi does it. Reply to this email, or "
            f"grab 15 minutes with me directly: {booking}\n\n"
            "If now is just not the time, ignore this. I won't keep "
            "emailing.\n\n"
            "Ron"
        )
    else:
        raise KeyError(sequence_key)

    return subject, body + _footer(unsubscribe_url)


# ---------------------------------------------------------------------------
# Unsubscribe tokens — signed, stateless, single-purpose audience.
# ---------------------------------------------------------------------------


def mint_unsubscribe_token(user_id: uuid.UUID) -> str:
    now = datetime.now(timezone.utc)
    return _jose_jwt.encode(
        {
            "sub": str(user_id),
            "aud": _UNSUB_AUDIENCE,
            "iat": now,
            "exp": now + timedelta(days=_UNSUB_TTL_DAYS),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def verify_unsubscribe_token(token: str) -> uuid.UUID | None:
    for secret in (settings.jwt_secret, settings.jwt_secret_previous):
        if not secret:
            continue
        try:
            payload = _jose_jwt.decode(
                token, secret, algorithms=["HS256"], audience=_UNSUB_AUDIENCE
            )
            return uuid.UUID(payload["sub"])
        except (JWTError, KeyError, ValueError):
            continue
    return None


def unsubscribe_url(user_id: uuid.UUID) -> str:
    base = settings.app_base_url.rstrip("/")
    return f"{base}/lifecycle/unsubscribe?token={mint_unsubscribe_token(user_id)}"


def opt_out(db: Session, user_id: uuid.UUID) -> bool:
    """Stamp the opt-out column. Idempotent; True iff this call stamped it."""
    result = db.execute(
        sa.text(
            """
            UPDATE users
               SET lifecycle_emails_opt_out_at = NOW()
             WHERE id = :user_id
               AND lifecycle_emails_opt_out_at IS NULL
            """
        ),
        {"user_id": user_id},
    )
    db.commit()
    return result.rowcount == 1


# ---------------------------------------------------------------------------
# Trigger evaluation — pure SQL against live state, DB-side clock.
# ---------------------------------------------------------------------------

# Shared eligibility: verified, in-window, not opted out, not a QA/fixture
# address, and the sequence not already sent to this user.
_BASE = """
SELECT u.id AS user_id, wm.workspace_id, u.email, u.name
  FROM users u
  JOIN workspace_members wm ON wm.user_id = u.id
  JOIN workspaces w ON w.id = wm.workspace_id
 WHERE u.email_verified_at IS NOT NULL
   AND u.lifecycle_emails_opt_out_at IS NULL
   AND u.email NOT LIKE '%@%.test'
   AND u.email NOT LIKE '%@example.com'
   AND u.created_at >= NOW() - make_interval(days => :window_days)
   AND NOT EXISTS (
       SELECT 1 FROM lifecycle_email_sends s
        WHERE s.user_id = u.id AND s.sequence_key = :sequence_key
   )
"""

_HAS_CONNECTION = """
   EXISTS (
       SELECT 1 FROM google_calendar_connections c
        WHERE c.workspace_id = wm.workspace_id
          AND c.created_at <= NOW() - make_interval(days => :connected_days)
   )
"""

_NO_CONNECTION = """
   NOT EXISTS (
       SELECT 1 FROM google_calendar_connections c
        WHERE c.workspace_id = wm.workspace_id
   )
"""

_SEQUENCE_SQL: dict[str, str] = {
    SEQ_NO_CALENDAR_24H: _BASE
    + """
   AND u.created_at <= NOW() - INTERVAL '24 hours'
   AND w.first_meeting_recorded_at IS NULL
   AND """
    + _NO_CONNECTION,
    SEQ_NO_MEETING_3D: _BASE
    + """
   AND w.first_meeting_recorded_at IS NULL
   AND """
    + _HAS_CONNECTION,
    SEQ_FIRST_SUMMARY_CTA: _BASE
    + """
   AND w.first_meeting_summarized_at IS NOT NULL
""",
    SEQ_WINBACK_5D: _BASE
    + """
   AND u.created_at <= NOW() - INTERVAL '5 days'
   AND w.first_meeting_recorded_at IS NULL
   AND """
    + _NO_CONNECTION,
}

_NEEDS_BOOKING_URL = {SEQ_FIRST_SUMMARY_CTA, SEQ_WINBACK_5D}


def evaluate_due(db: Session) -> list[DueSend]:
    """All (user, sequence) pairs due right now, in trigger order."""
    due: list[DueSend] = []
    for key in (
        SEQ_NO_CALENDAR_24H,
        SEQ_NO_MEETING_3D,
        SEQ_FIRST_SUMMARY_CTA,
        SEQ_WINBACK_5D,
    ):
        if key in _NEEDS_BOOKING_URL and not settings.lifecycle_booking_url:
            continue
        params: dict[str, object] = {
            "window_days": ELIGIBILITY_WINDOW_DAYS,
            "sequence_key": key,
        }
        if key == SEQ_NO_MEETING_3D:
            params["connected_days"] = 3
        rows = db.execute(sa.text(_SEQUENCE_SQL[key]), params).fetchall()
        for user_id, workspace_id, email, name in rows:
            due.append(
                DueSend(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    email=email,
                    name=name or "",
                    sequence_key=key,
                )
            )
    return due


# ---------------------------------------------------------------------------
# Dispatch — reserve-before-send (same shape as the NUM-1255 dispatcher).
# ---------------------------------------------------------------------------


def is_configured() -> bool:
    return bool(
        settings.lifecycle_emails_enabled
        and settings.loops_tx_lifecycle_generic_id
    )


def send_one(db: Session, item: DueSend) -> bool:
    """Reserve the send-log row, then dispatch. True iff a mail went out.

    The UNIQUE constraint makes the reservation the race winner's lock: a
    concurrent tick's INSERT fails and that tick skips. A dispatch failure
    AFTER the reservation marks the row ``delivered = false`` and does NOT
    retry — for a lifecycle nudge, the dupe risk of retrying outweighs one
    missed email.
    """
    row = LifecycleEmailSend(
        workspace_id=item.workspace_id,
        user_id=item.user_id,
        sequence_key=item.sequence_key,
    )
    db.add(row)
    try:
        db.commit()
    except sa.exc.IntegrityError:
        db.rollback()
        return False

    subject, body = render_sequence(
        item.sequence_key,
        name=item.name,
        unsubscribe_url=unsubscribe_url(item.user_id),
    )
    ok = email_loops.send_transactional(
        settings.loops_tx_lifecycle_generic_id,
        item.email,
        {"subject": subject, "body": body},
    )
    if not ok:
        row.delivered = False
        db.commit()
        logger.warning(
            "lifecycle: dispatch failed user=%s seq=%s (reserved, no retry)",
            item.user_id,
            item.sequence_key,
        )
    else:
        logger.info(
            "lifecycle: sent seq=%s user=%s", item.sequence_key, item.user_id
        )
    return ok


def tick(db: Session) -> int:
    """One evaluation + dispatch pass. Returns the number of mails sent."""
    if not is_configured():
        return 0
    sent = 0
    for item in evaluate_due(db):
        try:
            if send_one(db, item):
                sent += 1
        except Exception:
            # One poisoned user must not starve the rest of the batch.
            db.rollback()
            logger.exception(
                "lifecycle: send failed user=%s seq=%s",
                item.user_id,
                item.sequence_key,
            )
    return sent


async def run_loop(interval_seconds: int = 3600) -> None:
    """Background loop started from the app lifespan when the flag is on.

    Hour-granularity is plenty for day-granularity triggers. Multiple
    workers ticking concurrently are safe: the send-log UNIQUE constraint
    dedupes at the row level.
    """
    import asyncio

    from app.core.database import SessionLocal
    from app.core.scope import with_unscoped

    logger.info("lifecycle: loop started (every %ss)", interval_seconds)
    while True:
        try:
            with SessionLocal() as db, with_unscoped():
                n = tick(db)
                if n:
                    logger.info("lifecycle: tick sent %d mail(s)", n)
        except Exception:
            logger.exception("lifecycle: tick crashed; next interval continues")
        await asyncio.sleep(interval_seconds)
