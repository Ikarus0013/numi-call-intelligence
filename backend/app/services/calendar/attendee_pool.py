"""Candidate-name pool from calendar attendees (NUM-1276, parent NUM-1245).

The calendar sync (:mod:`app.services.calendar.sync`) reads attendee *emails*
only and drops Google's ``displayName``. This module reads the displayName too
and snapshots the attendees of an auto-joined event into
``calendar_event_attendees``, keyed on ``google_event_id``.

Why here and not in the sync/normalizer: we persist a pool only for events we
actually dispatch a bot for (the ones that become recordings), not for every
event in every connected calendar's window on every poll tick. That keeps the
write cheap and, more importantly, honours data-minimisation — we store invitee
names only for meetings Numi records, never for the rest of someone's calendar.

The pool feeds two consumers, both reaching it via ``BotInvite.google_event_id``
(NUM-1176 bound the landed capture to its invite; the invite carries the event
id):

  * the manual naming UI (NUM-1275) — offer real human names in place of the
    diarizer's ``Speaker 1..N`` labels;
  * 1:1 deterministic auto-naming — a single external candidate resolves with no
    UI at all.

It is a naming *pool*, not per-turn attribution: it says who was invited, not
who spoke when.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.calendar_event_attendee import CalendarEventAttendee
from app.services.speaker_names import sanitize_name


@dataclass(frozen=True)
class EventAttendee:
    """One attendee's identity for the candidate-name pool.

    ``display_name`` is ``None`` when the invitee has no Google display name set;
    the naming UI falls back to the email's local part in that case.
    """

    email: str
    display_name: str | None


def attendee_pool_from_raw(raw: dict) -> list[EventAttendee]:
    """Read ``(email, displayName)`` for every attendee on a raw Google event.

    Deduplicates on the lower-cased email (keeping the first non-empty display
    name seen), skips attendees Google lists without an email, and skips
    ``resource`` attendees (meeting rooms / equipment — never speakers). Order is
    preserved so the pool reads the way the invite does.
    """
    by_email: dict[str, EventAttendee] = {}
    for att in raw.get("attendees") or []:
        if not isinstance(att, dict):
            continue
        if att.get("resource"):
            continue
        email = att.get("email")
        if not isinstance(email, str) or not email.strip():
            continue
        key = email.strip().lower()
        # NUM-1340: sanitize the third-party displayName exactly as we already
        # sanitize our own users' typed names (strip control chars/newlines, cap
        # length). This name is destined for the NUM-1275 naming UI and, per the
        # module plan above, an eventual speaker-attribution prompt — an attacker
        # controls their own Google displayName, so it must not reach an LLM (or an
        # export) raw. sanitize_name returns None for a missing/blank name.
        name = sanitize_name(att.get("displayName"))
        existing = by_email.get(key)
        if existing is None:
            by_email[key] = EventAttendee(email=key, display_name=name)
        elif existing.display_name is None and name is not None:
            # Fill in a name a later duplicate row carried but the first lacked.
            by_email[key] = EventAttendee(email=key, display_name=name)
    return list(by_email.values())


def persist_attendee_pool(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    connection_id: uuid.UUID,
    google_event_id: str,
    pool: list[EventAttendee],
    now: datetime,
) -> int:
    """Upsert the attendee pool for one event. Returns the number of rows written.

    Idempotent on ``(connection_id, google_event_id, email)``: re-dispatching (or
    a rerun) refreshes each attendee's ``display_name`` rather than duplicating.
    Executes on the passed session WITHOUT committing — the caller controls the
    transaction. The dispatcher commits this best-effort, AFTER it has already
    committed the bot's honest session state, so a pool write can never undo a
    recorded dispatch.
    """
    if not pool:
        return 0

    rows = [
        {
            "id": uuid.uuid4(),
            "workspace_id": workspace_id,
            "connection_id": connection_id,
            "google_event_id": google_event_id,
            "email": att.email,
            "display_name": att.display_name,
            "created_at": now,
            "updated_at": now,
        }
        for att in pool
    ]
    stmt = pg_insert(CalendarEventAttendee).values(rows)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_calendar_event_attendee_connection_event_email",
        set_={
            "display_name": stmt.excluded.display_name,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    db.execute(stmt)
    return len(rows)


def candidate_names_for_event(
    db: Session, *, workspace_id: uuid.UUID, google_event_id: str
) -> list[EventAttendee]:
    """Read the candidate-name pool for a landed recording's event.

    The naming UI (NUM-1275) resolves ``google_event_id`` from the recording's
    ``BotInvite`` and calls this with the request's workspace. Returns the
    attendees oldest-first (invite order). Workspace-scoped by explicit filter —
    safe both under the poller's unscoped tick and inside a normal request.
    """
    rows = (
        db.query(CalendarEventAttendee)
        .filter(
            CalendarEventAttendee.workspace_id == workspace_id,
            CalendarEventAttendee.google_event_id == google_event_id,
        )
        .order_by(CalendarEventAttendee.created_at.asc())
        .all()
    )
    return [EventAttendee(email=r.email, display_name=r.display_name) for r in rows]
